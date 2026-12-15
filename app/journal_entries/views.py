"""
Journal Entry views for manual GL adjustments.
"""
from flask import Blueprint, render_template, redirect, url_for, flash, request, session, abort, jsonify
from flask_login import login_required, current_user
from functools import wraps
from app import db
from app.journal_entries.models import JournalEntry, JournalEntryLine
from app.journal_entries.forms import JournalEntryForm
from app.accounts.models import Account
from app.audit.utils import log_create, log_update, log_delete, model_to_dict, log_audit
from app.utils import ph_now
from app.periods.utils import validate_transaction_date, validate_transaction_date_with_flash
from app.common.admin_override import (RECONCILED, REASON_REQUIRED, clean_reason,
                                       is_override_user, journal_entry_snapshot, log_override,
                                       reconciled_line_count)
from app.journal_entries.utils import generate_entry_number, generate_jv_number, jv_prefix
from app.utils.concurrency import commit_with_renumber_retry
from app.settings import AppSettings
from app.journal_entries.preprinted_layout import get_layout, save_layout
from app.utils.branch_scope import require_same_branch
from datetime import datetime, date
from decimal import Decimal
import json

journal_entries_bp = Blueprint('journal_entries', __name__, template_folder='templates')


def _accounts_for_select():
    """Active accounts for the JV line-item picker, each with a derived `is_group`
    flag (has sub-accounts => non-postable group header, shown disabled).
    Mirrors the AP picker so the JV account select behaves like the other vouchers.
    """
    # ACCT-PICK (owner 14 Nov 2026): the one postable-account rule, app/accounts/postable.py.
    from app.accounts.postable import active_accounts, header_ids
    accounts = active_accounts()
    heads = header_ids(accounts)
    return [{'id': a.id, 'code': a.code, 'name': a.name, 'is_group': a.id in heads} for a in accounts]


def accountant_or_admin_required(f):
    """Decorator to require accountant or admin role."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('users.login'))
        if not (current_user.role == 'accountant' or current_user.has_full_access):
            flash('Only Accountants and Administrators can manage journal entries.', 'error')
            return redirect(url_for('dashboard.index'))
        return f(*args, **kwargs)
    return decorated_function


def _get_entry_or_404(id):
    """Fetch a journal entry scoped to the selected branch.

    Mirrors _get_invoice_or_404 / _get_ap_or_404: a voucher in another branch is a
    404, so ids cannot be walked across branches. No admin bypass -- a full-access
    user reaches another branch by switching the session branch.
    """
    entry = db.get_or_404(JournalEntry, id)
    require_same_branch(entry)
    return entry


def _pointers_to_entries():
    """Every (table, column) outside the journal itself holding a journal entry's id: the
    documents that own an entry (CDV, AP, SI, CRV, payroll, stock ...). Read from the
    schema, so a document added later is covered without touching this list."""
    out = []
    for table in db.metadata.sorted_tables:
        if table.name in ('journal_entries', 'journal_entry_lines'):
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == 'journal_entries':
                out.append((table, fk.parent))
    return out


def _document_owner_of(entry):
    """Why this entry belongs to another document, or None: a document's own entry, or
    either half of a reversal. Such an entry is changed or cancelled through that document,
    never from the JV page."""
    if entry.reversed_entry_id or entry.reversed_by_id:
        return 'is part of a reversal; change it through the document it reverses'
    for table, column in _pointers_to_entries():
        if db.session.execute(db.select(column).where(column == entry.id).limit(1)).first():
            return f'belongs to a document ({table.name}); change it through that document'
    return None


def _owner_of(entry):
    """Why this entry is not a voucher made on the JV form, or None. Such an entry is
    changed through the document it belongs to, never by the JV override."""
    if entry.source_ref:
        return 'was imported from the legacy books'
    return _document_owner_of(entry)


def _cancel_reason_of(entry):
    """The reason typed when this voucher was cancelled, from its cancel audit row (CANC-M,
    3 Dec 2026). None for a voucher cancelled before reasons were asked for."""
    if entry.status != 'cancelled':
        return None
    import json
    from app.audit.models import AuditLog
    row = (AuditLog.query.filter_by(module='journal_entry', action='cancel', record_id=entry.id)
           .order_by(AuditLog.id.desc()).first())
    if row is None or not row.new_values:
        return None
    try:
        return (json.loads(row.new_values) or {}).get('cancel_reason')
    except (TypeError, ValueError):
        return None


def _admin_override_refusal(entry):
    """Why the administrator may NOT edit or delete this posted voucher, or None.

    The rules settled for every document (owner, 6 Oct 2026; admin-override-checklist.md):
    a closed period, a bank-reconciled line and a fixed-asset tag refuse. A JV adds one: it
    must be a voucher of its own, not another document's entry."""
    owner = _owner_of(entry)
    if owner:
        return f'This entry {owner}.'
    ok, period_msg = validate_transaction_date(entry.entry_date, 'journal entry')
    if not ok:
        return period_msg
    if reconciled_line_count(entry.id):
        return RECONCILED
    from app.fixed_assets import services as fixed_asset_services
    tagged = fixed_asset_services.get_tags_for_document('jv', entry.id)
    if tagged:
        return (f'It is linked to fixed asset(s) {", ".join(a.code for a in tagged)}. '
                'Delete the fixed asset(s) first.')
    return None


def _number_for_date(submitted, entry_date, branch_id):
    """The JV number to save for a voucher dated `entry_date`.

    The form suggests a number for TODAY's month; a voucher dated in another month
    must not keep it (owner, 2026-10-01: "the numbering should be for August"). A
    number already in the entry date's month -- typed, or the voucher's own on an
    edit -- is kept; anything else is replaced by the next number for that month.
    """
    submitted = (submitted or '').strip()
    if submitted.startswith(jv_prefix(entry_date)):
        return submitted
    return generate_jv_number(branch_id, entry_date=entry_date)


def _lines_from_payload(raw):
    """Parse and validate the posted `lines` JSON for an edit.

    Returns (line_dicts, error). Mirrors create()'s rules: at least two lines, no line
    carrying both a debit and a credit, empty lines skipped, debits equal credits.
    """
    if not raw:
        return None, 'Please add at least two journal entry lines (debit and credit).'
    try:
        lines = json.loads(raw)
    except (ValueError, TypeError):
        return None, 'The journal entry lines could not be read. Please try again.'
    if not isinstance(lines, list) or len(lines) < 2:
        return None, 'Journal entry must have at least two lines.'

    kept, total_debit, total_credit = [], Decimal('0.00'), Decimal('0.00')
    for idx, line in enumerate(lines, start=1):
        debit = Decimal(str(line.get('debit') or 0))
        credit = Decimal(str(line.get('credit') or 0))
        if debit > 0 and credit > 0:
            return None, f'Line {idx}: Cannot have both debit and credit amounts.'
        if debit == 0 and credit == 0:
            continue
        kept.append({'account_id': int(line.get('account_id')),
                     'description': line.get('description', ''),
                     'debit': debit, 'credit': credit})
        total_debit += debit
        total_credit += credit

    if len(kept) < 2:
        return None, 'Journal entry must have at least two lines.'
    if total_debit != total_credit:
        return None, (f'Entry is not balanced! Debits: ₱{total_debit:,.2f}, Credits: '
                      f'₱{total_credit:,.2f}. Difference: '
                      f'₱{abs(total_debit - total_credit):,.2f}')
    return kept, None


def _lines_summary(lines):
    """One comparable string per voucher's lines, for the audit diff."""
    return '; '.join(f"{l['account_id']}:{Decimal(str(l['debit'])):.2f}/{Decimal(str(l['credit'])):.2f}"
                     for l in lines)


def _safe_json(raw):
    """The lines the user just submitted, so a refused save re-renders them."""
    try:
        data = json.loads(raw or '[]')
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


@journal_entries_bp.route('/journal-entries')
@login_required
def list_entries():
    """Redirect to the Journal Voucher view (journals redesign)."""
    return redirect(url_for('journals.voucher'))


@journal_entries_bp.route('/journal-entries/create', methods=['GET', 'POST'])
@login_required
@accountant_or_admin_required
def create():
    """Create new journal entry."""
    form = JournalEntryForm()

    if form.validate_on_submit():
        # Validate that the entry date is not in a closed period
        if not validate_transaction_date_with_flash(form.entry_date.data, 'journal entry'):
            return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())

        try:
            # Get lines from form
            lines_data = request.form.getlist('lines')
            if not lines_data or not lines_data[0]:
                flash('Please add at least two journal entry lines (debit and credit).', 'error')
                return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())

            lines = json.loads(lines_data[0])

            if len(lines) < 2:
                flash('Journal entry must have at least two lines.', 'error')
                return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())

            # Calculate totals
            total_debit = Decimal('0.00')
            total_credit = Decimal('0.00')

            for line in lines:
                total_debit += Decimal(str(line.get('debit', 0)))
                total_credit += Decimal(str(line.get('credit', 0)))

            # Validate balance
            if total_debit != total_credit:
                flash(f'Entry is not balanced! Debits: ₱{total_debit:,.2f}, Credits: ₱{total_credit:,.2f}. Difference: ₱{abs(total_debit - total_credit):,.2f}', 'error')
                return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())

            # Get current branch from session
            from flask import session
            current_branch_id = session.get('selected_branch_id')
            if not current_branch_id:
                flash('Please select a branch before creating journal entries.', 'error')
                return redirect(url_for('users.select_branch', next=request.url))

            # Create journal entry
            entry = JournalEntry(
                entry_number=_number_for_date(form.entry_number.data, form.entry_date.data,
                                              current_branch_id),
                entry_date=form.entry_date.data,
                description=form.description.data,
                reference=form.reference.data,
                entry_type=form.entry_type.data,
                is_reversing=form.is_reversing.data,
                reversal_date=form.reversal_date.data if form.is_reversing.data else None,
                branch_id=current_branch_id,
                status='draft',
                created_by_id=current_user.id
            )

            # Add lines
            for idx, line_data in enumerate(lines, start=1):
                account_id = int(line_data.get('account_id'))
                debit = Decimal(str(line_data.get('debit', 0)))
                credit = Decimal(str(line_data.get('credit', 0)))

                # Validation: both debit and credit cannot be non-zero
                if debit > 0 and credit > 0:
                    flash(f'Line {idx}: Cannot have both debit and credit amounts.', 'error')
                    return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())

                # At least one must be non-zero
                if debit == 0 and credit == 0:
                    continue  # Skip empty lines

                line = JournalEntryLine(
                    line_number=idx,
                    account_id=account_id,
                    description=line_data.get('description', ''),
                    debit_amount=debit,
                    credit_amount=credit
                )
                entry.lines.append(line)

            # Calculate totals and check balance
            entry.calculate_totals()

            db.session.add(entry)
            commit_with_renumber_retry(entry, 'entry_number',
                                        lambda: generate_jv_number(current_branch_id,
                                                                   entry_date=entry.entry_date))

            log_create(
                module='journal_entry',
                record_id=entry.id,
                record_identifier=f'{entry.entry_number} - {entry.description}',
                new_values=model_to_dict(entry, ['entry_number', 'entry_date', 'description', 'total_debit', 'total_credit', 'is_balanced', 'status'])
            )

            flash(f'Journal Entry "{entry.entry_number}" created successfully! {"✓ Balanced" if entry.is_balanced else "⚠ UNBALANCED"}', 'success' if entry.is_balanced else 'warning')
            return redirect(url_for('journal_entries.view', id=entry.id))

        except Exception as e:
            from flask import current_app
            from app.errors.utils import log_exception
            current_app.logger.error(f"Error creating journal entry", exc_info=True)
            log_exception(e, severity='ERROR', module='journal_entries.create')
            db.session.rollback()
            flash('An error occurred while creating the journal entry. Please try again.', 'error')

    if request.method == 'GET':
        # Get current branch from session for entry number generation
        from flask import session
        current_branch_id = session.get('selected_branch_id')

        # If no branch selected, try to get user's first assigned branch
        if not current_branch_id and current_user.branches.count() > 0:
            first_branch = current_user.branches.first()
            current_branch_id = first_branch.id
            session['selected_branch_id'] = current_branch_id

        if not current_branch_id:
            flash('Please select a branch before creating journal entries.', 'error')
            return redirect(url_for('users.select_branch', next=request.url))

        form.entry_date.data = ph_now().date()
        form.entry_number.data = generate_jv_number(current_branch_id,
                                                    entry_date=form.entry_date.data)

    return render_template('journal_entries/form.html', form=form, entry=None, accounts=_accounts_for_select())


@journal_entries_bp.route('/journal-entries/<int:id>')
@login_required
def view(id):
    """View journal entry details."""
    entry = _get_entry_or_404(id)

    from app.fixed_assets.services import get_tag_for_line
    fixed_asset_tags = {
        line.id: get_tag_for_line('jv', entry.id, line.id) for line in entry.lines
    }
    fixed_asset_tags = {k: v for k, v in fixed_asset_tags.items() if v is not None}

    # Edit (admin) / Delete on a posted voucher of its own (owner, 6 Oct 2026; bug report #6).
    admin_override = (entry.status == 'posted' and is_override_user(current_user)
                      and _owner_of(entry) is None)
    # CANC-M: a document's own entry (or a reversal) is cancelled through its document only.
    may_cancel_here = (entry.status not in ('cancelled', 'reversed')
                       and _document_owner_of(entry) is None)
    return render_template('journal_entries/detail.html', entry=entry,
                           jv_print_form=AppSettings.get_setting('jv_print_form', 'current'),
                           fixed_asset_tags=fixed_asset_tags, admin_override=admin_override,
                           may_cancel_here=may_cancel_here,
                           cancel_reason=_cancel_reason_of(entry))


@journal_entries_bp.route('/journal-entries/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@accountant_or_admin_required
def edit(id):
    """Edit a DRAFT journal entry (owner, 2026-10-01: "Draft should be editable").

    A draft is not in the books, so changing it is ordinary data entry. Posted and
    cancelled entries keep BIR permanence: no edit, correct them with a reversing
    entry (CAS-DEVELOPMENT.md). Drafts carry no fixed-asset tags -- only posted JV
    lines can be capitalized -- so replacing the lines orphans nothing.
    """
    entry = _get_entry_or_404(id)
    # The administrator may edit a POSTED voucher in place (owner, 6 Oct 2026, every
    # document; bug report #6 for the JV): it stays posted under the same number and
    # posting stamp. Everyone else, and every other status, keeps the draft-only rule.
    admin_posted = entry.status == 'posted' and is_override_user(current_user)
    if entry.status != 'draft' and not admin_posted:
        flash('Only draft journal entries can be edited. Correct a posted entry with a '
              'reversing entry.', 'error')
        return redirect(url_for('journal_entries.view', id=id))
    if admin_posted:
        refusal = _admin_override_refusal(entry)
        if refusal:
            flash(f'Cannot edit posted journal entry {entry.entry_number}: {refusal}', 'error')
            return redirect(url_for('journal_entries.view', id=id))

    form = JournalEntryForm(obj=entry)

    def _render(lines=None):
        if lines is None:
            lines = [{'account_id': l.account_id, 'description': l.description or '',
                      'debit': float(l.debit_amount or 0), 'credit': float(l.credit_amount or 0)}
                     for l in entry.lines]
        return render_template('journal_entries/form.html', form=form, entry=entry,
                               accounts=_accounts_for_select(), existing_lines=lines,
                               admin_posted_edit=admin_posted,
                               admin_reason=request.form.get('admin_reason', ''))

    if request.method == 'GET':
        return _render()

    if not form.validate_on_submit():
        return _render(_safe_json(request.form.get('lines')))
    admin_reason = None
    if admin_posted:
        admin_reason = clean_reason(request.form.get('admin_reason'))
        if not admin_reason:
            flash(REASON_REQUIRED, 'error')
            return _render(_safe_json(request.form.get('lines')))
    if not validate_transaction_date_with_flash(form.entry_date.data, 'journal entry'):
        return _render(_safe_json(request.form.get('lines')))

    lines, error = _lines_from_payload(request.form.get('lines'))
    if error:
        flash(error, 'error')
        return _render(_safe_json(request.form.get('lines')))

    try:
        from app.audit.utils import get_changes
        total = sum((l['debit'] for l in lines), Decimal('0.00'))
        # A posted voucher keeps its number (edit in place); a draft follows its date's month.
        new_number = entry.entry_number if admin_posted else \
            _number_for_date(entry.entry_number, form.entry_date.data, entry.branch_id)
        fields = ['entry_number', 'entry_date', 'description', 'reference', 'entry_type',
                  'total_debit', 'total_credit']
        new_data = {'entry_number': new_number, 'entry_date': form.entry_date.data,
                    'description': form.description.data, 'reference': form.reference.data,
                    'entry_type': form.entry_type.data,
                    'total_debit': f'{total:.2f}', 'total_credit': f'{total:.2f}'}
        old_values, new_values = get_changes(entry, new_data, fields)
        old_lines = _lines_summary([{'account_id': l.account_id, 'debit': l.debit_amount,
                                     'credit': l.credit_amount} for l in entry.lines])
        new_lines = _lines_summary(lines)
        if old_lines != new_lines:
            old_values['lines'], new_values['lines'] = old_lines, new_lines
        renumbered = new_number != entry.entry_number

        entry.entry_number = new_number
        entry.entry_date = form.entry_date.data
        entry.description = form.description.data
        entry.reference = form.reference.data
        entry.entry_type = form.entry_type.data
        entry.is_reversing = form.is_reversing.data
        entry.reversal_date = form.reversal_date.data if form.is_reversing.data else None

        for old in entry.lines.all():
            db.session.delete(old)
        db.session.flush()
        for idx, l in enumerate(lines, start=1):
            entry.lines.append(JournalEntryLine(
                line_number=idx, account_id=l['account_id'], description=l['description'],
                debit_amount=l['debit'], credit_amount=l['credit']))
        db.session.flush()
        entry.calculate_totals()

        if renumbered:
            commit_with_renumber_retry(entry, 'entry_number',
                                       lambda: generate_jv_number(entry.branch_id,
                                                                  entry_date=entry.entry_date))
            new_values['entry_number'] = entry.entry_number
        else:
            db.session.commit()

        if admin_posted:
            log_override('journal_entry', 'admin_edit_posted', entry.id,
                         f'{entry.entry_number} - {entry.description}', admin_reason,
                         old_values=old_values, new_values=new_values)
        else:
            log_update(module='journal_entry', record_id=entry.id,
                       record_identifier=f'{entry.entry_number} - {entry.description}',
                       old_values=old_values, new_values=new_values)

        flash(f'Journal Entry "{entry.entry_number}" updated.', 'success')
        return redirect(url_for('journal_entries.view', id=entry.id))

    except Exception as e:
        from flask import current_app
        from app.errors.utils import log_exception
        current_app.logger.error('Error editing journal entry', exc_info=True)
        log_exception(e, severity='ERROR', module='journal_entries.edit')
        db.session.rollback()
        flash('An error occurred while saving the journal entry. Please try again.', 'error')
        return redirect(url_for('journal_entries.edit', id=id))


@journal_entries_bp.route('/journal-entries/<int:id>/print')
@login_required
def print_entry(id):
    """Print preview for a journal entry; layout chosen by the jv_print_form setting."""
    entry = _get_entry_or_404(id)
    form_mode = AppSettings.get_setting('jv_print_form', 'current')

    if form_mode == 'hidden':
        flash('Printing is disabled for Journal Vouchers.', 'error')
        return redirect(url_for('journal_entries.view', id=entry.id))

    if form_mode == 'preprinted':
        from app.journal_entries.preprinted_layout import (
            FIELD_LABELS, COLUMN_LABELS, PAPER_SIZES, PAPER_LABELS,
            DATE_FORMATS, FONT_GROUPS, TEXT_KEYS)
        date_labels = {'long': 'Long (25 December 2026)', 'medium': 'Medium (Dec 25, 2026)',
                       'us': 'US (12/25/2026)', 'eu': 'EU (25/12/2026)', 'iso': 'ISO (2026-12-25)'}
        return render_template(
            'journal_entries/print_preprinted.html',
            entry=entry,
            lines=entry.lines.order_by(JournalEntryLine.line_number).all(),
            layout=get_layout(entry.branch_id),
            can_edit_layout=current_user.can_edit_print_layout,
            field_labels=FIELD_LABELS, column_labels=COLUMN_LABELS,
            paper_sizes=PAPER_SIZES, paper_labels=PAPER_LABELS,
            date_formats=DATE_FORMATS, date_labels=date_labels,
            font_groups=FONT_GROUPS, signatory_ids=set(TEXT_KEYS),
        )

    company = {
        'name': AppSettings.get_setting('company_name', ''),
        'address': AppSettings.get_setting('company_address', ''),
        'tin': AppSettings.get_setting('company_tin', ''),
    }
    return render_template('journal_entries/print.html', entry=entry,
                           company=company, printed_at=ph_now())


@journal_entries_bp.route('/journal-entries/print-layout', methods=['POST'])
@login_required
def save_jv_print_layout():
    """Persist the JV pre-printed layout JSON (full-access only)."""
    if not current_user.can_edit_print_layout:
        abort(403)
    data = request.get_json(silent=True) or {}
    clean = save_layout(data, current_user.username, session.get('selected_branch_id'))
    return jsonify(ok=True, layout=clean)


@journal_entries_bp.route('/journal-entries/<int:id>/post', methods=['POST'])
@login_required
@accountant_or_admin_required
def post(id):
    """Post journal entry (makes it final)."""
    entry = _get_entry_or_404(id)

    if entry.status != 'draft':
        flash('Only draft journal entries can be posted.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    if not entry.is_balanced:
        flash('Cannot post unbalanced journal entry!', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    # Re-validate the period at post, like create does -- a draft dated before a close
    # must not be posted into the closed period after the fact.
    if not validate_transaction_date_with_flash(entry.entry_date, 'journal entry'):
        return redirect(url_for('journal_entries.view', id=id))

    try:
        entry.status = 'posted'
        entry.posted_by_id = current_user.id
        entry.posted_at = ph_now()
        db.session.commit()

        log_audit(
            module='journal_entry',
            action='post',
            record_id=entry.id,
            record_identifier=f'{entry.entry_number} - {entry.description}',
            notes=f'Journal entry posted by {current_user.username}'
        )

        flash(f'Journal Entry "{entry.entry_number}" posted successfully!', 'success')
    except Exception as e:
        from flask import current_app
        from app.errors.utils import log_exception
        current_app.logger.error(f"Error posting journal entry", exc_info=True)
        log_exception(e, severity='ERROR', module='journal_entries.post')
        db.session.rollback()
        flash('An error occurred while posting the journal entry. Please try again.', 'error')

    return redirect(url_for('journal_entries.view', id=id))


@journal_entries_bp.route('/journal-entries/<int:id>/cancel', methods=['POST'])
@login_required
@accountant_or_admin_required
def cancel(id):
    """Cancel a journal voucher: it leaves the books, no reversal entry (CANC-M, owner 2 Dec
    2026, which takes in CANC-3). A reason of 10+ characters is required and kept in the
    audit row; the voucher's own month must be open; a document's own entry, either half of
    a reversal, a bank-cleared line or a fixed-asset tag refuses."""
    entry = _get_entry_or_404(id)

    if entry.status == 'cancelled':
        flash('Journal entry is already cancelled.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    cancel_reason = request.form.get('cancel_reason', '').strip()
    if len(cancel_reason) < 10:
        flash('Cancellation reason must be at least 10 characters.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    owner = _document_owner_of(entry)
    if owner:
        flash(f'Cannot cancel {entry.display_number}: this entry {owner}.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    from app.fixed_assets.services import get_tags_for_document
    tagged_assets = get_tags_for_document('jv', entry.id)
    if tagged_assets:
        codes = ', '.join(a.code for a in tagged_assets)
        flash(f'Cannot cancel: linked to fixed asset(s) {codes}. Delete the fixed asset(s) '
             f'first if you need to reverse this entry.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    # Own month only, and not when a line is cleared in a bank reconciliation -- the same
    # rule as a document's cancel. Matters most for replayed legacy books, where cancel is
    # the only in-app change a posted voucher has.
    from app.common.cancel_entry import cancel_refusal
    refusal = cancel_refusal(entry, entry.entry_date, 'JV', entry.display_number)
    if refusal:
        flash(refusal, 'error')
        return redirect(url_for('journal_entries.view', id=id))

    try:
        old_status = entry.status
        entry.status = 'cancelled'
        entry.cancelled_at = ph_now()
        db.session.commit()

        log_audit(
            module='journal_entry',
            action='cancel',
            record_id=entry.id,
            record_identifier=f'{entry.entry_number} - {entry.description}',
            old_values={'status': old_status},
            new_values={'status': 'cancelled', 'cancel_reason': cancel_reason},
            notes=(f'Journal entry cancelled by {current_user.username}. Reason: '
                   f'{cancel_reason}. No reversal entry: out of the books, kept as cancelled '
                   f'({entry.total_debit or 0:,.2f}).')
        )

        flash(f'Journal Entry "{entry.display_number}" cancelled. It is out of the books; '
              'no reversal entry was made.', 'warning')
    except Exception as e:
        from flask import current_app
        from app.errors.utils import log_exception
        current_app.logger.error(f"Error cancelling journal entry", exc_info=True)
        log_exception(e, severity='ERROR', module='journal_entries.cancel')
        db.session.rollback()
        flash('An error occurred while cancelling the journal entry. Please try again.', 'error')

    return redirect(url_for('journal_entries.view', id=id))


@journal_entries_bp.route('/journal-entries/<int:id>/delete', methods=['POST'])
@login_required
@accountant_or_admin_required
def delete(id):
    """Delete a draft journal entry; the administrator may also hard-delete a POSTED voucher
    (owner, 6 Oct 2026; bug report #6): the entry and its lines leave the books, its number
    is free again, and the audit row keeps a full snapshot."""
    entry = _get_entry_or_404(id)

    if entry.status == 'posted' and is_override_user(current_user):
        reason = clean_reason(request.form.get('delete_reason'))
        if not reason:
            flash(REASON_REQUIRED, 'error')
            return redirect(url_for('journal_entries.view', id=id))
        refusal = _admin_override_refusal(entry)
        if refusal:
            flash(f'Cannot delete posted journal entry {entry.entry_number}: {refusal}', 'error')
            return redirect(url_for('journal_entries.view', id=id))
        number, identifier = entry.entry_number, f'{entry.entry_number} - {entry.description}'
        snapshot = journal_entry_snapshot(entry)
        try:
            db.session.delete(entry)   # its lines go with it
            db.session.commit()
        except Exception as e:
            from flask import current_app
            from app.errors.utils import log_exception
            db.session.rollback()
            current_app.logger.error('Error deleting posted journal entry', exc_info=True)
            log_exception(e, severity='ERROR', module='journal_entries.delete')
            flash('An unexpected error occurred while deleting the journal entry. Nothing was '
                  'changed.', 'error')
            return redirect(url_for('journal_entries.view', id=id))
        log_override('journal_entry', 'admin_delete', id, identifier, reason, old_values=snapshot)
        flash(f'Journal Entry "{number}" deleted. Its number is free again.', 'warning')
        return redirect(url_for('journal_entries.list_entries'))

    if entry.status != 'draft':
        flash('Only draft journal entries can be deleted.', 'error')
        return redirect(url_for('journal_entries.view', id=id))

    try:
        old_values = model_to_dict(entry, ['entry_number', 'entry_date', 'description', 'total_debit', 'total_credit', 'status'])
        entry_number = entry.entry_number

        db.session.delete(entry)
        db.session.commit()

        log_delete(
            module='journal_entry',
            record_id=id,
            record_identifier=f'{entry_number}',
            old_values=old_values
        )

        flash(f'Journal Entry "{entry_number}" deleted successfully!', 'success')
    except Exception as e:
        from flask import current_app
        from app.errors.utils import log_exception
        current_app.logger.error(f"Error deleting journal entry", exc_info=True)
        log_exception(e, severity='ERROR', module='journal_entries.delete')
        db.session.rollback()
        flash('An error occurred while deleting the journal entry. Please try again.', 'error')

    return redirect(url_for('journal_entries.list_entries'))
