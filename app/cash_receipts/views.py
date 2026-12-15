from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, session, abort, current_app
from flask_login import login_required, current_user
from functools import wraps
from sqlalchemy.orm import selectinload
from app import db
from app.cash_receipts.models import CashReceiptVoucher, CRVArLine, CRVRevenueLine
from app.sales_invoices.models import SalesInvoice
from app.customers.models import Customer
from app.accounts.models import Account
from app.sales_vat_categories.models import SalesVATCategory
from app.withholding_tax.models import WithholdingTax
from app.common.vat_nature import resolve_sales_nature
from app.audit.utils import log_create, log_update, log_audit, model_to_dict
from app.errors.utils import log_exception
from app.utils import ph_now, this_month_iso
from app.utils_helpers import journal_period, list_date_range, list_period_context
from app.utils.concurrency import (claim_version, conflict_message, submitted_version,
                                    fresh_number_if_collision, flush_or_suggest_fresh_number)
from app.utils.export import export_to_excel, export_to_csv
from app.utils.line_mode import validate_line_mode
from app.utils.wt_labels import wt_label
from app.utils.cache_helpers import get_active_units, get_active_products
from app.settings import AppSettings
from app.periods.utils import validate_transaction_date, validate_transaction_date_with_flash
from app.common.admin_override import (RECONCILED, REASON_REQUIRED, clean_reason,
                                       is_override_user, journal_entry_snapshot, log_override,
                                       reconciled_line_count)
from app.customers.views import build_customer_quick_add_form
from app.journal_entries.utils import generate_entry_number, generate_jv_number
from app.posting.buckets import group_tax_buckets, reconcile_buckets_to_total
from app.utils.branch_scope import require_same_branch
from datetime import date
from decimal import Decimal, InvalidOperation
import json

cash_receipts_bp = Blueprint('cash_receipts', __name__,
                              template_folder='templates')


def accountant_or_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('users.login'))
        if not (current_user.role == 'accountant' or current_user.has_full_access):
            flash('Only Accountants and Administrators can perform this action.', 'error')
            return redirect(url_for('dashboard.index'))
        return f(*args, **kwargs)
    return decorated_function


def staff_or_above_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('users.login'))
        if current_user.role not in ['staff', 'accountant', 'admin', 'chief_accountant']:
            flash('You do not have permission to perform this action.', 'error')
            return redirect(url_for('dashboard.index'))
        return f(*args, **kwargs)
    return decorated_function


VALID_CRV_STATUSES = {'draft', 'posted', 'voided', 'cancelled'}


class CRVLineError(Exception):
    """Raised when a submitted CRV line fails server-side validation.

    Carries a user-facing message that is safe to flash (no internal/DB detail).
    """


@cash_receipts_bp.before_request
def require_branch_selection():
    if current_user.is_authenticated and not session.get('selected_branch_id'):
        flash('Please select a branch to continue.', 'warning')
        return redirect(url_for('users.select_branch'))


def generate_crv_number():
    """Plain continuous 5-digit sequence: 00001, 00002, ... No prefix, no reset.

    Independent running sequence from Sales Invoices (separate table). Each CRV gets
    the next number after the highest existing purely-numeric crv_number; legacy
    prefixed numbers (e.g. 'CR-2026-06-0007') are ignored.
    """
    rows = CashReceiptVoucher.query.with_entities(CashReceiptVoucher.crv_number).all()
    nums = [int(r[0]) for r in rows if r[0] and r[0].isdigit()]
    next_num = (max(nums) + 1) if nums else 1
    return f'{next_num:05d}'


def _get_crv_or_404(id):
    crv = db.get_or_404(CashReceiptVoucher, id)
    require_same_branch(crv)
    return crv


def _get_gl_accounts():
    """Return the AR-Trade and Creditable WHT Receivable control accounts for
    display/preview use. Resolved via accountant-assigned settings
    (app.posting.control_accounts) -- never raises; entries are None when
    unassigned or misconfigured. The posting engine (_post_crv_je) resolves
    these itself with required=True instead of going through this helper."""
    from app.posting.control_accounts import get_control_account
    return {
        'ar': get_control_account('ar_trade', required=False),
        'wt': get_control_account('creditable_wht', required=False),
    }


def _get_all_accounts_for_select():
    """Every active account for the account picker, with `is_group` (a header: it has
    sub-accounts -- shown, not selectable) and `depth`. Its non-group ids are the server-side allowlist."""
    # ACCT-PICK (owner 14 Nov 2026): the one postable-account rule, app/accounts/postable.py.
    from app.accounts.postable import picker_rows
    return picker_rows()


# ---------------------------------------------------------------------------
# VAT / accounting helpers
# ---------------------------------------------------------------------------

def _output_vat_buckets(crv):
    """Group output VAT by VATCategory.output_vat_account. Raises if a VAT-bearing
    revenue line's category has no output account."""
    if Decimal(str(crv.total_vat)) == 0:
        return []
    categories = {c.code: c for c in SalesVATCategory.query.all()}

    def _account_of(line):
        cat = categories.get(line.vat_category)
        return cat.output_vat_account if cat else None

    def _missing_account(line):
        cat = categories.get(line.vat_category)
        label = cat.code if cat else (line.vat_category or 'unknown')
        return (f"VAT category '{label}' has no Output Tax account configured. "
                "Set it in VAT Categories before posting.")

    buckets = group_tax_buckets(
        crv.revenue_lines,
        # Skip non-positive lines (simplified design -- negative lines have no VAT)
        line_skip=lambda line: Decimal(str(line.line_total)) <= Decimal('0'),
        amount_of=lambda line: line.vat_amount,
        account_of=_account_of,
        amount_predicate=lambda amt: amt != Decimal('0.00'),
        on_missing_account=_missing_account,
    )
    # Reconcile only under an explicit VAT override; largest bucket by absolute
    # value (sign-aware); no negative guard (mirrors CDV input VAT).
    return reconcile_buckets_to_total(
        buckets, crv.total_vat, only_if=crv.vat_override, largest_by='abs',
        allow_negative=True,
    )


def _crv_posted_wt(crv):
    """The WHT amount actually booked to Creditable WHT Receivable (10212).

    Under `wt_override` that is the header `crv.total_wt` — a pure override may carry
    no line-level WHT at all, and `total_amount` is already computed from the header
    value (models.py::calculate_totals). Otherwise it is the summed line WHT from
    positive revenue lines only (negative lines never carry WHT).

    Reconciling ONLY on override keeps the non-override path byte-identical, and it is
    what lets fixtures that never call `calculate_totals()` leave `total_wt` unset.

    CRV books a single 10212 leg, mirroring Sales Invoice — `WithholdingTax.receivable_account`
    is not consumed by any posting path. Without this, the cash residual plug silently
    absorbed (override - line_sum) and both legs were misstated.
    """
    if crv.wt_override:
        return Decimal(str(crv.total_wt or 0))
    return sum(
        (Decimal(str(rl.wt_amount or 0))
         for rl in crv.revenue_lines
         if Decimal(str(rl.line_total or 0)) > 0),
        Decimal('0.00'),
    )


def _grouped_ar_lines(crv, ar_account):
    """Group crv.ar_lines by resolved AR account -- same account resolution
    _post_crv_je already used, just aggregated. Returns a list of
    {'account': Account, 'total': Decimal, 'refs': [invoice_number, ...]}
    in first-seen-account order, so a CR settling several invoices that
    share the same AR account posts ONE summed JE line, not one per
    invoice."""
    groups = {}
    for ar_line in crv.ar_lines:
        if ar_line.invoice_id:
            line_ar_account = ar_line.sales_invoice.ar_trade_account or ar_account
        else:
            line_ar_account = ar_account
        if not line_ar_account:
            continue
        g = groups.setdefault(line_ar_account.id,
                              {'account': line_ar_account, 'total': Decimal('0.00'), 'refs': []})
        g['total'] += Decimal(str(ar_line.amount_applied))
        g['refs'].append(ar_line.invoice_number)
    return list(groups.values())


def _post_crv_je(crv, user_id):
    """Create the receipt JE: Cr AR + Cr/Dr Revenue (sign-aware) + Cr/Dr Output VAT; Dr/Cr WHT Recv + Dr/Cr Cash."""
    from app.journal_entries.models import JournalEntry, JournalEntryLine
    from app.posting.control_accounts import get_control_account

    ar_account = get_control_account('ar_trade')
    cash_account = crv.cash_account
    if not cash_account:
        raise ValueError("Cash/Bank account not set on the receipt.")

    wt_account = None
    # WHT: the header value under override, else the positive-line sum.
    total_wt = _crv_posted_wt(crv)
    if total_wt != Decimal('0.00'):
        wt_account = get_control_account('creditable_wht')

    je_status = 'posted' if crv.status == 'posted' else 'draft'
    je = JournalEntry(
        entry_number=generate_entry_number(crv.branch_id),
        entry_date=crv.crv_date,
        description=f'CR {crv.crv_number} — {crv.customer_name}',
        reference=crv.crv_number,
        entry_type='receipt',
        branch_id=crv.branch_id,
        created_by_id=user_id,
        status=je_status,
        posted_by_id=user_id if je_status == 'posted' else None,
        posted_at=ph_now() if je_status == 'posted' else None,
        is_balanced=False,
        total_debit=Decimal('0.00'),
        total_credit=Decimal('0.00'),
    )
    db.session.add(je)
    db.session.flush()

    line_num = 1
    all_lines = []

    # Credit: AR per applied invoice/memo, grouped by resolved AR account so
    # multiple invoices sharing one account post as a SINGLE summed line. An
    # invoice settlement inherits the SPECIFIC SalesInvoice's own AR-Trade
    # account (set when that invoice posted); a Sales Memo (debit-note)
    # settlement has no per-transaction field in this codebase, so it always
    # uses the global default.
    for g in _grouped_ar_lines(crv, ar_account):
        jl = JournalEntryLine(
            entry_id=je.id, line_number=line_num, account_id=g['account'].id,
            description=f"AR Collection: {', '.join(g['refs'])}",
            debit_amount=Decimal('0.00'),
            credit_amount=g['total'])
        db.session.add(jl); all_lines.append(jl); line_num += 1

    # Revenue lines: positive → Cr Revenue (VAT-extracted); negative → Dr Revenue (bare, no VAT)
    positive_auto_vat = sum(
        Decimal(str(rl.vat_amount or 0))
        for rl in crv.revenue_lines
        if Decimal(str(rl.line_total or 0)) > 0
    )
    override_delta = (Decimal(str(crv.total_vat)) - positive_auto_vat
                      if crv.vat_override else Decimal('0.00'))
    first_positive_revenue = True
    for rl in crv.revenue_lines:
        if not rl.account_id:
            continue
        line_total = Decimal(str(rl.line_total or 0))
        if line_total < Decimal('0.00'):
            # Negative line: bare amount only — no VAT, no WHT
            jl = JournalEntryLine(
                entry_id=je.id, line_number=line_num, account_id=rl.account_id,
                description=rl.description or '',
                debit_amount=abs(line_total), credit_amount=Decimal('0.00'))
            db.session.add(jl); all_lines.append(jl); line_num += 1
        else:
            # Positive line: VAT-inclusive extraction + override absorber on first positive
            net_base = line_total - Decimal(str(rl.vat_amount or 0))
            if first_positive_revenue:
                net_base -= override_delta
                first_positive_revenue = False
            if net_base >= Decimal('0.00'):
                dr, cr = Decimal('0.00'), net_base
            else:
                dr, cr = abs(net_base), Decimal('0.00')
            jl = JournalEntryLine(
                entry_id=je.id, line_number=line_num, account_id=rl.account_id,
                description=rl.description or '',
                debit_amount=dr, credit_amount=cr)
            db.session.add(jl); all_lines.append(jl); line_num += 1

    # Output VAT buckets — sign-aware
    for vat_acct, vat_amt in _output_vat_buckets(crv):
        if vat_amt > Decimal('0.00'):
            dr, cr = Decimal('0.00'), vat_amt
        elif vat_amt < Decimal('0.00'):
            dr, cr = abs(vat_amt), Decimal('0.00')
        else:
            continue
        jl = JournalEntryLine(
            entry_id=je.id, line_number=line_num, account_id=vat_acct.id,
            description=f'Output VAT: {crv.crv_number}',
            debit_amount=dr, credit_amount=cr)
        db.session.add(jl); all_lines.append(jl); line_num += 1

    # Creditable WHT Receivable — sign-aware
    if wt_account:
        if total_wt > Decimal('0.00'):
            wt_dr, wt_cr = total_wt, Decimal('0.00')
        else:
            wt_dr, wt_cr = Decimal('0.00'), abs(total_wt)
        jl = JournalEntryLine(
            entry_id=je.id, line_number=line_num, account_id=wt_account.id,
            description=f'Creditable WHT: {crv.crv_number}',
            debit_amount=wt_dr, credit_amount=wt_cr)
        db.session.add(jl); all_lines.append(jl); line_num += 1

    # Cash line — computed from net residual of all other lines
    sum_cr = sum((l.credit_amount for l in all_lines), Decimal('0.00'))
    sum_dr = sum((l.debit_amount for l in all_lines), Decimal('0.00'))
    cash_net = sum_cr - sum_dr   # positive = cash comes in (Dr Cash); negative = cash goes out (Cr Cash)
    if cash_net >= Decimal('0.00'):
        cash_dr, cash_cr = cash_net, Decimal('0.00')
    else:
        cash_dr, cash_cr = Decimal('0.00'), abs(cash_net)
    cash_line = JournalEntryLine(
        entry_id=je.id, line_number=line_num, account_id=cash_account.id,
        description=f'CR {crv.crv_number} — {crv.customer_name}',
        debit_amount=cash_dr, credit_amount=cash_cr)
    db.session.add(cash_line); all_lines.append(cash_line)

    db.session.flush()
    je.calculate_totals()
    if not je.is_balanced:
        raise ValueError(
            f"CRV JE is not balanced (debit={je.total_debit}, credit={je.total_credit}). "
            "Ensure every revenue line has a revenue account assigned.")
    return je


def _create_crv_reversal_je(crv, reversal_date, user_id):
    """Swap all debits/credits from the CRV's original JE."""
    from app.journal_entries.models import JournalEntry, JournalEntryLine

    source_je = crv.journal_entry
    if source_je is None:
        raise ValueError(f'CRV {crv.crv_number} has no journal entry to reverse.')

    entry_number = generate_jv_number(crv.branch_id)  # reversal is a General Journal entry
    je = JournalEntry(
        entry_number=entry_number,
        entry_date=reversal_date,
        description=f'CRV Cancel — {crv.crv_number} (reversal)',
        reference=f'CANCEL-{crv.crv_number}',
        entry_type='reversal',
        is_reversing=True,
        reversed_entry_id=source_je.id,
        branch_id=crv.branch_id,
        created_by_id=user_id,
        status='posted',
        posted_by_id=user_id,
        posted_at=ph_now(),
        is_balanced=False,
        total_debit=Decimal('0.00'),
        total_credit=Decimal('0.00')
    )
    db.session.add(je)
    db.session.flush()

    for i, src in enumerate(source_je.lines.all(), start=1):
        rev = JournalEntryLine(
            entry_id=je.id, line_number=i,
            account_id=src.account_id,
            description=f'Cancel: {src.description}',
            debit_amount=src.credit_amount,
            credit_amount=src.debit_amount
        )
        db.session.add(rev)

    db.session.flush()
    je.calculate_totals()
    return je


def _debits_first(rows):
    """Presentation rule: DEBIT legs before CREDIT legs (a posted voucher stores its JE
    credit-first, so stored order would show credits above debits). Intra-group order is
    preserved. See [[crv-cdv-je-debit-order]]."""
    debits = [r for r in rows if (r['debit'] or 0) > 0]
    credits = [r for r in rows if not ((r['debit'] or 0) > 0)]
    return debits + credits


def _build_crv_je_preview(crv):
    """Return [{code, name, debit, credit}] for the JE section on the detail page,
    always debits-first.

    If the CRV has a stored JE, read from it.
    If draft (no stored JE), compute what _post_crv_je would produce.
    """
    if crv.journal_entry:
        return _debits_first([
            {
                'code': line.account.code if line.account else '—',
                'name': line.account.name if line.account else '—',
                'debit': line.debit_amount,
                'credit': line.credit_amount,
            }
            for line in crv.journal_entry.lines.all()
        ])

    # Draft preview: compute inline (mirrors _post_crv_je structure)
    accts = _get_gl_accounts()
    entries = []

    # Credit: AR per applied invoice/memo -- invoice settlements inherit the
    # settled SalesInvoice's own account; memo settlements use the global default.
    for g in _grouped_ar_lines(crv, accts['ar']):
        entries.append({'code': g['account'].code, 'name': g['account'].name,
                        'debit': Decimal('0.00'), 'credit': g['total']})

    # Revenue lines: positive → Cr Revenue (VAT-extracted); negative → Dr Revenue (bare, no VAT)
    positive_auto_vat = sum(
        Decimal(str(rl.vat_amount or 0))
        for rl in crv.revenue_lines
        if Decimal(str(rl.line_total or 0)) > 0
    )
    override_delta = (Decimal(str(crv.total_vat)) - positive_auto_vat
                      if crv.vat_override else Decimal('0.00'))
    first_positive_revenue = True
    for rl in crv.revenue_lines:
        if not rl.account_id or not rl.account:
            continue
        line_total = Decimal(str(rl.line_total or 0))
        if line_total < Decimal('0.00'):
            entries.append({'code': rl.account.code, 'name': rl.account.name,
                            'debit': abs(line_total), 'credit': Decimal('0.00')})
        else:
            net_base = line_total - Decimal(str(rl.vat_amount or 0))
            if first_positive_revenue:
                net_base -= override_delta
                first_positive_revenue = False
            if net_base >= Decimal('0.00'):
                dr, cr = Decimal('0.00'), net_base
            else:
                dr, cr = abs(net_base), Decimal('0.00')
            entries.append({'code': rl.account.code, 'name': rl.account.name,
                            'debit': dr, 'credit': cr})

    # Output VAT buckets — sign-aware
    try:
        vat_buckets = _output_vat_buckets(crv)
    except ValueError as e:
        vat_buckets = []
        vat_amount = Decimal(str(crv.total_vat))
        if vat_amount != Decimal('0.00'):
            entries.append({'code': '—', 'name': str(e),
                            'debit': Decimal('0.00'), 'credit': abs(vat_amount)})

    for vat_acct, vat_amt in vat_buckets:
        if vat_amt > Decimal('0.00'):
            entries.append({'code': vat_acct.code, 'name': vat_acct.name,
                            'debit': Decimal('0.00'), 'credit': vat_amt})
        elif vat_amt < Decimal('0.00'):
            entries.append({'code': vat_acct.code, 'name': vat_acct.name,
                            'debit': abs(vat_amt), 'credit': Decimal('0.00')})

    # WHT Receivable — header value under override, else the positive-line sum.
    # Must agree with _post_crv_je or the preview shows the user a different JE
    # than the one that will be booked.
    total_wt = _crv_posted_wt(crv)
    if total_wt != Decimal('0.00') and accts['wt']:
        if total_wt > Decimal('0.00'):
            entries.append({'code': accts['wt'].code, 'name': accts['wt'].name,
                            'debit': total_wt, 'credit': Decimal('0.00')})
        else:
            entries.append({'code': accts['wt'].code, 'name': accts['wt'].name,
                            'debit': Decimal('0.00'), 'credit': abs(total_wt)})

    # Cash line — computed from net residual
    if crv.cash_account:
        sum_cr = sum(e['credit'] for e in entries)
        sum_dr = sum(e['debit'] for e in entries)
        cash_net = sum_cr - sum_dr
        if cash_net >= Decimal('0.00'):
            entries.append({'code': crv.cash_account.code, 'name': crv.cash_account.name,
                            'debit': cash_net, 'credit': Decimal('0.00')})
        else:
            entries.append({'code': crv.cash_account.code, 'name': crv.cash_account.name,
                            'debit': Decimal('0.00'), 'credit': abs(cash_net)})

    return _debits_first(entries)


# ---------------------------------------------------------------------------
# Import form
# ---------------------------------------------------------------------------
from app.cash_receipts.forms import CashReceiptForm


# ---------------------------------------------------------------------------
# Override helpers
# ---------------------------------------------------------------------------

def _apply_crv_overrides(crv):
    """Apply VAT/WT manual overrides from request.form to crv."""
    import decimal as _decimal
    vat_override = request.form.get('vat_override') == '1'
    wt_override = request.form.get('wt_override') == '1'
    crv.vat_override = vat_override
    crv.wt_override = wt_override
    if vat_override:
        try:
            vat_val = Decimal(request.form.get('vat_override_value', '0') or '0')
            if vat_val < 0:
                raise ValueError('negative')
        except (_decimal.InvalidOperation, ValueError):
            db.session.rollback()
            flash('Invalid VAT override value.', 'danger')
            return redirect(url_for('cash_receipts.list_crvs'))
        crv.total_vat = vat_val
    if wt_override:
        try:
            wt_val = Decimal(request.form.get('wt_override_value', '0') or '0')
            if wt_val < 0:
                raise ValueError('negative')
        except (_decimal.InvalidOperation, ValueError):
            db.session.rollback()
            flash('Invalid WHT override value.', 'danger')
            return redirect(url_for('cash_receipts.list_crvs'))
        crv.total_wt = wt_val
    crv.total_amount = crv.total_ar_applied + crv.total_revenue - crv.total_wt
    return None


def _apply_ar_collections(crv):
    """Increase amount_paid and reduce balance on CRV post, for the settled document.

    Each AR line settles either a Sales Invoice or a debit note (Phase 2b). Both carry
    amount_paid/balance/total_amount, so the arithmetic is shared. An invoice also flips
    its lifecycle status (posted -> partially_paid -> paid); a debit note is balance-only
    tracking and stays 'posted'.
    """
    for ar_line in crv.ar_lines:
        doc = ar_line.sales_invoice or ar_line.sales_memo
        amount_applied = Decimal(str(ar_line.amount_applied))
        current_balance = Decimal(str(doc.balance))
        if amount_applied > current_balance:
            raise ValueError(
                f'Cannot post: collection on {ar_line.invoice_number} ({amount_applied}) '
                f'exceeds its current open balance ({current_balance}).')
        doc.amount_paid = Decimal(str(doc.amount_paid)) + amount_applied
        doc.balance = Decimal(str(doc.total_amount)) - doc.amount_paid
        if ar_line.sales_invoice is not None:
            if doc.balance <= 0:
                doc.status = 'paid'
            elif doc.amount_paid > 0:
                doc.status = 'partially_paid'


def _reverse_ar_collections(crv):
    """Reverse the settled document's amounts on CRV cancel. Raises on inconsistency."""
    for ar_line in crv.ar_lines:
        doc = ar_line.sales_invoice or ar_line.sales_memo
        new_paid = Decimal(str(doc.amount_paid)) - Decimal(str(ar_line.amount_applied))
        if new_paid < 0:
            raise ValueError(
                f'Cannot cancel: reversing collection on {ar_line.invoice_number} '
                f'would result in negative amount_paid.')
        doc.amount_paid = new_paid
        doc.balance = Decimal(str(doc.total_amount)) - new_paid
        if ar_line.sales_invoice is not None and doc.status in ('paid', 'partially_paid'):
            doc.status = 'posted' if doc.amount_paid <= 0 else 'partially_paid'


# ---------------------------------------------------------------------------
# Administrator override (owner, 2026-10-06/07): edit or delete after posting
# ---------------------------------------------------------------------------

#: Statuses the administrator may hard-delete. A cancelled receipt is not among them:
#: its reversal JE is already part of the books.
ADMIN_DELETABLE_STATUSES = ('draft', 'posted', 'voided')

_CRV_AUDIT_FIELDS = ['crv_number', 'crv_date', 'customer_name', 'payment_method',
                     'total_amount', 'status']


def _admin_override_refusal(crv):
    """Why the administrator may NOT edit or delete this posted receipt, or None.
    A closed period and a bank-reconciled JE line still refuse."""
    ok, period_msg = validate_transaction_date(crv.crv_date, 'Cash Receipt Voucher')
    if not ok:
        return period_msg
    if reconciled_line_count(crv.journal_entry_id):
        return RECONCILED
    return None


def _crv_audit_state(crv):
    """The fields an administrator's edit can change, for its audit diff."""
    state = model_to_dict(crv, _CRV_AUDIT_FIELDS + ['customer_id', 'notes', 'check_number',
                                                    'check_date', 'cash_account_id'])
    state['lines'] = '; '.join(
        [f'{l.invoice_number} {l.amount_applied}' for l in crv.ar_lines]
        + [f'{l.account.code if l.account else l.account_id} {l.line_total}'
           for l in crv.revenue_lines])
    return state


def _crv_snapshot(crv):
    """Everything a hard delete removes, JSON-safe, for its audit row."""
    return {
        'crv_number': crv.crv_number,
        'crv_date': crv.crv_date.isoformat() if crv.crv_date else None,
        'branch_id': crv.branch_id,
        'status': crv.status,
        'customer_id': crv.customer_id,
        'customer_name': crv.customer_name,
        'payment_method': crv.payment_method,
        'check_number': crv.check_number,
        'check_date': crv.check_date.isoformat() if crv.check_date else None,
        'cash_account': crv.cash_account.code if crv.cash_account else None,
        'notes': crv.notes,
        'total_amount': str(crv.total_amount or 0),
        'ar_lines': [{'invoice_number': l.invoice_number,
                      'original_balance': str(l.original_balance),
                      'amount_applied': str(l.amount_applied)} for l in crv.ar_lines],
        'revenue_lines': [{'description': l.description,
                           'account': l.account.code if l.account else l.account_id,
                           'line_total': str(l.line_total or 0)} for l in crv.revenue_lines],
        'journal_entry': journal_entry_snapshot(crv.journal_entry),
    }


# ---------------------------------------------------------------------------
# Open invoices JSON endpoint
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/open-invoices')
@login_required
@staff_or_above_required
def open_invoices():
    """JSON list of open sales invoices for a customer in the current branch."""
    customer_id = request.args.get('customer_id', type=int)
    if not customer_id:
        return jsonify([])
    branch_id = session.get('selected_branch_id')
    invs = SalesInvoice.query.filter(
        SalesInvoice.branch_id == branch_id,
        SalesInvoice.customer_id == customer_id,
        SalesInvoice.status.in_(['posted', 'partially_paid']),
        SalesInvoice.balance > 0,
    ).order_by(SalesInvoice.invoice_date).all()
    # Each invoice's own resolved AR-Trade account -- fallback to the global default
    # mirrors the server-side resolution in the JE builders
    # (BUG-CDCR-LIVE-PREVIEW-IGNORES-PER-LINE-ACCOUNT). The client-side live JE
    # preview needs this to bucket settlement rows per-account instead of lumping
    # every invoice into one row.
    global_ar = _get_gl_accounts()['ar']
    items = [{
        'id': i.id,
        'type': 'invoice',
        'invoice_number': i.invoice_number,
        'invoice_date': i.invoice_date.isoformat(),
        'due_date': i.due_date.isoformat() if i.due_date else None,
        'balance': float(i.balance),
        'account_code': i.ar_trade_account.code if i.ar_trade_account else (global_ar.code if global_ar else None),
        'account_name': i.ar_trade_account.name if i.ar_trade_account else (global_ar.name if global_ar else None),
    } for i in invs]
    # Phase 2b: a posted debit note is itself a collectible receivable — a CRV can
    # settle it just like an invoice. Union them in, tagged so the parser routes each
    # AR line to the right document (SalesInvoice vs SalesMemo).
    from app.sales_memos.models import SalesMemo
    debit_notes = SalesMemo.query.filter(
        SalesMemo.memo_type == 'debit',
        SalesMemo.branch_id == branch_id,
        SalesMemo.customer_id == customer_id,
        SalesMemo.status == 'posted',
        SalesMemo.balance > 0,
    ).order_by(SalesMemo.memo_date).all()
    # Sales Memos carry NO per-transaction AR-Trade override field (confirmed: spec
    # decision 2/CR settlement fallback (memo)) -- a debit-note settlement ALWAYS
    # resolves to the global default, regardless of any SI-level override elsewhere
    # in the same voucher.
    items.extend({
        'id': m.id,
        'type': 'debit_note',
        'invoice_number': m.memo_number,
        'invoice_date': m.memo_date.isoformat() if m.memo_date else None,
        'due_date': None,
        'balance': float(m.balance),
        'account_code': global_ar.code if global_ar else None,
        'account_name': global_ar.name if global_ar else None,
    } for m in debit_notes)
    return jsonify(items)


# ---------------------------------------------------------------------------
# Line-item parsing
# ---------------------------------------------------------------------------

def _parse_and_attach_revenue_lines(crv, revenue_lines_json):
    """Parse a JSON string of revenue lines and attach CRVRevenueLine objects to crv.

    Reads the 5 itemization fields (quantity, unit_price, uom_id → unit_of_measure_id,
    uom_text, product_id) in addition to the original fields. calculate_amounts() then
    derives amount = qty × unit_price when both are set.
    """
    try:
        revenue_lines = json.loads(revenue_lines_json) if revenue_lines_json else []
    except (json.JSONDecodeError, TypeError):
        revenue_lines = []

    def _dec(v):
        """Return Decimal(v) or None on missing/null/invalid input."""
        try:
            return Decimal(str(v)) if v not in (None, '', 'null') else None
        except (InvalidOperation, TypeError):
            return None

    def _int(v):
        """Return int(v) or None on missing/null/invalid input."""
        try:
            return int(v) if v and str(v).strip() not in ('', 'null') else None
        except (ValueError, TypeError):
            return None

    leaf_account_ids = {a['id'] for a in _get_all_accounts_for_select() if not a['is_group']}
    for idx, item in enumerate(revenue_lines, start=1):
        try:
            amount = Decimal(str(item.get('amount', 0)))
        except (ValueError, TypeError, InvalidOperation):
            raise CRVLineError('A revenue line amount is invalid.')
        account_id = int(item['account_id']) if item.get('account_id') else None
        if account_id is None:
            raise CRVLineError('Each revenue line must have an account assigned.')
        if account_id not in leaf_account_ids:
            raise CRVLineError('Each revenue line must use a valid, postable account.')
        vat_rate = Decimal('0.00')
        vat_category = item.get('vat_category')
        if vat_category:
            vat_cat = SalesVATCategory.query.filter_by(code=vat_category, is_active=True).first()
            if vat_cat:
                vat_rate = Decimal(str(vat_cat.rate))
        wt_id = int(item['wt_id']) if item.get('wt_id') else None
        wt_rate = None
        if wt_id:
            wt_obj = db.session.get(WithholdingTax, wt_id)
            if wt_obj:
                wt_rate = wt_obj.rate
        qty = _dec(item.get('quantity'))
        unit_price = _dec(item.get('unit_price'))
        try:
            validate_line_mode(_int(item.get('product_id')), qty, unit_price,
                               amount, line_number=idx)
        except ValueError as e:
            raise CRVLineError(str(e))

        rev_line = CRVRevenueLine(
            line_number=idx,
            description=item.get('description', ''),
            amount=amount,
            quantity=qty,
            unit_price=unit_price,
            uom_text=(item.get('uom_text') or None),
            unit_of_measure_id=_int(item.get('uom_id')),
            product_id=_int(item.get('product_id')),
            vat_category=vat_category,
            vat_nature=resolve_sales_nature(vat_category),
            vat_rate=vat_rate,
            account_id=account_id,
            wt_id=wt_id,
            wt_rate=wt_rate,
        )
        rev_line.calculate_amounts()
        # Negative lines: no VAT, no WHT (zero out what calculate_amounts stored)
        if (rev_line.amount or Decimal('0')) < Decimal('0'):
            rev_line.vat_amount = Decimal('0.00')
            rev_line.wt_amount = Decimal('0.00')
        crv.revenue_lines.append(rev_line)


def _parse_line_items(crv):
    ar_lines_data = request.form.getlist('ar_lines')
    ar_lines = json.loads(ar_lines_data[0]) if ar_lines_data and ar_lines_data[0] else []
    from app.sales_memos.models import SalesMemo
    for idx, item in enumerate(ar_lines, start=1):
        try:
            ref_id = int(item['invoice_id'])
            amount_applied = Decimal(str(item['amount_applied']))
        except (KeyError, ValueError, TypeError, InvalidOperation):
            raise CRVLineError('An AR line is malformed — please re-select the invoice and try again.')
        # Phase 2b: a line settles EITHER a Sales Invoice OR a posted debit note. The
        # picker tags each open item with `type`; route to the right document and set
        # exactly one of {invoice_id, sales_memo_id} on the CRVArLine.
        if (item.get('type') or 'invoice') == 'debit_note':
            memo = SalesMemo.query.filter_by(
                id=ref_id, memo_type='debit', status='posted',
                branch_id=crv.branch_id, customer_id=crv.customer_id
            ).first()
            if not memo:
                raise CRVLineError('A selected debit note is not available for this customer and branch.')
            if amount_applied <= 0 or amount_applied > memo.balance:
                raise CRVLineError(
                    f'Amount to collect for {memo.memo_number} must be between 0.01 and the '
                    f'open balance ({memo.balance:,.2f}).'
                )
            crv.ar_lines.append(CRVArLine(
                line_number=idx,
                sales_memo_id=memo.id,
                invoice_number=memo.memo_number,
                original_balance=memo.balance,
                amount_applied=amount_applied,
            ))
            continue
        inv = SalesInvoice.query.filter_by(
            id=ref_id, branch_id=crv.branch_id, customer_id=crv.customer_id
        ).first()
        if not inv:
            raise CRVLineError('A selected invoice is not available for this customer and branch.')
        if amount_applied <= 0 or amount_applied > inv.balance:
            raise CRVLineError(
                f'Amount to collect for {inv.invoice_number} must be between 0.01 and the '
                f'open balance ({inv.balance:,.2f}).'
            )
        crv.ar_lines.append(CRVArLine(
            line_number=idx,
            invoice_id=inv.id,
            invoice_number=inv.invoice_number,
            original_balance=inv.balance,
            amount_applied=amount_applied,
        ))

    revenue_lines_data = request.form.getlist('revenue_lines')
    revenue_lines_json = revenue_lines_data[0] if revenue_lines_data and revenue_lines_data[0] else '[]'
    _parse_and_attach_revenue_lines(crv, revenue_lines_json)


# ---------------------------------------------------------------------------
# Form context helper
# ---------------------------------------------------------------------------

def _units_for_form():
    return [u.to_dict() for u in get_active_units()]


def _products_for_form():
    return [p.to_dict() for p in get_active_products()]


def _form_context(all_accounts=None):
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.name).all()
    if all_accounts is None:
        all_accounts = _get_all_accounts_for_select()
    vat_categories = [v.to_dict() for v in SalesVATCategory.query.filter_by(is_active=True).order_by(SalesVATCategory.code).all()]
    _accts = _get_gl_accounts()
    gl_accounts = {
        'ar': {'code': _accts['ar'].code, 'name': _accts['ar'].name} if _accts['ar'] else None,
        'wt': {'code': _accts['wt'].code, 'name': _accts['wt'].name} if _accts['wt'] else None,
    }
    _whts_raw = WithholdingTax.query.filter_by(is_active=True).order_by(WithholdingTax.code).all()
    all_whts = [{**w.to_dict(), 'label': wt_label(w.to_dict(), 'sales')} for w in _whts_raw]
    customer_quick_add_whts = WithholdingTax.query.filter_by(is_active=True).order_by(WithholdingTax.code).all()
    return dict(customers=customers, all_accounts=all_accounts,
                vat_categories=vat_categories,
                all_whts=all_whts,
                gl_accounts=gl_accounts,
                customer_quick_add_form=build_customer_quick_add_form(),
                customer_quick_add_whts=customer_quick_add_whts,
                units=_units_for_form(),
                products=_products_for_form())


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts')
@login_required
def list_crvs():
    from app.cash_receipts.utils import compute_crv_summary
    page = request.args.get('page', 1, type=int)
    per_page = 50
    branch_id = session.get('selected_branch_id')
    query = CashReceiptVoucher.query.filter_by(branch_id=branch_id)

    status_filter = request.args.get('status', 'all')
    if status_filter in VALID_CRV_STATUSES:
        query = query.filter_by(status=status_filter)

    customer_filter = request.args.get('customer', 'all')
    if customer_filter != 'all':
        try:
            query = query.filter_by(customer_id=int(customer_filter))
        except ValueError:
            pass

    q = request.args.get('q', '').strip()
    if q:
        like = f'%{q}%'
        query = query.filter(db.or_(
            CashReceiptVoucher.crv_number.ilike(like),
            CashReceiptVoucher.customer_name.ilike(like)
        ))

    # From / To open on the current month; any search spans all dates (list_date_range).
    date_from, date_to, _ = list_date_range(request.args, q)
    if date_from:
        try:
            query = query.filter(CashReceiptVoucher.crv_date >= date.fromisoformat(date_from))
        except ValueError:
            pass

    if date_to:
        try:
            query = query.filter(CashReceiptVoucher.crv_date <= date.fromisoformat(date_to))
        except ValueError:
            pass

    pm_filter = request.args.get('payment_method', 'all')
    if pm_filter != 'all':
        query = query.filter_by(payment_method=pm_filter)

    # id DESC is a TIEBREAKER, not decoration: the list paginates, and an
    # unstable sort lets tied rows reorder between queries, so a row can
    # appear on two pages or on neither. Never order by the document
    # NUMBER -- it is a user-typed string, and '9999' sorts above '10000'.
    # Matches the PO/PR/SO/DR/memo lists, which already do this.
    query = query.order_by(CashReceiptVoucher.crv_date.desc(),
                           CashReceiptVoucher.id.desc())
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    summary = compute_crv_summary(branch_id)
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.name).all()

    return render_template('cash_receipts/list.html',
                           crvs=pagination.items,
                           pagination=pagination,
                           customers=customers,
                           summary=summary,
                           today=ph_now().date(),
                           status_filter=status_filter,
                           customer_filter=customer_filter,
                           pm_filter=pm_filter,
                           **list_period_context(request.args))


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/create', methods=['GET', 'POST'])
@login_required
@staff_or_above_required
def create():
    form = CashReceiptForm()
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.code).all()
    form.customer_id.choices = [(c.id, f'{c.code} - {c.name}') for c in customers]
    all_accounts = _get_all_accounts_for_select()
    from app.bank_accounts.service import cash_bank_account_choices
    form.cash_account_id.choices = [(0, '-- Select Account --')] + cash_bank_account_choices(
        session.get('selected_branch_id'))

    def _render_form():
        is_post = request.method == 'POST'
        return render_template('cash_receipts/form.html', form=form, crv=None,
                               restore_ar_lines=request.form.get('ar_lines', '') if is_post else '',
                               restore_revenue_lines=request.form.get('revenue_lines', '') if is_post else '',
                               **_form_context(all_accounts=all_accounts))

    if form.validate_on_submit():
        if not validate_transaction_date_with_flash(form.crv_date.data, 'Cash Receipt Voucher'):
            return _render_form()
        submitted_number = form.crv_number.data
        fresh = fresh_number_if_collision(CashReceiptVoucher, 'crv_number',
                                           submitted_number, generate_crv_number)
        if fresh:
            form.crv_number.data = fresh
            flash(f'CR Number "{submitted_number}" was just taken by another entry -- '
                  f'a new number ({fresh}) has been suggested below. Please review and '
                  'Save again.', 'error')
            return _render_form()
        try:
            customer = db.session.get(Customer, form.customer_id.data)
            if not customer:
                flash('Selected customer not found.', 'error')
                return _render_form()

            crv = CashReceiptVoucher(
                branch_id=session.get('selected_branch_id'),
                crv_number=form.crv_number.data,
                crv_date=form.crv_date.data,
                customer_id=customer.id,
                customer_name=customer.name,
                customer_tin=customer.tin,
                payment_method=form.payment_method.data,
                check_number=form.check_number.data or None,
                check_date=form.check_date.data or None,
                check_bank=form.check_bank.data or None,
                cash_account_id=form.cash_account_id.data,
                notes=form.notes.data,
                status='draft',
                created_by_id=current_user.id
            )
            _parse_line_items(crv)
            crv.calculate_totals()
            err = _apply_crv_overrides(crv)
            if err:
                return err

            db.session.add(crv)
            # Backstop for the pre-check above: a genuinely simultaneous request can pass
            # it before either has committed, so the real collision surfaces here instead.
            fresh = flush_or_suggest_fresh_number(crv, CashReceiptVoucher, 'crv_number',
                                                   generate_crv_number)
            if fresh:
                form.crv_number.data = fresh
                flash(f'CR Number "{submitted_number}" was just taken by another entry '
                      f'(concurrent submission) -- a new number ({fresh}) has been '
                      f'suggested below. Please review and Save again.', 'error')
                return _render_form()

            je = _post_crv_je(crv, current_user.id)
            crv.journal_entry_id = je.id
            db.session.commit()

            log_create(
                module='cash_receipt',
                record_id=crv.id,
                record_identifier=f'{crv.crv_number} - {crv.customer_name}',
                new_values=model_to_dict(crv, ['crv_number', 'crv_date', 'customer_name',
                                               'payment_method', 'total_amount', 'status'])
            )
            flash(f'CRV "{crv.crv_number}" entered successfully!', 'success')
            return redirect(url_for('cash_receipts.view', id=crv.id))

        except CRVLineError as ce:
            db.session.rollback()
            flash(str(ce), 'error')
            return _render_form()
        except ValueError as e:
            db.session.rollback()
            flash(str(e), 'error')
            return _render_form()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error('Error creating CRV', exc_info=True)
            log_exception(e, severity='ERROR', module='cash_receipts.create')
            flash('An unexpected error occurred while entering the CRV. Please try '
                  'again; if it persists, contact your administrator.', 'error')

    if request.method == 'GET':
        form.crv_number.data = generate_crv_number()
        form.crv_date.data = ph_now().date()

    return _render_form()


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@staff_or_above_required
def edit(id):
    crv = _get_crv_or_404(id)
    # The administrator may edit a POSTED receipt in place (owner, 2026-10-07); everyone
    # else, and every other status, keeps the draft-only rule.
    admin_posted = crv.status == 'posted' and is_override_user(current_user)
    if crv.status != 'draft' and not admin_posted:
        flash('Only draft CRVs can be edited.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    if admin_posted:
        refusal = _admin_override_refusal(crv)
        if refusal:
            flash(f'Cannot edit posted CRV {crv.crv_number}: {refusal}', 'error')
            return redirect(url_for('cash_receipts.view', id=id))

    form = CashReceiptForm(obj=crv)
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.code).all()
    form.customer_id.choices = [(c.id, f'{c.code} - {c.name}') for c in customers]
    all_accounts = _get_all_accounts_for_select()
    from app.bank_accounts.service import cash_bank_account_choices
    form.cash_account_id.choices = cash_bank_account_choices(session.get('selected_branch_id'))

    def _render_edit_form():
        """Render the edit form.

        On a failed POST, carry the SUBMITTED lines back -- as create()'s
        _render_form already does -- instead of re-reading the stored ones.
        Re-reading silently replaced the encoder's typed lines with the
        database's, so every bounced edit lost their work. Mirrors CDV.

        The server-side `{% if crv %}` row loop and the JS restore path would
        both emit rows, so the loop is starved with empty lists when a restore
        payload is present.
        """
        ctx = _form_context(all_accounts=all_accounts)
        ctx['admin_posted_edit'] = admin_posted
        if request.method == 'POST':
            return render_template(
                'cash_receipts/form.html', form=form, crv=crv,
                ar_lines=[], revenue_lines=[],
                restore_ar_lines=request.form.get('ar_lines', ''),
                restore_revenue_lines=request.form.get('revenue_lines', ''),
                admin_reason=request.form.get('admin_reason', ''),
                **ctx)
        return render_template(
            'cash_receipts/form.html', form=form, crv=crv,
            ar_lines=[l.to_dict() for l in crv.ar_lines],
            revenue_lines=[l.to_dict() for l in crv.revenue_lines],
            **ctx)

    if form.validate_on_submit():
        admin_reason = None
        if admin_posted:
            admin_reason = clean_reason(request.form.get('admin_reason'))
            if not admin_reason:
                flash(REASON_REQUIRED, 'error')
                return _render_edit_form()
        if not validate_transaction_date_with_flash(form.crv_date.data, 'Cash Receipt Voucher'):
            return _render_edit_form()
        if CashReceiptVoucher.query.filter(
                CashReceiptVoucher.crv_number == form.crv_number.data,
                CashReceiptVoucher.id != crv.id).first():
            flash(f'CR Number "{form.crv_number.data}" already exists. '
                  'Enter the number printed on the receipt.', 'error')
            return _render_edit_form()
        try:
            customer = db.session.get(Customer, form.customer_id.data)
            if not customer:
                flash('Selected customer not found.', 'error')
                return _render_edit_form()
            old_values = _crv_audit_state(crv) if admin_posted else {}

            # Lost-update guard. First write of the request: everything above is
            # read-only, everything below deletes the AR/revenue lines and the
            # linked JE. The check IS the write (conditional UPDATE) -- a
            # read-then-compare races, since BEGIN is deferred until the first write.
            if not claim_version(CashReceiptVoucher, crv.id, submitted_version()):
                db.session.rollback()
                flash(conflict_message('cash_receipt', crv.id), 'error')
                return _render_edit_form()

            crv.crv_number = form.crv_number.data
            crv.crv_date = form.crv_date.data
            crv.customer_id = customer.id
            crv.customer_name = customer.name
            crv.customer_tin = customer.tin
            crv.payment_method = form.payment_method.data
            crv.check_number = form.check_number.data or None
            crv.check_date = form.check_date.data or None
            crv.check_bank = form.check_bank.data or None
            crv.cash_account_id = form.cash_account_id.data
            crv.notes = form.notes.data

            # A posted receipt's collections are already on its invoices. Take them off
            # first, so the edited lines validate against the balances before this receipt
            # -- otherwise every unchanged amount reads as more than the open balance.
            if admin_posted:
                _reverse_ar_collections(crv)
                db.session.flush()

            for ar in list(crv.ar_lines):
                db.session.delete(ar)
            for rev in list(crv.revenue_lines):
                db.session.delete(rev)
            crv.ar_lines = []
            crv.revenue_lines = []
            db.session.flush()

            _parse_line_items(crv)
            crv.calculate_totals()
            err = _apply_crv_overrides(crv)
            if err:
                return err

            # A posted receipt's entry keeps its number and its original posting stamp:
            # the edit corrects the entry, it does not post a new one.
            kept_stamp = None
            if crv.journal_entry_id:
                from app.journal_entries.models import JournalEntry as _JE
                old_je = db.session.get(_JE, crv.journal_entry_id)
                if admin_posted and old_je:
                    kept_stamp = (old_je.entry_number, old_je.created_by_id,
                                  old_je.posted_by_id, old_je.posted_at)
                crv.journal_entry_id = None
                crv.journal_entry = None
                db.session.flush()
                if old_je:
                    db.session.delete(old_je)
                db.session.flush()

            je = _post_crv_je(crv, current_user.id)
            if kept_stamp:
                (je.entry_number, je.created_by_id, je.posted_by_id,
                 je.posted_at) = kept_stamp
            crv.journal_entry_id = je.id
            if admin_posted:
                _apply_ar_collections(crv)
            db.session.commit()

            identifier = f'{crv.crv_number} - {crv.customer_name}'
            if admin_posted:
                log_override('cash_receipt', 'admin_edit_posted', crv.id, identifier,
                             admin_reason, old_values=old_values,
                             new_values=_crv_audit_state(crv))
            else:
                log_update(
                    module='cash_receipt',
                    record_id=crv.id,
                    record_identifier=identifier,
                    old_values={}, new_values={}
                )
            flash(f'CRV "{crv.crv_number}" updated successfully!', 'success')
            return redirect(url_for('cash_receipts.view', id=crv.id))

        except CRVLineError as ce:
            db.session.rollback()
            flash(str(ce), 'error')
            return _render_edit_form()
        except ValueError as e:
            db.session.rollback()
            flash(str(e), 'error')
            return _render_edit_form()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error('Error editing CRV', exc_info=True)
            log_exception(e, severity='ERROR', module='cash_receipts.edit')
            flash('An unexpected error occurred while updating the CRV. Please try '
                  'again; if it persists, contact your administrator.', 'error')

    return _render_edit_form()


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>')
@login_required
def view(id):
    crv = _get_crv_or_404(id)
    je_entries = _build_crv_je_preview(crv)
    cr_print_access = AppSettings.get_setting('cr_print_access', 'posted_only')
    cr_print_form = AppSettings.get_setting('cr_print_form', 'current')
    return render_template('cash_receipts/detail.html',
                           crv=crv, je_entries=je_entries, now=ph_now(),
                           cr_print_access=cr_print_access, cr_print_form=cr_print_form,
                           deposit_slip_printable=_deposit_slip_refusal(crv) is None,
                           admin_override=is_override_user(current_user),
                           admin_deletable=crv.status in ADMIN_DELETABLE_STATUSES)


def _deposit_slip_refusal(crv):
    """Why this CRV cannot print a deposit slip, or None. The CRV print's status rule;
    a cheque with a number and an amount (one slip per cheque)."""
    if crv.payment_method != 'check':
        return 'This receipt is not a cheque.'
    access = AppSettings.get_setting('cr_print_access', 'posted_only')
    if not ((crv.status == 'posted') if access != 'draft_and_posted'
            else (crv.status not in ('voided', 'cancelled'))):
        return 'This receipt is not eligible for a deposit slip.'
    if not (crv.check_number or '').strip():
        return 'A check number is required to print a deposit slip.'
    if (crv.total_amount or 0) <= 0:
        return 'Cannot print a deposit slip for a zero amount.'
    return None


@cash_receipts_bp.route('/cash-receipts/<int:id>/deposit-slip')
@login_required
def print_deposit_slip(id):
    """A deposit slip for this CRV's cheque, printed over the bank's slip: a customer's
    cheque into the company's account (owner, 10 Nov 2026; design
    app-docs/superpowers/specs/2026-11-10-deposit-slip-print-design.md). `?form=` picks
    the bank form; the layouts are shared with the CDV slips."""
    from app.audit.utils import log_audit
    from app.common import deposit_slip as ds

    crv = _get_crv_or_404(id)
    form_key = request.args.get('form')
    if form_key is not None and not getattr(ds.get_form(form_key), 'is_active', False):
        abort(404)
    refusal = _deposit_slip_refusal(crv)
    if refusal:
        flash(refusal, 'error')
        return redirect(url_for('cash_receipts.view', id=id))

    values, deposit_bank = ds.crv_values(crv)
    form_key = form_key or ds.default_form_for(deposit_bank)
    if not form_key:
        flash('No deposit slip form is active. A full-access user can add one under Deposit Slip Forms.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    log_audit(module='cash_receipts', action='print_deposit_slip', record_id=crv.id,
              record_identifier=crv.crv_number, notes=f'check {crv.check_number} / {form_key}')
    return ds.render_slip(
        title=f'Deposit slip — CRV {crv.crv_number}', form_key=form_key, values=values,
        form_url=url_for('cash_receipts.print_deposit_slip', id=crv.id),
        save_url=url_for('cash_disbursements.save_deposit_slip_layout', form_key=form_key))


# ---------------------------------------------------------------------------
# Post
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>/post', methods=['POST'])
@login_required
@accountant_or_admin_required
def post(id):
    crv = _get_crv_or_404(id)
    if crv.status != 'draft':
        flash('Only draft CRVs can be posted.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    if not validate_transaction_date_with_flash(crv.crv_date, 'Cash Receipt'):
        return redirect(url_for('cash_receipts.view', id=id))
    try:
        crv.status = 'posted'
        crv.posted_by_id = current_user.id
        crv.posted_at = ph_now()
        if crv.journal_entry:
            crv.journal_entry.status = 'posted'
            crv.journal_entry.posted_by_id = current_user.id
            crv.journal_entry.posted_at = ph_now()
        _apply_ar_collections(crv)
        db.session.commit()
        log_audit(
            module='cash_receipt', action='post',
            record_id=crv.id,
            record_identifier=f'{crv.crv_number} - {crv.customer_name}',
            notes=f'Posted by {current_user.username}'
        )
        flash(f'CRV "{crv.crv_number}" posted successfully!', 'success')
    except ValueError as e:
        db.session.rollback()
        flash(str(e), 'error')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error('Error posting CRV', exc_info=True)
        log_exception(e, severity='ERROR', module='cash_receipts.post')
        flash('An unexpected error occurred while posting the CRV. Please try '
              'again; if it persists, contact your administrator.', 'error')
    return redirect(url_for('cash_receipts.view', id=id))


# ---------------------------------------------------------------------------
# Void
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>/void', methods=['POST'])
@login_required
@staff_or_above_required
def void(id):
    crv = _get_crv_or_404(id)
    if crv.status != 'draft':
        flash('Only draft CRVs can be voided.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    void_reason = request.form.get('void_reason', '').strip()
    if len(void_reason) < 10:
        flash('Void reason must be at least 10 characters.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    try:
        if crv.journal_entry_id:
            from app.journal_entries.models import JournalEntry as _JE
            je_to_delete = db.session.get(_JE, crv.journal_entry_id)
            if je_to_delete:
                db.session.delete(je_to_delete)
            crv.journal_entry_id = None
            crv.journal_entry = None
        crv.status = 'voided'
        crv.voided_at = ph_now()
        crv.voided_by_id = current_user.id
        crv.void_reason = void_reason
        db.session.commit()
        log_audit(
            module='cash_receipt', action='void',
            record_id=crv.id,
            record_identifier=f'{crv.crv_number} - {crv.customer_name}',
            notes=f'Voided by {current_user.username}. Reason: {void_reason}'
        )
        flash(f'CRV "{crv.crv_number}" voided.', 'warning')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error('Error voiding CRV', exc_info=True)
        log_exception(e, severity='ERROR', module='cash_receipts.void')
        flash('An unexpected error occurred while voiding the CRV. Please try '
              'again; if it persists, contact your administrator.', 'error')
    return redirect(url_for('cash_receipts.view', id=id))


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>/cancel', methods=['POST'])
@login_required
@accountant_or_admin_required
def cancel(id):
    crv = _get_crv_or_404(id)
    if crv.status != 'posted':
        flash('Only posted CRVs can be cancelled.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    cancel_reason = request.form.get('cancel_reason', '').strip()
    if len(cancel_reason) < 10:
        flash('Cancellation reason must be at least 10 characters.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    reversal_date_str = request.form.get('reversal_date', '')
    try:
        reversal_date = date.fromisoformat(reversal_date_str)
    except ValueError:
        flash('Invalid reversal date.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    # The reversal JE posts on reversal_date, so that period must be open.
    if not validate_transaction_date_with_flash(reversal_date, 'Reversal'):
        return redirect(url_for('cash_receipts.view', id=id))
    try:
        _reverse_ar_collections(crv)
        _create_crv_reversal_je(crv, reversal_date, current_user.id)
        crv.status = 'cancelled'
        crv.cancelled_at = ph_now()
        crv.cancel_reason = cancel_reason
        db.session.commit()
        log_audit(
            module='cash_receipt', action='cancel',
            record_id=crv.id,
            record_identifier=f'{crv.crv_number} - {crv.customer_name}',
            notes=f'Cancelled by {current_user.username}. Reason: {cancel_reason}'
        )
        flash(f'CRV "{crv.crv_number}" cancelled. Reversal JE created.', 'success')
    except ValueError as e:
        db.session.rollback()
        flash(str(e), 'error')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error('Error cancelling CRV', exc_info=True)
        log_exception(e, severity='ERROR', module='cash_receipts.cancel')
        flash('An unexpected error occurred while cancelling the CRV. Please try '
              'again; if it persists, contact your administrator.', 'error')
    return redirect(url_for('cash_receipts.view', id=id))


@cash_receipts_bp.route('/cash-receipts/<int:id>/delete', methods=['POST'])
@login_required
def delete(id):
    """Hard-delete a receipt -- administrator only (owner, 2026-10-07).

    The receipt, its lines and its JE leave the books; the invoices and debit notes it
    collected reopen; its number is free again. The audit row keeps a full snapshot of
    what was removed.
    """
    if not is_override_user(current_user):
        abort(403)
    crv = _get_crv_or_404(id)
    if crv.status not in ADMIN_DELETABLE_STATUSES:
        flash(f'A {crv.status} CRV cannot be deleted: its reversal entry is already part '
              'of the books.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    reason = clean_reason(request.form.get('delete_reason'))
    if not reason:
        flash(REASON_REQUIRED, 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    if crv.status == 'posted':
        refusal = _admin_override_refusal(crv)
        if refusal:
            flash(f'Cannot delete posted CRV {crv.crv_number}: {refusal}', 'error')
            return redirect(url_for('cash_receipts.view', id=id))

    crv_id, number, customer = crv.id, crv.crv_number, crv.customer_name
    try:
        snapshot = _crv_snapshot(crv)
        if crv.status == 'posted':
            _reverse_ar_collections(crv)
        je = crv.journal_entry
        crv.journal_entry_id = None
        crv.journal_entry = None
        db.session.flush()
        if je is not None:
            db.session.delete(je)
        db.session.delete(crv)   # AR and revenue lines go with it (cascade)
        db.session.commit()
    except ValueError as e:
        db.session.rollback()
        flash(str(e), 'error')
        return redirect(url_for('cash_receipts.view', id=id))
    except Exception as e:
        db.session.rollback()
        current_app.logger.error('Error deleting CRV', exc_info=True)
        log_exception(e, severity='ERROR', module='cash_receipts.delete')
        flash('An unexpected error occurred while deleting the CRV. Nothing was changed.',
              'error')
        return redirect(url_for('cash_receipts.view', id=id))

    log_override('cash_receipt', 'admin_delete', crv_id, f'{number} - {customer}', reason,
                 old_values=snapshot)
    flash(f'CRV "{number}" deleted. Its number is free again.', 'warning')
    return redirect(url_for('cash_receipts.list_crvs'))


# ---------------------------------------------------------------------------
# Print
# ---------------------------------------------------------------------------

@cash_receipts_bp.route('/cash-receipts/<int:id>/print')
@login_required
def print_crv(id):
    crv = _get_crv_or_404(id)

    cr_print_form = AppSettings.get_setting('cr_print_form', 'current')
    # 'hidden' turns CRV printing off entirely: refuse the route, not just the button.
    if cr_print_form == 'hidden':
        flash('Cash Receipt printing is not enabled.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))

    # BUG-DOCPRINT-ACCESS-GATE-ROUTE-BYPASS: the detail-page button already gates on
    # cr_print_access (posted_only/draft_and_posted) -- the route must refuse the
    # same way, or a direct GET bypasses a hidden button entirely.
    cr_print_access = AppSettings.get_setting('cr_print_access', 'posted_only')
    status_ok = (crv.status == 'posted') if cr_print_access != 'draft_and_posted' \
        else (crv.status not in ('voided', 'cancelled'))
    if not status_ok:
        flash('This receipt is not eligible for printing yet.', 'error')
        return redirect(url_for('cash_receipts.view', id=id))

    je_entries = _build_crv_je_preview(crv)
    company = {
        'name': AppSettings.get_setting('company_name', ''),
        'address': AppSettings.get_setting('company_address', ''),
        'tin': AppSettings.get_setting('company_tin', ''),
    }
    # 'preprinted' -> drag-positioned data-only layout for physical pre-printed
    # stock; else the standard self-contained printable form.
    if cr_print_form == 'preprinted':
        from app.cash_receipts.preprinted_layout import (
            get_layout, COLUMN_LABELS, FIELD_LABELS, FONT_GROUPS, PAPER_SIZES,
            PAPER_LABELS, DATE_FORMATS, TEXT_KEYS)
        return render_template(
            'cash_receipts/print_preprinted.html', crv=crv,
            je_entries=je_entries, company=company, printed_at=ph_now(),
            layout=get_layout(crv.branch_id), can_edit_layout=current_user.can_edit_print_layout,
            col_labels=COLUMN_LABELS, font_groups=FONT_GROUPS,
            paper_sizes=PAPER_SIZES, paper_labels=PAPER_LABELS,
            date_formats=DATE_FORMATS, field_labels=FIELD_LABELS,
            signatory_ids=TEXT_KEYS,
            date_labels={k: date(2026, 6, 17).strftime(v) for k, v in DATE_FORMATS.items()})
    return render_template('cash_receipts/print.html',
                           crv=crv, je_entries=je_entries,
                           company=company, printed_at=ph_now())


@cash_receipts_bp.route('/cash-receipts/print-layout', methods=['POST'])
@login_required
def save_crv_print_layout():
    """Persist the CRV pre-printed layout JSON (full-access: admin or Chief Accountant)."""
    if not current_user.can_edit_print_layout:
        abort(403)
    from app.cash_receipts.preprinted_layout import save_layout
    data = request.get_json(silent=True) or {}
    # Per-branch layout; the session branch equals the document's branch (see
    # _get_crv_or_404 / print page gating).
    clean = save_layout(data, current_user.username, session.get('selected_branch_id'))
    return jsonify(ok=True, layout=clean)


# ---------------------------------------------------------------------------
# Export helpers
# ---------------------------------------------------------------------------

def _crv_export_data(branch_id):
    q = CashReceiptVoucher.query.filter_by(branch_id=branch_id)

    status = request.args.get('status', '')
    customer_id = request.args.get('customer', '')
    payment_method = request.args.get('payment_method', '')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')

    if status and status != 'all':
        q = q.filter(CashReceiptVoucher.status == status)
    if customer_id and customer_id != 'all':
        try:
            q = q.filter(CashReceiptVoucher.customer_id == int(customer_id))
        except ValueError:
            pass
    if payment_method and payment_method != 'all':
        q = q.filter(CashReceiptVoucher.payment_method == payment_method)
    if date_from:
        try:
            q = q.filter(CashReceiptVoucher.crv_date >= date.fromisoformat(date_from))
        except ValueError:
            pass
    if date_to:
        try:
            q = q.filter(CashReceiptVoucher.crv_date <= date.fromisoformat(date_to))
        except ValueError:
            pass

    crvs = q.order_by(CashReceiptVoucher.crv_date.desc(),
                      CashReceiptVoucher.crv_number.desc()).all()

    columns = [
        'CRV Number', 'Date', 'Customer', 'Payment Method',
        'Check #', 'Check Date', 'Cash/Bank Account',
        'AR Applied', 'Direct Revenue', 'Output VAT', 'WHT',
        'Net Received', 'Status',
    ]
    data = []
    for crv in crvs:
        data.append({
            'CRV Number': crv.crv_number,
            'Date': crv.crv_date.strftime('%Y-%m-%d') if crv.crv_date else '',
            'Customer': crv.customer_name,
            'Payment Method': (crv.payment_method.replace('_', ' ').title()
                               if crv.payment_method else ''),
            'Check #': crv.check_number or '',
            'Check Date': crv.check_date.strftime('%Y-%m-%d') if crv.check_date else '',
            'Cash/Bank Account': (
                f'{crv.cash_account.code} — {crv.cash_account.name}'
                if crv.cash_account else ''
            ),
            'AR Applied': float(crv.total_ar_applied or 0),
            'Direct Revenue': float(crv.total_revenue or 0),
            'Output VAT': float(crv.total_vat or 0),
            'WHT': float(crv.total_wt or 0),
            'Net Received': float(crv.total_amount or 0),
            'Status': crv.status.title() if crv.status else '',
        })
    return data, columns, columns


@cash_receipts_bp.route('/cash-receipts/export/excel')
@login_required
def export_excel():
    branch_id = session.get('selected_branch_id')
    data, columns, headers = _crv_export_data(branch_id)
    return export_to_excel(
        data=data,
        columns=columns,
        headers=headers,
        filename=f'cash_receipts_{ph_now().strftime("%Y%m%d")}.xlsx',
        title='Cash Receipts',
    )


@cash_receipts_bp.route('/cash-receipts/export/csv')
@login_required
def export_csv():
    branch_id = session.get('selected_branch_id')
    data, columns, headers = _crv_export_data(branch_id)
    return export_to_csv(
        data=data,
        columns=columns,
        headers=headers,
        filename=f'cash_receipts_{ph_now().strftime("%Y%m%d")}.csv',
    )
