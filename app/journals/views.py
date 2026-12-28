"""Journals — filtered list views over JournalEntry for each journal type."""
from flask import Blueprint, render_template, redirect, url_for, request, session, flash
from flask_login import login_required
from sqlalchemy.orm import joinedload
from app import db
from app.journal_entries.models import JournalEntry
from app.utils import ph_now, this_month_iso
from app.journals.ap_journal_data import resolve_period, build_columnar, build_ap_journal_xlsx
from app.journals.cd_journal_data import build_columnar_cd
from app.journals.cr_journal_data import build_columnar_cr, build_cr_journal_xlsx
from app.journals.si_journal_data import build_columnar_si, build_si_journal_xlsx
from datetime import datetime

journals_bp = Blueprint('journals', __name__, template_folder='templates')

VOUCHER_TYPES = ('reversal', 'adjustment', 'closing', 'closing_reversal', 'opening', 'opening_balance', 'reclassification', 'transfer', 'petty_cash_replenishment', 'stock_adjustment', 'receiving_report', 'delivery_receipt', 'manufacturing_consumption', 'manufacturing_production',
                       'manufacturing_conversion', 'manufacturing_abnormal_loss')


def _branch_id():
    return session.get('selected_branch_id')


def _date_defaults():
    """From / To open on the current month, first day to last (owner, 22 Oct 2026). On the JV
    list a search spans all dates (owner, 12 Nov 2026: S8-ALL "A"), so it comes back blank then."""
    from app.utils_helpers import list_date_range
    date_from, date_to, _ = list_date_range(request.args, request.args.get('q', ''))
    return date_from, date_to


def _cash_bank_account_ids():
    """The Cash & Bank leaf accounts -- CAS's counterpart of the legacy journals'
    "Cash and Cash Equivalents" type, whose columns the downloads put first."""
    from app.bank_accounts.service import cash_bank_leaf_account_choices
    return {aid for aid, _ in cash_bank_leaf_account_choices()}


def _revenue_account_ids():
    """Sales accounts (Revenue and Contra-Revenue), the legacy SJ/CRJ's last columns."""
    from app.accounts.models import Account
    return {a.id for a in Account.query.filter(Account.account_type.in_(('Revenue', 'Contra-Revenue')))}


def _branch_name_for_download(branch_id):
    """The branch name for A2 when the company has more than one branch, else None."""
    from app.branches.models import Branch
    branch = db.session.get(Branch, branch_id)
    return branch.name if (branch and Branch.query.count() > 1) else None


def _apply_date_filter(query, date_from, date_to):
    if date_from:
        try:
            query = query.filter(JournalEntry.entry_date >= datetime.strptime(date_from, '%Y-%m-%d').date())
        except ValueError:
            pass
    if date_to:
        try:
            query = query.filter(JournalEntry.entry_date <= datetime.strptime(date_to, '%Y-%m-%d').date())
        except ValueError:
            pass
    return query


def _voucher_query(branch_id, status_filter, date_from, date_to, q=''):
    """Shared filtered + eager-loaded query for the voucher list/print/export.

    Eager-loads posted_by/created_by so the per-row username lookups don't N+1.
    Callers add their own order_by (list = desc, print/export = asc).
    """
    query = JournalEntry.query.options(
        joinedload(JournalEntry.posted_by),
        joinedload(JournalEntry.created_by),
    ).filter(
        JournalEntry.entry_type.in_(VOUCHER_TYPES),
        JournalEntry.branch_id == branch_id,
    )
    if status_filter != 'all':
        query = query.filter(JournalEntry.status == status_filter)
    q = (q or '').strip()
    if q:      # JV number, reference or description (owner, 12 Nov 2026: S8-ALL "A")
        like = f'%{q}%'
        query = query.filter(db.or_(JournalEntry.entry_number.ilike(like),
                                    JournalEntry.reference.ilike(like),
                                    JournalEntry.description.ilike(like)))
    return _apply_date_filter(query, date_from, date_to)


def _gl_account_ids():
    """Return (ap_id, wt_id, input_vat_ids) for column grouping."""
    from app.vat_categories.models import VATCategory
    from app.posting.control_accounts import get_control_account
    ap = get_control_account('ap_trade', required=False)
    wt = get_control_account('wht_payable', required=False)
    vat_ids = {c.input_vat_account.id for c in VATCategory.query.all() if c.input_vat_account}
    return (ap.id if ap else None, wt.id if wt else None, vat_ids)


def _si_gl_account_ids():
    """Return (ar_id, wht_recv_id, output_vat_ids) for SI column grouping."""
    from app.sales_vat_categories.models import SalesVATCategory
    from app.posting.control_accounts import get_control_account
    ar = get_control_account('ar_trade', required=False)
    wht_recv = get_control_account('creditable_wht', required=False)
    vat_ids = {c.output_vat_account.id for c in SalesVATCategory.query.all() if c.output_vat_account}
    return (ar.id if ar else None, wht_recv.id if wht_recv else None, vat_ids)


def _ap_journal_context(branch_id, draft_amounts=False):
    """Build the columnar AP journal data for a branch + period from request.args.

    draft_amounts=True (the .xlsx download) gives draft rows their amounts."""
    from app.accounts_payable.models import AccountsPayable
    period = resolve_period(request.args, today=ph_now().date())

    entries = JournalEntry.query.filter(
        JournalEntry.entry_type == 'purchase',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date).all()
    posted = [e for e in entries if e.status == 'posted']
    drafts = [e for e in entries if e.status == 'draft']
    cancelled = [e for e in entries if e.status == 'cancelled']   # CANC-M, out of the books

    voided_aps = AccountsPayable.query.filter(
        AccountsPayable.branch_id == branch_id,
        AccountsPayable.status == 'voided',
        AccountsPayable.ap_date >= period['date_from'],
        AccountsPayable.ap_date <= period['date_to'],
    ).order_by(AccountsPayable.ap_date, AccountsPayable.ap_number).all()

    ap_id, wt_id, vat_ids = _gl_account_ids()
    matrix = build_columnar(posted, drafts, ap_id, wt_id, vat_ids, voided_bills=voided_aps,
                            draft_amounts=draft_amounts, cancelled_entries=cancelled)

    refs = [e.reference for e in entries if e.reference]
    aps = AccountsPayable.query.filter(AccountsPayable.ap_number.in_(refs)).all() if refs else []
    ap_map = {a.ap_number: a for a in aps}
    return period, matrix, ap_map


def _entry_identity(entry, ap_map):
    """Return (no, invoice_no, vendor, particulars) for the left identifier columns."""
    ap = ap_map.get(entry.reference)
    return (
        entry.reference or '—',
        (ap.vendor_invoice_number if ap else '') or '',
        (ap.vendor_name if ap else '') or '—',
        (ap.notes if ap else '') or '',
    )


def _cd_journal_context(branch_id, draft_amounts=False):
    """Build the columnar CD journal data for a branch + period from request.args.

    draft_amounts=True (the .xlsx download) gives draft rows their amounts."""
    from app.cash_disbursements.models import CashDisbursementVoucher
    period = resolve_period(request.args, today=ph_now().date())

    entries = JournalEntry.query.filter(
        JournalEntry.entry_type == 'disbursement',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date).all()
    posted = [e for e in entries if e.status == 'posted']
    drafts = [e for e in entries if e.status == 'draft']
    cancelled = [e for e in entries if e.status == 'cancelled']   # CANC-M, out of the books

    refs = [e.reference for e in entries if e.reference]
    cdvs = CashDisbursementVoucher.query.filter(
        CashDisbursementVoucher.cdv_number.in_(refs)
    ).all() if refs else []
    cdv_map = {c.cdv_number: c for c in cdvs}
    cancelled_refs = {c.cdv_number for c in cdvs if c.status == 'cancelled'}

    # Voided CDVs have no JE (the void deletes it), so they are fetched directly.
    voided_cdvs = CashDisbursementVoucher.query.filter(
        CashDisbursementVoucher.branch_id == branch_id,
        CashDisbursementVoucher.status == 'voided',
        CashDisbursementVoucher.cdv_date >= period['date_from'],
        CashDisbursementVoucher.cdv_date <= period['date_to'],
    ).order_by(CashDisbursementVoucher.cdv_date, CashDisbursementVoucher.cdv_number).all()

    ap_id, wt_id, vat_ids = _gl_account_ids()
    matrix = build_columnar_cd(posted, drafts, ap_id, wt_id, vat_ids,
                               cancelled_refs=cancelled_refs, draft_amounts=draft_amounts,
                               voided_cdvs=voided_cdvs, cancelled_entries=cancelled)
    return period, matrix, cdv_map


def _cd_entry_identity(entry, cdv_map):
    """Return (cd_no, check_no, vendor, particulars) for the left identifier columns."""
    cdv = cdv_map.get(entry.reference)
    return (
        entry.reference or '—',
        (cdv.check_number if cdv and cdv.check_number else '') or '',
        (cdv.vendor_name if cdv else '') or '—',
        (cdv.notes if cdv else '') or '',
    )


def _cr_gl_account_ids():
    """Return (ar_id, wht_recv_id, output_vat_ids) for CR column grouping."""
    from app.sales_vat_categories.models import SalesVATCategory
    from app.posting.control_accounts import get_control_account
    ar = get_control_account('ar_trade', required=False)
    wht_recv = get_control_account('creditable_wht', required=False)
    vat_ids = {c.output_vat_account.id for c in SalesVATCategory.query.all() if c.output_vat_account}
    return (ar.id if ar else None, wht_recv.id if wht_recv else None, vat_ids)


def _cr_journal_context(branch_id, draft_amounts=False):
    """Build the columnar CR journal data for a branch + period from request.args.

    draft_amounts=True (the .xlsx download) gives draft rows their amounts."""
    from app.cash_receipts.models import CashReceiptVoucher
    from app.journals.ap_journal_data import resolve_period
    period = resolve_period(request.args, today=ph_now().date())

    entries = JournalEntry.query.filter(
        JournalEntry.entry_type == 'receipt',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date).all()
    posted = [e for e in entries if e.status == 'posted']
    drafts = [e for e in entries if e.status == 'draft']
    cancelled = [e for e in entries if e.status == 'cancelled']   # CANC-M, out of the books

    refs = [e.reference for e in entries if e.reference]
    crvs = CashReceiptVoucher.query.filter(
        CashReceiptVoucher.crv_number.in_(refs)
    ).all() if refs else []
    crv_map = {c.crv_number: c for c in crvs}
    cancelled_refs = {c.crv_number for c in crvs if c.status == 'cancelled'}

    # Voided CRVs have no JE (the void deletes it), so they are fetched directly.
    voided_crvs = CashReceiptVoucher.query.filter(
        CashReceiptVoucher.branch_id == branch_id,
        CashReceiptVoucher.status == 'voided',
        CashReceiptVoucher.crv_date >= period['date_from'],
        CashReceiptVoucher.crv_date <= period['date_to'],
    ).order_by(CashReceiptVoucher.crv_date, CashReceiptVoucher.crv_number).all()

    ar_id, wht_recv_id, vat_ids = _cr_gl_account_ids()
    matrix = build_columnar_cr(posted, drafts, ar_id, wht_recv_id, vat_ids,
                               cancelled_refs=cancelled_refs, draft_amounts=draft_amounts,
                               voided_crvs=voided_crvs, cancelled_entries=cancelled)
    return period, matrix, crv_map


def _cr_entry_identity(entry, crv_map):
    """Return (cr_no, invoice_numbers, customer, particulars) for the download.

    Invoice Number is the invoices and debit notes the receipt settles, joined with "/"
    as RIC writes several numbers in one field."""
    crv = crv_map.get(entry.reference)
    lines = sorted(crv.ar_lines, key=lambda line: line.line_number) if crv else []
    return (
        entry.reference or '—',
        '/'.join(line.invoice_number for line in lines if line.invoice_number),
        (crv.customer_name if crv else '') or '—',
        (crv.notes if crv else '') or '',
    )


def _si_journal_context(branch_id, draft_amounts=False):
    """draft_amounts=True (the .xlsx download) gives draft rows their amounts."""
    from app.sales_invoices.models import SalesInvoice
    period = resolve_period(request.args, today=ph_now().date())

    entries = JournalEntry.query.filter(
        JournalEntry.entry_type == 'sale',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date).all()
    posted = [e for e in entries if e.status == 'posted']
    drafts = [e for e in entries if e.status == 'draft']
    cancelled = [e for e in entries if e.status == 'cancelled']   # CANC-M, out of the books

    voided_invoices = SalesInvoice.query.filter(
        SalesInvoice.branch_id == branch_id,
        SalesInvoice.status == 'voided',
        SalesInvoice.invoice_date >= period['date_from'],
        SalesInvoice.invoice_date <= period['date_to'],
    ).order_by(SalesInvoice.invoice_date, SalesInvoice.invoice_number).all()

    ar_id, wht_recv_id, vat_ids = _si_gl_account_ids()
    matrix = build_columnar_si(posted, drafts, ar_id, wht_recv_id, vat_ids,
                               voided_invoices=voided_invoices, draft_amounts=draft_amounts,
                               cancelled_entries=cancelled)

    refs = [e.reference for e in entries if e.reference]
    # No branch filter: invoice_number is UNIQUE and refs come from branch-filtered entries.
    invoices = SalesInvoice.query.filter(
        SalesInvoice.invoice_number.in_(refs)).all() if refs else []
    invoice_map = {inv.invoice_number: inv for inv in invoices}
    return period, matrix, invoice_map


def _si_dr_numbers(invoices):
    """{invoice_number: the Delivery Receipts it bills, joined with "/"}."""
    from app.delivery_receipts.models import DeliveryReceipt
    by_id = {inv.id: inv.invoice_number for inv in invoices}
    drs = DeliveryReceipt.query.filter(DeliveryReceipt.sales_invoice_id.in_(by_id)).order_by(
        DeliveryReceipt.id).all() if by_id else []
    out = {}
    for dr in drs:
        out.setdefault(by_id[dr.sales_invoice_id], []).append(dr.dr_number)
    return {number: '/'.join(numbers) for number, numbers in out.items()}


def _si_entry_identity(entry, invoice_map, dr_numbers):
    """Return (si_no, dr_numbers, customer_name, notes) for the download. Invoice Number
    is the DR the invoice bills, as the legacy Sales Journal carries it."""
    inv = invoice_map.get(entry.reference)
    return (
        entry.reference or '—',
        dr_numbers.get(entry.reference, ''),
        (inv.customer_name if inv else '') or '—',
        (inv.notes if inv else '') or '',
    )


@journals_bp.route('/journals/ap')
@login_required
def ap_journal():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to view journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    period, matrix, ap_map = _ap_journal_context(branch_id)
    return render_template('journals/ap_journal.html',
                           period=period, matrix=matrix, ap_map=ap_map)


@journals_bp.route('/journals/ap/print')
@login_required
def ap_journal_print():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.branches.models import Branch
    from app.settings import AppSettings
    period, matrix, ap_map = _ap_journal_context(branch_id)

    branch = db.session.get(Branch, branch_id)
    branch_count = Branch.query.count()
    branch_name = branch.name if (branch and branch_count > 1) else None
    company_name = AppSettings.get_setting('company_name') or ''

    return render_template('journals/ap_journal_print.html',
                           period=period, matrix=matrix, ap_map=ap_map,
                           company_name=company_name, branch_name=branch_name,
                           printed_at=ph_now())


@journals_bp.route('/journals/ap/export')
@login_required
def ap_journal_export():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to export journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.settings import AppSettings
    from app.journals.download_order import journal_rows_by_number
    period, matrix, ap_map = _ap_journal_context(branch_id, draft_amounts=True)
    matrix['rows'] = journal_rows_by_number(matrix['rows'], 'ap', 'ap_number', 'ap_date')   # CV-ORD step 2
    ap_id, _, _ = _gl_account_ids()
    branch_name = _branch_name_for_download(branch_id)
    company_name = AppSettings.get_setting('company_name') or 'Company'

    if period['mode'] == 'month':
        filename = f"AP-Journal-{period['year']}-{period['month']:02d}.xlsx"
    else:
        filename = f"AP-Journal-{period['date_from'].isoformat()}_{period['date_to'].isoformat()}.xlsx"

    return build_ap_journal_xlsx(
        columns=matrix['columns'], rows=matrix['rows'],
        date_from=period['date_from'], date_to=period['date_to'], company_name=company_name,
        branch_name=branch_name, filename=filename,
        identity=lambda e: _entry_identity(e, ap_map),
        ap_account_ids={ap_id} if ap_id else set())


@journals_bp.route('/journals/voucher')
@login_required
def voucher():
    branch_id = _branch_id()
    date_from, date_to = _date_defaults()
    status_filter = request.args.get('status', 'all')
    page = request.args.get('page', 1, type=int)

    if not branch_id:
        flash('Please select a branch to view journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    query = _voucher_query(branch_id, status_filter, date_from, date_to,
                           q=request.args.get('q', ''))
    # Same-date vouchers in the order they were entered. The list had no tiebreaker, so that order was only what
    # SQLite happened to return; BUG-9's Previous / Next buttons step through this list (app/common/record_nav.py)
    # and need it stated. Kept as the list already behaved, not changed to newest-first.
    pagination = query.order_by(JournalEntry.entry_date.desc(), JournalEntry.id.asc()).paginate(
        page=page, per_page=50, error_out=False)

    from app.utils_helpers import list_period_context
    return render_template('journals/voucher.html',
                           entries=pagination.items,
                           pagination=pagination,
                           status_filter=status_filter,
                           **list_period_context(request.args))


@journals_bp.route('/journals/voucher/print')
@login_required
def voucher_print():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.settings import AppSettings
    date_from, date_to = _date_defaults()
    status_filter = request.args.get('status', 'all')

    query = _voucher_query(branch_id, status_filter, date_from, date_to, q=request.args.get("q", ""))
    entries = query.order_by(JournalEntry.entry_date.asc()).all()

    company_name = AppSettings.get_setting('company_name') or ''
    return render_template('journals/voucher_print.html',
                           entries=entries,
                           date_from=date_from,
                           date_to=date_to,
                           status_filter=status_filter,
                           company_name=company_name,
                           printed_at=ph_now())


@journals_bp.route('/journals/voucher/export')
@login_required
def voucher_export():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from io import BytesIO
    import openpyxl
    from flask import send_file
    from app.settings import AppSettings

    date_from, date_to = _date_defaults()
    status_filter = request.args.get('status', 'all')

    query = _voucher_query(branch_id, status_filter, date_from, date_to, q=request.args.get("q", ""))
    from app.journals.download_order import by_document_number
    entries = by_document_number(query.all(), 'entry_number', 'entry_date')   # CV-ORD step 2: by JV number

    company_name = AppSettings.get_setting('company_name') or ''
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Journal Voucher'

    if company_name:
        ws.append([company_name])
    ws.append(['JOURNAL VOUCHER'])
    ws.append([f'{date_from} to {date_to}'])
    ws.append([])
    ws.append(['Date', 'JV #', 'Description', 'Amount', 'Status', 'Posted By'])

    for entry in entries:
        posted_by = (entry.posted_by.username if entry.posted_by
                     else (entry.created_by.username if entry.created_by else ''))
        ws.append([
            entry.entry_date.strftime('%Y-%m-%d'),
            entry.entry_number,
            entry.description or '',
            float(entry.total_debit),
            entry.status.title(),
            posted_by,
        ])

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    filename = f'JV-{date_from}-{date_to}.xlsx'
    return send_file(bio, as_attachment=True, download_name=filename,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@journals_bp.route('/journals/voucher/journal')
@login_required
def voucher_journal_export():
    """The General Journal download: every voucher on the JV list for the period, in the
    legacy General Journal layout, one block per month."""
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to export journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.settings import AppSettings
    from app.journals.gj_journal_data import build_columnar_gj, build_gj_journal_xlsx
    period = resolve_period(request.args, today=ph_now().date())
    entries = JournalEntry.query.filter(
        JournalEntry.entry_type.in_(VOUCHER_TYPES),
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date, JournalEntry.entry_number).all()
    matrix = build_columnar_gj(entries)

    if period['mode'] == 'month':
        filename = f"General-Journal-{period['year']}-{period['month']:02d}.xlsx"
    else:
        filename = f"General-Journal-{period['date_from'].isoformat()}_{period['date_to'].isoformat()}.xlsx"

    return build_gj_journal_xlsx(
        columns=matrix['columns'], rows=matrix['rows'],
        date_from=period['date_from'], date_to=period['date_to'],
        company_name=AppSettings.get_setting('company_name') or '',
        branch_name=_branch_name_for_download(branch_id), filename=filename)


@journals_bp.route('/journals/cr')
@login_required
def cr_journal():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to view journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    period, matrix, crv_map = _cr_journal_context(branch_id)
    return render_template('journals/cr_journal.html',
                           period=period, matrix=matrix, crv_map=crv_map)


@journals_bp.route('/journals/cr/export')
@login_required
def cr_journal_export():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to export journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.settings import AppSettings
    from app.journals.download_order import journal_rows_by_number
    period, matrix, crv_map = _cr_journal_context(branch_id, draft_amounts=True)
    matrix['rows'] = journal_rows_by_number(matrix['rows'], 'crv', 'crv_number', 'crv_date')   # CV-ORD step 2
    ar_id, _, _ = _cr_gl_account_ids()
    branch_name = _branch_name_for_download(branch_id)
    company_name = AppSettings.get_setting('company_name') or ''

    if period['mode'] == 'month':
        filename = f"CR-Journal-{period['year']}-{period['month']:02d}.xlsx"
    else:
        filename = f"CR-Journal-{period['date_from'].isoformat()}_{period['date_to'].isoformat()}.xlsx"

    return build_cr_journal_xlsx(
        columns=matrix['columns'], rows=matrix['rows'],
        date_from=period['date_from'], date_to=period['date_to'], company_name=company_name,
        branch_name=branch_name, filename=filename,
        identity=lambda e: _cr_entry_identity(e, crv_map),
        first_account_ids=_cash_bank_account_ids() | ({ar_id} if ar_id else set()),
        revenue_account_ids=_revenue_account_ids())


@journals_bp.route('/journals/cr/print')
@login_required
def cr_journal_print():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.branches.models import Branch
    from app.settings import AppSettings
    period, matrix, crv_map = _cr_journal_context(branch_id)

    branch = db.session.get(Branch, branch_id)
    branch_count = Branch.query.count()
    branch_name = branch.name if (branch and branch_count > 1) else None
    company_name = AppSettings.get_setting('company_name') or ''

    return render_template('journals/cr_journal_print.html',
                           period=period, matrix=matrix, crv_map=crv_map,
                           company_name=company_name, branch_name=branch_name,
                           printed_at=ph_now())


@journals_bp.route('/journals/cd')
@login_required
def cd_journal():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to view journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    period, matrix, cdv_map = _cd_journal_context(branch_id)
    return render_template('journals/cd_journal.html',
                           period=period, matrix=matrix, cdv_map=cdv_map)


@journals_bp.route('/journals/cd/export')
@login_required
def cd_journal_export():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to export journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.settings import AppSettings
    from app.journals.cd_journal_data import build_cd_journal_xlsx
    period, matrix, cdv_map = _cd_journal_context(branch_id, draft_amounts=True)
    branch_name = _branch_name_for_download(branch_id)
    company_name = AppSettings.get_setting('company_name') or ''

    if period['mode'] == 'month':
        filename = f"CD-Journal-{period['year']}-{period['month']:02d}.xlsx"
    else:
        filename = f"CD-Journal-{period['date_from'].isoformat()}_{period['date_to'].isoformat()}.xlsx"

    return build_cd_journal_xlsx(
        columns=matrix['columns'], rows=matrix['rows'],
        date_from=period['date_from'], date_to=period['date_to'], company_name=company_name,
        branch_name=branch_name, filename=filename,
        identity=lambda e: _cd_entry_identity(e, cdv_map),
        cash_account_ids=_cash_bank_account_ids())


@journals_bp.route('/journals/cd/print')
@login_required
def cd_journal_print():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    from app.branches.models import Branch
    from app.settings import AppSettings
    period, matrix, cdv_map = _cd_journal_context(branch_id)

    branch = db.session.get(Branch, branch_id)
    branch_count = Branch.query.count()
    branch_name = branch.name if (branch and branch_count > 1) else None
    company_name = AppSettings.get_setting('company_name') or ''

    return render_template('journals/cd_journal_print.html',
                           period=period, matrix=matrix, cdv_map=cdv_map,
                           company_name=company_name, branch_name=branch_name,
                           printed_at=ph_now())


@journals_bp.route('/journals/si')
@login_required
def si_journal():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to view journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    period, matrix, invoice_map = _si_journal_context(branch_id)
    return render_template('journals/si_journal.html',
                           period=period, matrix=matrix, invoice_map=invoice_map)


@journals_bp.route('/journals/si/print')
@login_required
def si_journal_print():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    from app.branches.models import Branch
    from app.settings import AppSettings
    period, matrix, invoice_map = _si_journal_context(branch_id)
    branch = db.session.get(Branch, branch_id)
    branch_count = Branch.query.count()
    branch_name = branch.name if (branch and branch_count > 1) else None
    company_name = AppSettings.get_setting('company_name') or ''
    return render_template('journals/si_journal_print.html',
                           period=period, matrix=matrix, invoice_map=invoice_map,
                           company_name=company_name, branch_name=branch_name,
                           printed_at=ph_now())


@journals_bp.route('/journals/si/export')
@login_required
def si_journal_export():
    branch_id = _branch_id()
    if not branch_id:
        flash('Please select a branch to export journal entries.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    from app.settings import AppSettings
    from app.journals.download_order import journal_rows_by_number
    period, matrix, invoice_map = _si_journal_context(branch_id, draft_amounts=True)
    matrix['rows'] = journal_rows_by_number(matrix['rows'], 'invoice', 'invoice_number',   # CV-ORD step 2
                                            'invoice_date')
    dr_numbers = _si_dr_numbers(invoice_map.values())
    ar_id, _, _ = _si_gl_account_ids()
    branch_name = _branch_name_for_download(branch_id)
    company_name = AppSettings.get_setting('company_name') or 'Company'
    if period['mode'] == 'month':
        filename = f"SI-Journal-{period['year']}-{period['month']:02d}.xlsx"
    else:
        filename = f"SI-Journal-{period['date_from'].isoformat()}_{period['date_to'].isoformat()}.xlsx"
    return build_si_journal_xlsx(
        columns=matrix['columns'], rows=matrix['rows'],
        date_from=period['date_from'], date_to=period['date_to'], company_name=company_name,
        branch_name=branch_name, filename=filename,
        identity=lambda e: _si_entry_identity(e, invoice_map, dr_numbers),
        first_account_ids=_cash_bank_account_ids() | ({ar_id} if ar_id else set()),
        revenue_account_ids=_revenue_account_ids())
