"""
Reports views for financial reporting.
Includes AR Aging, AP Aging, BIR compliance reports, and financial statements.
"""
from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash, session, abort
from flask_login import login_required, current_user
from functools import wraps
from app import db
from app.utils.authz import full_access_required
from app.sales_invoices.models import SalesInvoice
from app.customers.models import Customer
from app.reports.statement_data import build_statement_of_account
from app.accounts.models import Account
from app.posting.control_accounts import get_postable_accounts
from app.accounts_payable.models import AccountsPayable
from app.cash_receipts.models import CashReceiptVoucher
from app.cash_disbursements.models import CashDisbursementVoucher
from app.reports.bir import (
    get_summary_list_of_sales,
    get_summary_list_of_purchases,
    get_alphalist_of_payees,
    count_excluded_final_tax,
    get_2307_certificates,
    get_month_name,
    get_quarter_name,
    get_quarter_months,
    get_vat_return_summary
)
from app.reports.payroll_remittances import (
    get_sss_remittance, get_philhealth_remittance, get_pagibig_remittance, get_bir_1601c,
)
from app.reports.financial import (
    generate_trial_balance,
    generate_income_statement,
    generate_balance_sheet,
    generate_general_ledger,
    generate_cash_flow,
)
from app.utils.export import export_to_excel, export_to_csv
from app.utils.bir_books import get_company_identity
from app.work_orders.views import accountant_or_above_required
from app.journal_entries.models import JournalEntry
from app.reports.general_journal_data import (build_general_journal,
    build_general_journal_xlsx, _write_gj_rows, VOUCHER_ENTRY_TYPES)
from app.reports.books_data import BOOKS
from app.reports.two_column import merge_is_two_column, merge_cf_two_column
from app.journals.ap_journal_data import resolve_period   # pure fn, not modified
from app.reports.basis import resolve_basis, can_switch_basis, OWNERS, OWNERS_NOTE, NOT_BOOK_OF_RECORD
from app.utils import ph_now, end_of_month
from datetime import date, timedelta, datetime
from decimal import Decimal
from sqlalchemy import func
import re


def _file_part(text):
    """A product name as a file-name part (CODE-2: names, not the retired codes)."""
    return re.sub(r'[^A-Za-z0-9]+', '_', text or '').strip('_') or 'product'

reports_bp = Blueprint('reports', __name__, template_folder='templates')


@reports_bp.before_request
def _reset_ledger_cache():
    """app/reports/ledger.py memoises the owners' remap on g for the life of ONE request."""
    from flask import g
    g._ledger_cache = {}


def _basis():
    """Effective reporting basis for this request: GAAP unless the Owners' View is enabled,
    the user has full access, and ?basis=owners."""
    return resolve_basis(current_user, request.args)


@reports_bp.context_processor
def _inject_basis():
    return {'reporting_basis': _basis(), 'can_switch_basis': can_switch_basis(current_user),
            'OWNERS_NOTE': OWNERS_NOTE, 'NOT_BOOK_OF_RECORD': NOT_BOOK_OF_RECORD}


def _export_note(reporting_basis):
    return OWNERS_NOTE if reporting_basis == OWNERS else None


def _owners_summary(reporting_basis, start, end, branch_id, exclude_closing=False):
    """RemapSummary.as_dict() for the scope a page already reads, or None under GAAP.

    The per-request cache in app/reports/ledger.py makes this free whenever the page's own
    generators already remapped the same (start, end, branch, exclude_closing) scope."""
    if reporting_basis != OWNERS:
        return None
    from app.reports.ledger import owners_summary
    return owners_summary(start, end, branch_id, exclude_closing=exclude_closing).as_dict()


def _gaap_net_income(reporting_basis, mtd_start, ytd_start, as_of, branch_id):
    """{'mtd': n, 'ytd': n} of REAL GAAP net income, or None under GAAP.

    The reconciliation box must reconcile two independently computed figures. Deriving the
    GAAP line as owners' NI minus the basis effect would make the box an identity that can
    never disagree, and so could never catch a bug in the lens."""
    if reporting_basis != OWNERS:
        return None
    return {'mtd': generate_income_statement(mtd_start, as_of, branch_id=branch_id)['net_income'],
            'ytd': generate_income_statement(ytd_start, as_of, branch_id=branch_id)['net_income']}


# entry_type -> (Model, number column, view endpoint, short label prefix)
_SOURCE_MAP = {
    'sale':         (SalesInvoice,            'invoice_number', 'sales_invoices.view',    'SI'),
    'purchase':     (AccountsPayable,         'ap_number',      'accounts_payable.view',  'AP'),
    'receipt':      (CashReceiptVoucher,      'crv_number',     'cash_receipts.view',     'CR'),
    'disbursement': (CashDisbursementVoucher, 'cdv_number',     'cash_disbursements.view', 'CD'),
}


def _strip_redundant_doc_number(description, ref):
    """Remove a document number already shown in the Source column from a
    Particulars string (e.g. 'AR: SI-2026-01-0003 -- Test Customer Inc' ->
    'AR: Test Customer Inc'), so the two GL columns don't repeat the same token."""
    if not description or not ref or ref not in description:
        return description
    text = description.replace(ref, '')
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r':\s*[-—]', ':', text)         # "AR: --" -> "AR:"
    text = re.sub(r'^\s*[:\-—]+\s*', '', text)    # leading stray punctuation
    text = re.sub(r'\s*[:\-—]+\s*$', '', text)    # trailing stray punctuation
    text = text.strip()
    return text or description


def _attach_source_links(ledger, branch_id):
    """Mutate each line, adding line['source'] = {'url', 'label'}, and strip any
    document number the Particulars text repeats from the Source column.

    Resolves the four auto-posted transaction types to their source document by
    number (one IN-query per type); everything else links to the Journal Entry view.
    """
    # Gather the distinct references actually present, grouped by entry_type.
    refs_by_type = {}
    for account in ledger['accounts']:
        for line in account['lines']:
            et = line.get('entry_type')
            if et in _SOURCE_MAP and line.get('reference'):
                refs_by_type.setdefault(et, set()).add(line['reference'])

    # Build {number: id} maps with one query per source type.
    id_maps = {}
    for et, refs in refs_by_type.items():
        model, numcol, _endpoint, _prefix = _SOURCE_MAP[et]
        col = getattr(model, numcol)
        rows = model.query.filter(model.branch_id == branch_id, col.in_(refs)).all()
        id_maps[et] = {getattr(r, numcol): r.id for r in rows}

    for account in ledger['accounts']:
        for line in account['lines']:
            et = line.get('entry_type')
            ref = line.get('reference')
            mapped = _SOURCE_MAP.get(et)
            doc_id = id_maps.get(et, {}).get(ref) if mapped else None
            if mapped and doc_id is not None:
                _model, _numcol, endpoint, prefix = mapped
                line['source'] = {'url': url_for(endpoint, id=doc_id),
                                  'label': f'{prefix} {ref}'}
                doc_number = ref
            else:
                doc_number = line.get('display_number') or line['entry_number']
                line['source'] = {'url': url_for('journal_entries.view', id=line['entry_id']),
                                  'label': doc_number}
            line['description'] = _strip_redundant_doc_number(line.get('description'), doc_number)


def accountant_or_admin_required(f):
    """Decorator to require accountant or admin role."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('users.login'))
        if not (current_user.role == 'accountant' or current_user.has_full_access):
            flash('Only Accountants and Administrators can access reports.', 'error')
            return redirect(url_for('dashboard.index'))
        return f(*args, **kwargs)
    return decorated_function


def calculate_age_bucket(due_date, as_of_date):
    """
    Calculate which age bucket a date falls into.
    Returns: 'current', '1-30', '31-60', '61-90', '90+'
    """
    if not due_date:
        return 'current'

    days_overdue = (as_of_date - due_date).days

    if days_overdue <= 0:
        return 'current'
    elif days_overdue <= 30:
        return '1-30'
    elif days_overdue <= 60:
        return '31-60'
    elif days_overdue <= 90:
        return '61-90'
    else:
        return '90+'


# Statuses whose documents represent a real, booked receivable/payable. 'paid'
# MUST be included: a document settled AFTER as_of_date was still outstanding
# ON as_of_date, and excluding it would silently drop it from a past-dated
# report. Draft/cancelled/voided documents never represent a booked balance.
_SETTLEABLE_STATUSES = ('posted', 'partially_paid', 'paid')


def _ar_settled_as_of(invoice_ids, as_of_date):
    """{invoice_id: amount collected as of as_of_date} from posted CRVs.

    A cancelled voucher never settles anything, and a voucher dated after
    as_of_date had not happened yet — both are excluded, which is what makes
    the aging reports true point-in-time reports rather than a snapshot of
    today's live balances.
    """
    from app.cash_receipts.models import CashReceiptVoucher, CRVArLine
    if not invoice_ids:
        return {}
    rows = (
        db.session.query(CRVArLine.invoice_id,
                         db.func.sum(CRVArLine.amount_applied))
        .join(CashReceiptVoucher, CRVArLine.crv_id == CashReceiptVoucher.id)
        .filter(CRVArLine.invoice_id.in_(invoice_ids),
                CashReceiptVoucher.status == 'posted',
                CashReceiptVoucher.crv_date <= as_of_date)
        .group_by(CRVArLine.invoice_id)
        .all()
    )
    return {inv_id: Decimal(str(total or 0)) for inv_id, total in rows}


def _memo_settled_as_of(memo_ids, as_of_date):
    """{memo_id: amount collected as of as_of_date} from posted CRVs.

    Mirrors `_ar_settled_as_of` exactly (same posted-status filter, same
    `<= as_of_date` rule, same empty-input short-circuit, same Decimal
    conversion) but keyed on `CRVArLine.sales_memo_id` instead of
    `CRVArLine.invoice_id`. A memo-settling CRV line sets `sales_memo_id`
    and leaves `invoice_id` NULL (exactly one of the two is set,
    parser-enforced), so `_ar_settled_as_of`'s invoice_id filter cannot
    reach these rows -- this is a parallel function, not a wider filter.
    """
    from app.cash_receipts.models import CashReceiptVoucher, CRVArLine
    if not memo_ids:
        return {}
    rows = (
        db.session.query(CRVArLine.sales_memo_id,
                         db.func.sum(CRVArLine.amount_applied))
        .join(CashReceiptVoucher, CRVArLine.crv_id == CashReceiptVoucher.id)
        .filter(CRVArLine.sales_memo_id.in_(memo_ids),
                CashReceiptVoucher.status == 'posted',
                CashReceiptVoucher.crv_date <= as_of_date)
        .group_by(CRVArLine.sales_memo_id)
        .all()
    )
    return {memo_id: Decimal(str(total or 0)) for memo_id, total in rows}


def _memo_derived_due_date(memo_date, invoice_date, invoice_due_date):
    """The date a debit memo ages against: memo_date + the referenced
    invoice's terms interval (invoice.due_date - invoice.invoice_date).

    A `SalesMemo` has no `due_date` of its own, and invoices bucket on
    `due_date` -- so bucketing a memo on its raw `memo_date` compares an
    ISSUE date to invoices' DUE dates, not like-for-like: a debit note and
    an invoice raised the same day on 30-day terms would land in different
    buckets, the memo reading a full terms-period older than it
    economically is. Deriving the due date preserves the intent that a
    memo ages independently (it does not inherit an old invoice's age)
    while comparing due-date to due-date.

    Fallback: `SalesInvoice.due_date` is declared NOT NULL today, but a
    past migration or a legacy bulk import may leave a real row with it
    unset (the batch-migration drift gotcha) -- when either
    referenced date is missing, the terms interval is zero and the
    derived due date is simply the memo_date. `calculate_age_bucket`
    already tolerates a null due date, so this needs no special-casing
    downstream.
    """
    if invoice_due_date and invoice_date:
        interval = invoice_due_date - invoice_date
    else:
        interval = timedelta(0)
    return memo_date + interval


def _ap_settled_as_of(ap_ids, as_of_date):
    """{ap_id: amount paid as of as_of_date} from posted CDVs."""
    from app.cash_disbursements.models import CashDisbursementVoucher, CDVApLine
    if not ap_ids:
        return {}
    rows = (
        db.session.query(CDVApLine.ap_id, db.func.sum(CDVApLine.amount_applied))
        .join(CashDisbursementVoucher,
              CDVApLine.cdv_id == CashDisbursementVoucher.id)
        .filter(CDVApLine.ap_id.in_(ap_ids),
                CashDisbursementVoucher.status == 'posted',
                CashDisbursementVoucher.cdv_date <= as_of_date)
        .group_by(CDVApLine.ap_id)
        .all()
    )
    return {ap_id: Decimal(str(total or 0)) for ap_id, total in rows}


def _build_ar_aging_data(as_of_date, branch_ids, *, include_branch=False,
                         viewable_branch_ids=None):
    """Build AR aging data for the given as_of_date and branches.

    Point-in-time: only invoices dated on or before as_of_date, each stated net
    of collections recorded up to that date (ignoring any later receipt).

    branch_ids is a LIST — the per-branch report passes [branch_id]. None means
    NO branch filter at all ("all branches" = every invoice, not just those in
    branches that still exist): branch_id is nullable, branch delete does not
    check dependent transactions, and SQLite FK enforcement is off app-wide, so
    a deleted branch can leave invoices with a dangling branch_id. Building
    "all branches" from a snapshot of the current `branches` table would
    silently drop those invoices from a report whose whole purpose is a
    reconciling company-wide AR total. Customers are grouped by customer_id
    (falling back to the customer_name snapshot only when customer_id is null)
    and displayed under the Customer master's current name, so a snapshot name
    that drifted in one branch does not split one customer into two rows.

    include_branch adds branch_id / branch_code / viewable to each invoice dict.
    viewable is computed from viewable_branch_ids — passed in rather than read
    from current_user, so this stays free of request state and unit-testable.
    None means "everything is viewable", which is the per-branch report's case.
    """
    from app.branches.models import Branch
    from app.sales_memos.models import SalesMemo

    q = SalesInvoice.query.filter(
        SalesInvoice.status.in_(_SETTLEABLE_STATUSES),
        SalesInvoice.invoice_date <= as_of_date)
    if branch_ids is not None:
        q = q.filter(SalesInvoice.branch_id.in_(branch_ids))
    invoices = q.order_by(SalesInvoice.customer_name, SalesInvoice.due_date).all()

    collected = _ar_settled_as_of([i.id for i in invoices], as_of_date)

    # Posted debit memos carry their own receivable, separate from the
    # invoice they reference (see module docstring on _memo_settled_as_of).
    # Credit memos are already represented via the referenced invoice's
    # balance (or are not AR at all) -- including them here would double
    # count. Draft/voided memos are not a booked receivable.
    mq = (SalesMemo.query
          .join(SalesInvoice, SalesMemo.sales_invoice_id == SalesInvoice.id)
          .filter(SalesMemo.memo_type == 'debit',
                  SalesMemo.status == 'posted',
                  SalesMemo.memo_date <= as_of_date))
    if branch_ids is not None:
        mq = mq.filter(SalesInvoice.branch_id.in_(branch_ids))
    memos = mq.all()

    memo_collected = _memo_settled_as_of([m.id for m in memos], as_of_date)

    branch_codes = {}
    branch_themes = {}
    if include_branch:
        for b in Branch.query.all():
            branch_codes[b.id] = b.code
            branch_themes[b.id] = b.theme_color

    cust_ids = {i.customer_id for i in invoices if i.customer_id}
    cust_ids |= {m.customer_id for m in memos if m.customer_id}
    master_names = {}
    if cust_ids:
        master_names = {c.id: c.name for c in
                        Customer.query.filter(Customer.id.in_(cust_ids)).all()}

    customers = {}
    for invoice in invoices:
        balance_as_of = (Decimal(str(invoice.total_amount))
                         - collected.get(invoice.id, Decimal('0.00')))
        if balance_as_of <= 0:
            continue
        key = invoice.customer_id if invoice.customer_id else f'name:{invoice.customer_name}'
        if key not in customers:
            customers[key] = {
                'name': master_names.get(invoice.customer_id) or invoice.customer_name,
                'invoices': [],
                'current': Decimal('0.00'),
                '1-30': Decimal('0.00'),
                '31-60': Decimal('0.00'),
                '61-90': Decimal('0.00'),
                '90+': Decimal('0.00'),
                'total': Decimal('0.00'),
            }
        bucket = calculate_age_bucket(invoice.due_date, as_of_date)
        row = {
            'doc_type': 'invoice',
            'invoice_id': invoice.id,
            'invoice_number': invoice.invoice_number,
            'invoice_date': invoice.invoice_date,
            'due_date': invoice.due_date,
            'balance_due': balance_as_of,
            'bucket': bucket,
            'days_overdue': max(0, (as_of_date - invoice.due_date).days) if invoice.due_date else 0,
        }
        if include_branch:
            row['branch_id'] = invoice.branch_id
            row['branch_code'] = branch_codes.get(invoice.branch_id, '')
            row['branch_theme'] = branch_themes.get(invoice.branch_id)
            row['viewable'] = (viewable_branch_ids is None
                               or invoice.branch_id in viewable_branch_ids)
        customers[key]['invoices'].append(row)
        customers[key][bucket] += balance_as_of
        customers[key]['total'] += balance_as_of

    for memo in memos:
        balance_as_of = (Decimal(str(memo.total_amount))
                         - memo_collected.get(memo.id, Decimal('0.00')))
        if balance_as_of <= 0:
            continue
        key = memo.customer_id if memo.customer_id else f'name:{memo.customer_name}'
        if key not in customers:
            customers[key] = {
                'name': master_names.get(memo.customer_id) or memo.customer_name,
                'invoices': [],
                'current': Decimal('0.00'),
                '1-30': Decimal('0.00'),
                '31-60': Decimal('0.00'),
                '61-90': Decimal('0.00'),
                '90+': Decimal('0.00'),
                'total': Decimal('0.00'),
            }
        # Branch fields come from the REFERENCED invoice, never the memo's
        # own branch_id -- SalesMemo.sales_invoice_id is nullable=False, so
        # this always resolves (see design doc fact 3).
        ref_invoice = memo.sales_invoice
        derived_due = _memo_derived_due_date(
            memo.memo_date, ref_invoice.invoice_date, ref_invoice.due_date)
        bucket = calculate_age_bucket(derived_due, as_of_date)
        row = {
            'doc_type': 'debit_memo',
            'memo_id': memo.id,
            'memo_number': memo.memo_number,
            'memo_date': memo.memo_date,
            # Existing invoice-row keys, kept populated so nothing
            # downstream breaks on a missing key.
            'invoice_id': ref_invoice.id,
            'invoice_number': memo.memo_number,
            'invoice_date': memo.memo_date,
            'due_date': derived_due,
            'balance_due': balance_as_of,
            'bucket': bucket,
            'days_overdue': max(0, (as_of_date - derived_due).days) if derived_due else 0,
        }
        if include_branch:
            row['branch_id'] = ref_invoice.branch_id
            row['branch_code'] = branch_codes.get(ref_invoice.branch_id, '')
            row['branch_theme'] = branch_themes.get(ref_invoice.branch_id)
            row['viewable'] = (viewable_branch_ids is None
                               or ref_invoice.branch_id in viewable_branch_ids)
        customers[key]['invoices'].append(row)
        customers[key][bucket] += balance_as_of
        customers[key]['total'] += balance_as_of

    grand_totals = {
        'current': Decimal('0.00'), '1-30': Decimal('0.00'),
        '31-60': Decimal('0.00'), '61-90': Decimal('0.00'),
        '90+': Decimal('0.00'), 'total': Decimal('0.00'),
    }
    for c in customers.values():
        for k in grand_totals:
            grand_totals[k] += c[k]

    customers_list = sorted(customers.values(), key=lambda x: x['total'], reverse=True)
    return customers_list, grand_totals


def _build_ap_aging_data(as_of_date, branch_id):
    """Build AP aging data for the given as_of_date and branch.

    Point-in-time, on the same contract as _build_ar_aging_data: only bills
    dated on or before as_of_date, each stated net of payments recorded up to
    that date (ignoring any later disbursement).

    Returns (vendors_list, grand_totals).
    vendors_list: list of dicts, each:
      {'name': str, 'bills': [...], 'current': Decimal, '1-30': Decimal,
       '31-60': Decimal, '61-90': Decimal, '90+': Decimal, 'total': Decimal}
      sorted by total desc.
    grand_totals: dict with keys 'current','1-30','31-60','61-90','90+','total' as Decimals.
    """
    bills = AccountsPayable.query.filter(
        AccountsPayable.status.in_(_SETTLEABLE_STATUSES),
        AccountsPayable.ap_date <= as_of_date,
        AccountsPayable.branch_id == branch_id,
        AccountsPayable.payee_type == 'vendor',   # exclude employee-payee vouchers
    ).order_by(AccountsPayable.vendor_name, AccountsPayable.due_date).all()

    paid = _ap_settled_as_of([b.id for b in bills], as_of_date)

    vendors = {}
    for bill in bills:
        balance_as_of = (Decimal(str(bill.total_amount))
                         - paid.get(bill.id, Decimal('0.00')))
        if balance_as_of <= 0:
            continue
        key = bill.vendor_name
        if key not in vendors:
            vendors[key] = {
                'name': bill.vendor_name,
                'bills': [],
                'current': Decimal('0.00'),
                '1-30': Decimal('0.00'),
                '31-60': Decimal('0.00'),
                '61-90': Decimal('0.00'),
                '90+': Decimal('0.00'),
                'total': Decimal('0.00'),
            }
        bucket = calculate_age_bucket(bill.due_date, as_of_date)
        vendors[key]['bills'].append({
            'ap_id': bill.id,
            'ap_number': bill.ap_number,
            'ap_date': bill.ap_date,
            'due_date': bill.due_date,
            'balance_due': balance_as_of,
            'bucket': bucket,
            'days_overdue': max(0, (as_of_date - bill.due_date).days) if bill.due_date else 0,
        })
        vendors[key][bucket] += balance_as_of
        vendors[key]['total'] += balance_as_of

    grand_totals = {
        'current': Decimal('0.00'), '1-30': Decimal('0.00'),
        '31-60': Decimal('0.00'), '61-90': Decimal('0.00'),
        '90+': Decimal('0.00'), 'total': Decimal('0.00'),
    }
    for v in vendors.values():
        for k in grand_totals:
            grand_totals[k] += v[k]

    vendors_list = sorted(vendors.values(), key=lambda x: x['total'], reverse=True)
    return vendors_list, grand_totals


@reports_bp.route('/reports')
@login_required
def index():
    """Reports dashboard."""
    return render_template('reports/index.html')


@reports_bp.route('/reports/ar-aging')
@login_required
def ar_aging():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()

    current_branch_id = session.get('selected_branch_id')
    customers_list, grand_totals = _build_ar_aging_data(as_of_date, [current_branch_id])
    return render_template('reports/ar_aging.html',
                           customers=customers_list,
                           grand_totals=grand_totals,
                           as_of_date=as_of_date)


@reports_bp.route('/reports/ar-aging-combined')
@login_required
def ar_aging_combined():
    """AR aging across ALL branches, with per-invoice branch labels.

    Data scope is unfiltered by branch (branch_ids=None): every invoice
    regardless of branch, including a deactivated branch (still carries open
    receivables) and an invoice whose branch_id is dangling (references no
    existing `branches` row -- branch delete does not check dependent
    transactions and SQLite FK enforcement is off app-wide). Dropping either
    would understate a total whose whole purpose is to reconcile company-wide
    AR. `viewable` is computed against get_accessible_branches (active-only)
    AND the accounts_receivable module, so an invoice in a branch the user
    cannot reach -- or a user without accounts_receivable access at all -- is
    shown but not clickable.
    """
    from app.users.utils import get_accessible_branches
    from app.users.module_access import can_access_module

    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()

    # viewable also requires the accounts_receivable module: a user granted
    # ar_aging_combined but not accounts_receivable would otherwise get a
    # rendered link that enforce_module_access bounces to the dashboard.
    if can_access_module(current_user, 'accounts_receivable'):
        viewable_ids = {b.id for b in get_accessible_branches(current_user)}
    else:
        viewable_ids = set()
    customers_list, grand_totals = _build_ar_aging_data(
        as_of_date, None, include_branch=True,
        viewable_branch_ids=viewable_ids)
    return render_template('reports/ar_aging_combined.html',
                           customers=customers_list,
                           grand_totals=grand_totals,
                           as_of_date=as_of_date)


@reports_bp.route('/reports/statement-of-account')
@login_required
@accountant_or_admin_required
def statement_of_account():
    branch_id = session.get('selected_branch_id')
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.name).all()
    customer_id = request.args.get('customer_id', type=int)
    period = resolve_period(request.args, ph_now().date())

    statement = None
    customer = None
    if customer_id:
        customer = db.session.get(Customer, customer_id)
        if customer:
            statement = build_statement_of_account(customer_id, branch_id, period)

    return render_template('reports/statement_of_account.html',
                           customers=customers, customer=customer,
                           customer_id=customer_id, period=period,
                           statement=statement, company=get_company_identity())


@reports_bp.route('/reports/statement-of-account/print')
@login_required
@accountant_or_admin_required
def statement_of_account_print():
    branch_id = session.get('selected_branch_id')
    customer_id = request.args.get('customer_id', type=int)
    customer = db.session.get(Customer, customer_id) if customer_id else None
    if not customer:
        flash('Select a customer to print a statement.', 'error')
        return redirect(url_for('reports.statement_of_account'))
    period = resolve_period(request.args, ph_now().date())
    statement = build_statement_of_account(customer_id, branch_id, period)
    return render_template('reports/statement_of_account_print.html',
                           customer=customer, period=period, statement=statement,
                           company=get_company_identity())


@reports_bp.route('/reports/statement-of-account/export/excel')
@login_required
@accountant_or_admin_required
def statement_of_account_export_excel():
    branch_id = session.get('selected_branch_id')
    customer_id = request.args.get('customer_id', type=int)
    customer = db.session.get(Customer, customer_id) if customer_id else None
    if not customer:
        flash('Select a customer to export a statement.', 'error')
        return redirect(url_for('reports.statement_of_account'))
    period = resolve_period(request.args, ph_now().date())
    s = build_statement_of_account(customer_id, branch_id, period)

    rows = [{'date': '', 'doc_number': 'Balance forward', 'particulars': '',
             'charge': '', 'credit': '',
             'balance': float(s['opening_balance'])}]
    for r in s['rows']:
        rows.append({'date': r['date'].isoformat(), 'doc_number': r['doc_number'],
                     'particulars': r['particulars'],
                     'charge': float(r['charge']) if r['charge'] else '',
                     'credit': float(r['credit']) if r['credit'] else '',
                     'balance': float(r['running_balance'])})
    rows.append({'date': '', 'doc_number': 'Closing balance', 'particulars': '',
                 'charge': '', 'credit': '', 'balance': float(s['closing_balance'])})

    columns = ['date', 'doc_number', 'particulars', 'charge', 'credit', 'balance']
    headers = ['Date', 'Document', 'Particulars', 'Charge', 'Credit', 'Balance']
    return export_to_excel(
        rows, columns, headers,
        filename=f'SOA_{customer.code}_{period["date_from"]}_{period["date_to"]}.xlsx',
        title=f'Statement of Account — {customer.name} — {period["label"]}')


@reports_bp.route('/reports/ap-aging')
@login_required
def ap_aging():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()

    current_branch_id = session.get('selected_branch_id')
    vendors_list, grand_totals = _build_ap_aging_data(as_of_date, current_branch_id)
    return render_template('reports/ap_aging.html',
                           vendors=vendors_list,
                           grand_totals=grand_totals,
                           as_of_date=as_of_date)


def _gl_params():
    """Shared (start_date, end_date, account_id, branch_id) parsing for GL routes."""
    today = date.today()
    start_default = date(today.year, 1, 1)  # first day of the current year

    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, ''))
        except (ValueError, TypeError):
            return fallback

    return (_parse('start_date', start_default),
            _parse('end_date', today),
            request.args.get('account_id', type=int),
            session.get('selected_branch_id'))


def _flatten_ledger(ledger):
    """Flatten the book into export rows: a header row per account, its lines, a subtotal."""
    rows = []
    for acct in ledger['accounts']:
        rows.append({'date': f"{acct['code']} - {acct['name']}", 'source': '',
                     'particulars': 'Opening balance', 'debit': '', 'credit': '',
                     'balance': acct['opening_balance']})
        for line in acct['lines']:
            rows.append({
                'date': line['entry_date'],
                'source': line['source']['label'],
                'particulars': line['description'] + (f"  (from {line['moved_from']})" if line.get('moved_from') else ''),
                'debit': line['debit'] or '', 'credit': line['credit'] or '',
                'balance': line['running_balance'],
            })
        rows.append({'date': '', 'source': '', 'particulars': 'Closing balance',
                     'debit': acct['total_debit'], 'credit': acct['total_credit'],
                     'balance': acct['closing_balance']})
    return rows


_GL_COLUMNS = ['date', 'source', 'particulars', 'debit', 'credit', 'balance']
_GL_HEADERS = ['Date', 'Source', 'Particulars', 'Debit', 'Credit', 'Balance']


@reports_bp.route('/reports/general-ledger')
@login_required
def general_ledger():
    """All-accounts General Ledger book for the selected branch."""
    start_date, end_date, account_id, branch_id = _gl_params()
    rb = _basis()
    ledger = generate_general_ledger(start_date, end_date, branch_id, account_id=account_id, reporting_basis=rb)
    _attach_source_links(ledger, branch_id)

    accounts = get_postable_accounts()
    return render_template('reports/general_ledger.html',
                           ledger=ledger,
                           start_date=start_date,
                           end_date=end_date,
                           accounts=accounts,
                           selected_account_id=account_id,
                           basis_summary=_owners_summary(rb, start_date, end_date, branch_id))


@reports_bp.route('/reports/general-ledger/export/excel')
@login_required
def general_ledger_export_excel():
    start_date, end_date, account_id, branch_id = _gl_params()
    rb = _basis()
    ledger = generate_general_ledger(start_date, end_date, branch_id, account_id=account_id, reporting_basis=rb)
    _attach_source_links(ledger, branch_id)
    # GLX A (owner, 14 Nov 2026): the owner's layout -- company, account, title, period, a live
    # running balance -- see app/reports/gl_export.py. The CSV export keeps the flat rows.
    from app.reports.gl_export import gl_excel_response
    from app.settings import AppSettings
    return gl_excel_response(
        ledger, start_date, end_date, AppSettings.get_setting('company_name', '') or '',
        filename=f'general_ledger_{start_date.isoformat()}_to_{end_date.isoformat()}.xlsx',
        note=OWNERS_NOTE if rb == OWNERS else None)


@reports_bp.route('/reports/general-ledger/export/csv')
@login_required
def general_ledger_export_csv():
    start_date, end_date, account_id, branch_id = _gl_params()
    rb = _basis()
    ledger = generate_general_ledger(start_date, end_date, branch_id, account_id=account_id, reporting_basis=rb)
    _attach_source_links(ledger, branch_id)
    rows = _flatten_ledger(ledger)
    if rb == OWNERS:
        rows = [{'date': OWNERS_NOTE, 'source': '', 'particulars': '', 'debit': '', 'credit': '', 'balance': ''}] + rows
    return export_to_csv(
        rows, _GL_COLUMNS, _GL_HEADERS,
        filename=f'general_ledger_{start_date.isoformat()}_to_{end_date.isoformat()}.csv')


@reports_bp.route('/reports/general-ledger/print')
@login_required
def general_ledger_print():
    start_date, end_date, account_id, branch_id = _gl_params()
    rb = _basis()
    ledger = generate_general_ledger(start_date, end_date, branch_id, account_id=account_id, reporting_basis=rb)
    _attach_source_links(ledger, branch_id)
    period_label = (f"{start_date.strftime('%b %d, %Y')} to "
                    f"{end_date.strftime('%b %d, %Y')}")
    return render_template('reports/general_ledger_print.html',
                           ledger=ledger, start_date=start_date, end_date=end_date,
                           company=get_company_identity(), period_label=period_label,
                           basis_summary=_owners_summary(rb, start_date, end_date, branch_id))


# BIR Compliance Reports

@reports_bp.route('/reports/bir')
@login_required
@accountant_or_admin_required
def bir_index():
    current_year = datetime.now().year
    current_month = datetime.now().month
    current_quarter = ((current_month - 1) // 3) + 1

    return render_template('reports/bir_index.html',
                         current_year=current_year,
                         current_month=current_month,
                         current_quarter=current_quarter,
                         company=get_company_identity())


@reports_bp.route('/reports/bir/sales')
@login_required
@accountant_or_admin_required
def bir_sales():
    """Summary List of Sales (Annex A) - Monthly VAT Sales"""
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    sales_data = get_summary_list_of_sales(year, month, branch_id=current_branch_id)

    return render_template('reports/bir_sales.html',
                         sales_data=sales_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/bir/sales/export/excel')
@login_required
@accountant_or_admin_required
def bir_sales_export_excel():
    """Export Summary List of Sales to Excel"""
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    sales_data = get_summary_list_of_sales(year, month, branch_id=current_branch_id)

    columns = ['customer_tin', 'customer_name', 'customer_address', 'vatable_sales',
               'vat_exempt_sales', 'zero_rated_sales', 'government_sales',
               'unclassified_sales', 'vat_amount', 'gross_sales']
    headers = ['TIN', 'Customer Name', 'Address', 'Vatable Sales',
               'VAT-Exempt Sales', 'Zero-Rated Sales', 'Government Sales',
               'Unclassified Sales', 'Output VAT', 'Gross Sales']

    filename = f'BIR_Summary_Sales_{year}_{month:02d}.xlsx'
    title = f'Summary List of Sales - {get_month_name(month)} {year}'

    return export_to_excel(sales_data, columns, headers, filename, title)


@reports_bp.route('/reports/bir/purchases')
@login_required
@accountant_or_admin_required
def bir_purchases():
    """Summary List of Purchases (Annex B) - Monthly VAT Purchases"""
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    purchases_data = get_summary_list_of_purchases(year, month, branch_id=current_branch_id)

    return render_template('reports/bir_purchases.html',
                         purchases_data=purchases_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/bir/purchases/export/excel')
@login_required
@accountant_or_admin_required
def bir_purchases_export_excel():
    """Export Summary List of Purchases to Excel"""
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    purchases_data = get_summary_list_of_purchases(year, month, branch_id=current_branch_id)

    columns = ['vendor_tin', 'vendor_name', 'vendor_address', 'vendor_invoice_number',
               'capital_goods', 'domestic_goods', 'domestic_services', 'importation',
               'nonresident_services', 'exempt', 'zero_rated', 'not_qualified',
               'unclassified_purchases', 'input_vat', 'gross_purchases']
    headers = ['TIN', 'Vendor Name', 'Address', 'Invoice #', 'Capital Goods',
               'Domestic Goods', 'Domestic Services', 'Importation',
               'Non-Resident Services', 'Exempt', 'Zero-Rated', 'Not Qualified',
               'Unclassified', 'Input VAT', 'Gross Purchases']

    filename = f'BIR_Summary_Purchases_{year}_{month:02d}.xlsx'
    title = f'Summary List of Purchases - {get_month_name(month)} {year}'

    return export_to_excel(purchases_data, columns, headers, filename, title)


@reports_bp.route('/reports/bir/alphalist')
@login_required
@accountant_or_admin_required
def bir_alphalist():
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', ((datetime.now().month - 1) // 3) + 1, type=int)
    current_branch_id = session.get('selected_branch_id')
    payees_data = get_alphalist_of_payees(year, quarter, branch_id=current_branch_id)
    final_advisory = count_excluded_final_tax(year, quarter, 'payor', current_branch_id)

    return render_template('reports/bir_alphalist.html',
                         payees_data=payees_data,
                         year=year,
                         quarter=quarter,
                         quarter_name=get_quarter_name(quarter),
                         quarter_months=get_quarter_months(quarter),
                         final_advisory=final_advisory,
                         company=get_company_identity())


@reports_bp.route('/reports/bir/alphalist/export/excel')
@login_required
@accountant_or_admin_required
def bir_alphalist_export_excel():
    """Export Alphalist of Payees to Excel"""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', ((datetime.now().month - 1) // 3) + 1, type=int)
    current_branch_id = session.get('selected_branch_id')
    payees_data = get_alphalist_of_payees(year, quarter, branch_id=current_branch_id)

    columns = ['payee_tin', 'payee_name', 'payee_address', 'atc_code',
               'tax_rate', 'gross_income', 'tax_withheld', 'month_paid']
    headers = ['TIN', 'Payee Name', 'Address', 'ATC Code',
               'Tax Rate (%)', 'Gross Income', 'Tax Withheld', 'Month/s Paid']

    filename = f'BIR_Alphalist_Payees_{year}_Q{quarter}.xlsx'
    title = f'Alphalist of Payees - {get_quarter_name(quarter)} {year}'

    return export_to_excel(payees_data, columns, headers, filename, title)


@reports_bp.route('/reports/bir/2307')
@login_required
@accountant_or_admin_required
def bir_2307_index():
    """Quarter list of vendors we withheld creditable tax from, each with a 2307 to print."""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', ((datetime.now().month - 1) // 3) + 1, type=int)
    current_branch_id = session.get('selected_branch_id')
    certificates = get_2307_certificates(year, quarter, branch_id=current_branch_id)
    final_advisory = count_excluded_final_tax(year, quarter, 'payor', current_branch_id)
    return render_template('reports/bir_2307_index.html', certificates=certificates,
                           year=year, quarter=quarter,
                           quarter_name=get_quarter_name(quarter),
                           final_advisory=final_advisory,
                           company=get_company_identity())


@reports_bp.route('/reports/bir/2307/print')
@login_required
@accountant_or_admin_required
def bir_2307_print():
    """Box-style BIR 2307 facsimile for one payee (vendor or employee) for the quarter."""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', ((datetime.now().month - 1) // 3) + 1, type=int)
    # A vendor's link stays ?vendor_id=N; an employee payee (vendor_id NULL)
    # is addressed as ?payee_type=employee&payee_id=N.
    payee_type = request.args.get('payee_type', 'vendor')
    payee_id = request.args.get('payee_id', type=int) or request.args.get('vendor_id', type=int)
    current_branch_id = session.get('selected_branch_id')
    certificates = get_2307_certificates(year, quarter, branch_id=current_branch_id)
    cert = next((c for c in certificates
                 if c['payee_type'] == payee_type and c['payee_id'] == payee_id), None)
    if cert is None:
        abort(404)
    return render_template('reports/bir_2307_print.html', cert=cert, year=year,
                           quarter=quarter, quarter_name=get_quarter_name(quarter),
                           company=get_company_identity())


@reports_bp.route('/reports/bir/vat-return')
@login_required
@accountant_or_admin_required
def bir_vat_return():
    """Net-VAT worksheet (BIR 2550Q pre-cursor) for a quarter."""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', (datetime.now().month - 1) // 3 + 1, type=int)
    data = get_vat_return_summary(year, quarter)
    return render_template('reports/bir_vat_return.html', data=data, year=year,
                           quarter=quarter, company=get_company_identity())


@reports_bp.route('/reports/bir/vat-return/print')
@login_required
@accountant_or_admin_required
def bir_vat_return_print():
    """Box-numbered 2550Q facsimile -- the file copy and the eBIRForms keying sheet."""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', (datetime.now().month - 1) // 3 + 1, type=int)
    data = get_vat_return_summary(year, quarter)
    return render_template('reports/bir_vat_return_print.html', data=data, year=year,
                           quarter=quarter, company=get_company_identity())


@reports_bp.route('/reports/bir/vat-return/export/excel')
@login_required
@accountant_or_admin_required
def bir_vat_return_export_excel():
    """Export the 2550Q worksheet + Part I/II schedules to Excel."""
    year = request.args.get('year', datetime.now().year, type=int)
    quarter = request.args.get('quarter', (datetime.now().month - 1) // 3 + 1, type=int)
    data = get_vat_return_summary(year, quarter)

    def _sched_rows(section, sched):
        out = [{'section': section, 'line': r['label'],
                'base': f"{r['base']:.2f}", 'tax': f"{r['tax']:.2f}"} for r in sched['rows']]
        out.append({'section': section, 'line': 'Total',
                    'base': f"{sched['total_base']:.2f}", 'tax': f"{sched['total_tax']:.2f}"})
        return out

    rows = [
        {'section': 'Summary', 'line': 'Output VAT', 'base': '', 'tax': f"{data['output_vat']:.2f}"},
        {'section': 'Summary', 'line': 'Input VAT (this quarter)', 'base': '', 'tax': f"{data['input_vat']:.2f}"},
        {'section': 'Summary', 'line': 'Excess Input Tax carried over', 'base': '', 'tax': f"{data['prior_carryover']:.2f}"},
        {'section': 'Summary', 'line': 'Total creditable', 'base': '', 'tax': f"{data['creditable']:.2f}"},
        {'section': 'Summary', 'line': 'VAT Payable', 'base': '', 'tax': f"{data['net_payable']:.2f}"},
        {'section': 'Summary', 'line': 'Excess Input Tax carried forward', 'base': '', 'tax': f"{data['new_carryover']:.2f}"},
    ]
    rows += _sched_rows('Part I - Output Tax', data['sales_schedule'])
    rows += _sched_rows('Part II - Input Tax', data['input_schedule'])

    filename = f'VAT_Return_2550Q_{year}_Q{quarter}.xlsx'
    title = f'VAT Return 2550Q - {get_quarter_name(quarter)} {year}'
    return export_to_excel(rows, ['section', 'line', 'base', 'tax'],
                           ['Section', 'Line', 'Amount', 'Tax'], filename, title)


# ============================================================================
# PAYROLL GOVERNMENT REMITTANCE REPORTS
# ============================================================================

@reports_bp.route('/reports/payroll/sss-remittance')
@login_required
@accountant_or_admin_required
def sss_remittance():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    sss_data = get_sss_remittance(year, month, branch_id=current_branch_id)

    return render_template('reports/payroll_sss_remittance.html',
                         sss_data=sss_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/payroll/sss-remittance/export/excel')
@login_required
@accountant_or_admin_required
def sss_remittance_export_excel():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    sss_data = get_sss_remittance(year, month, branch_id=current_branch_id)

    columns = ['employee_no', 'employee_name', 'sss_no', 'sss_ee', 'sss_er', 'sss_ec', 'total']
    headers = ['Employee No.', 'Employee Name', 'SSS No.', 'EE Share', 'ER Share',
               'EC', 'Total Contribution']

    filename = f'SSS_Remittance_{year}_{month:02d}.xlsx'
    title = f'SSS Contribution Collection List - {get_month_name(month)} {year}'

    return export_to_excel(sss_data, columns, headers, filename, title)


@reports_bp.route('/reports/payroll/philhealth-remittance')
@login_required
@accountant_or_admin_required
def philhealth_remittance():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    philhealth_data = get_philhealth_remittance(year, month, branch_id=current_branch_id)

    return render_template('reports/payroll_philhealth_remittance.html',
                         philhealth_data=philhealth_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/payroll/philhealth-remittance/export/excel')
@login_required
@accountant_or_admin_required
def philhealth_remittance_export_excel():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    philhealth_data = get_philhealth_remittance(year, month, branch_id=current_branch_id)

    columns = ['employee_no', 'employee_name', 'philhealth_no', 'philhealth_ee',
               'philhealth_er', 'total']
    headers = ['Employee No.', 'Employee Name', 'PhilHealth No.', 'EE Premium',
               'ER Premium', 'Total Premium']

    filename = f'PhilHealth_Remittance_{year}_{month:02d}.xlsx'
    title = f"PhilHealth Employer's Remittance Report - {get_month_name(month)} {year}"

    return export_to_excel(philhealth_data, columns, headers, filename, title)


@reports_bp.route('/reports/payroll/pagibig-remittance')
@login_required
@accountant_or_admin_required
def pagibig_remittance():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    pagibig_data = get_pagibig_remittance(year, month, branch_id=current_branch_id)

    return render_template('reports/payroll_pagibig_remittance.html',
                         pagibig_data=pagibig_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/payroll/pagibig-remittance/export/excel')
@login_required
@accountant_or_admin_required
def pagibig_remittance_export_excel():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    pagibig_data = get_pagibig_remittance(year, month, branch_id=current_branch_id)

    columns = ['employee_no', 'employee_name', 'pagibig_no', 'pagibig_ee', 'pagibig_er', 'total']
    headers = ['Employee No.', 'Employee Name', 'Pag-IBIG No.', 'EE Share', 'ER Share',
               'Total Contribution']

    filename = f'PagIBIG_Remittance_{year}_{month:02d}.xlsx'
    title = f'Pag-IBIG Monthly Contribution Remittance Form - {get_month_name(month)} {year}'

    return export_to_excel(pagibig_data, columns, headers, filename, title)


@reports_bp.route('/reports/payroll/bir-1601c')
@login_required
@accountant_or_admin_required
def bir_1601c():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    wht_data = get_bir_1601c(year, month, branch_id=current_branch_id)

    return render_template('reports/payroll_bir_1601c.html',
                         wht_data=wht_data,
                         year=year,
                         month=month,
                         month_name=get_month_name(month),
                         company=get_company_identity())


@reports_bp.route('/reports/payroll/bir-1601c/export/excel')
@login_required
@accountant_or_admin_required
def bir_1601c_export_excel():
    year = request.args.get('year', datetime.now().year, type=int)
    month = request.args.get('month', datetime.now().month, type=int)
    current_branch_id = session.get('selected_branch_id')
    wht_data = get_bir_1601c(year, month, branch_id=current_branch_id)

    columns = ['employee_no', 'employee_name', 'tin', 'taxable_comp', 'wht']
    headers = ['Employee No.', 'Employee Name', 'TIN', 'Taxable Compensation', 'Tax Withheld']

    filename = f'BIR_1601C_{year}_{month:02d}.xlsx'
    title = f'BIR 1601-C - Monthly Remittance Return of Income Taxes Withheld on Compensation - {get_month_name(month)} {year}'

    return export_to_excel(wht_data, columns, headers, filename, title)


@reports_bp.route('/reports/payroll')
@login_required
@accountant_or_admin_required
def payroll_remittances_index():
    current_year = datetime.now().year
    current_month = datetime.now().month

    return render_template('reports/payroll_remittances_index.html',
                         current_year=current_year,
                         current_month=current_month)


# ============================================================================
# FINANCIAL STATEMENTS
# ============================================================================

def _tb_params():
    """Shared (as_of_date, branch_id) for Trial Balance & Balance Sheet routes.

    Defaults the reporting date to the end of the current month (PH time).
    """
    default = end_of_month(ph_now().date())
    as_of_str = request.args.get('as_of', default.isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except (ValueError, TypeError):
        as_of_date = default
    return as_of_date, session.get('selected_branch_id')


_TB_COLUMNS = ['code', 'name', 'debit_balance', 'credit_balance']
_TB_HEADERS = ['Account Code', 'Account Name', 'Debit', 'Credit']


@reports_bp.route('/reports/trial-balance')
@login_required
def trial_balance():
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    trial_balance_data = generate_trial_balance(as_of_date, branch_id=branch_id, reporting_basis=rb)
    return render_template('reports/trial_balance.html',
                           trial_balance=trial_balance_data,
                           as_of_date=as_of_date,
                           basis_summary=_owners_summary(rb, None, as_of_date, branch_id))


@reports_bp.route('/reports/trial-balance/export/excel')
@login_required
def trial_balance_export_excel():
    """Export Trial Balance to Excel"""
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    trial_balance_data = generate_trial_balance(as_of_date, branch_id=branch_id, reporting_basis=rb)
    filename = f'Trial_Balance_{as_of_date.isoformat()}.xlsx'
    title = f'Trial Balance - As of {as_of_date.strftime("%B %d, %Y")}' + (f' - {OWNERS_NOTE}' if rb == OWNERS else '')
    return export_to_excel(trial_balance_data['accounts'], _TB_COLUMNS, _TB_HEADERS, filename, title)


@reports_bp.route('/reports/trial-balance/print')
@login_required
def trial_balance_print():
    from app.settings import AppSettings
    from app.branches.models import Branch
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    trial_balance_data = generate_trial_balance(as_of_date, branch_id=branch_id, reporting_basis=rb)
    company = {
        'name': AppSettings.get_setting('company_name', ''),
        'address': AppSettings.get_setting('company_address', ''),
        'tin': AppSettings.get_setting('company_tin', ''),
    }
    branch = db.session.get(Branch, branch_id) if branch_id else None
    branch_name = branch.name if (branch and Branch.query.count() > 1) else None
    return render_template('reports/trial_balance_print.html',
                           trial_balance=trial_balance_data, as_of_date=as_of_date,
                           company=company, branch_name=branch_name,
                           basis_summary=_owners_summary(rb, None, as_of_date, branch_id))


def _stmt_params():
    """Single reporting-date parsing for Income Statement & Cash Flow.

    Returns (as_of, mtd_start, ytd_start, branch_id). Reporting date defaults to
    the end of the current month (PH time); param name 'as_of'. A legacy
    'end_date' param is accepted as the reporting date for back-compat.
    """
    default = end_of_month(ph_now().date())
    raw = request.args.get('as_of') or request.args.get('end_date') or default.isoformat()
    try:
        as_of = date.fromisoformat(raw)
    except (ValueError, TypeError):
        as_of = default
    mtd_start = as_of.replace(day=1)
    ytd_start = date(as_of.year, 1, 1)
    return as_of, mtd_start, ytd_start, session.get('selected_branch_id')


def _budget_variance_params():
    """(fiscal_year, month, branch_id) for the Budget-vs-Actual Variance report.
    Defaults to the current PH year/month. Param names 'fiscal_year'/'month'."""
    today = ph_now().date()
    try:
        fiscal_year = int(request.args.get('fiscal_year', today.year))
    except (TypeError, ValueError):
        fiscal_year = today.year
    try:
        month = int(request.args.get('month', today.month))
    except (TypeError, ValueError):
        month = today.month
    if month < 1 or month > 12:
        month = today.month
    return fiscal_year, month, session.get('selected_branch_id')


@reports_bp.route('/reports/income-statement')
@login_required
def income_statement():
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    mtd = generate_income_statement(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb)
    ytd = generate_income_statement(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb)
    data = merge_is_two_column(mtd, ytd)
    return render_template('reports/income_statement.html',
                           income_statement=data, as_of=as_of,
                           mtd_start=mtd_start, ytd_start=ytd_start,
                           basis_summary=data.get('basis_summary'),
                           gaap_net_income=_gaap_net_income(rb, mtd_start, ytd_start, as_of, branch_id))


@reports_bp.route('/reports/income-statement/export/excel')
@login_required
def income_statement_export_excel():
    """Export the two-column Income Statement to a formatted Excel workbook."""
    from app.reports.statement_export import build_income_statement_xlsx
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    stmt = merge_is_two_column(
        generate_income_statement(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb),
        generate_income_statement(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb))
    company, branch_name = _bs_company_branch(branch_id)
    as_of_label = f'As of {as_of.strftime("%B %d, %Y")}'
    filename = f'Income_Statement_{as_of.isoformat()}.xlsx'
    return build_income_statement_xlsx(stmt, as_of_label, company, branch_name, filename, basis_note=_export_note(rb))


@reports_bp.route('/reports/income-statement/print')
@login_required
def income_statement_print():
    from app.reports.statement_export import income_statement_lines
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    stmt = merge_is_two_column(
        generate_income_statement(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb),
        generate_income_statement(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb))
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/income_statement_print.html',
                           lines=income_statement_lines(stmt), as_of=as_of,
                           company=company, branch_name=branch_name,
                           basis_summary=stmt.get('basis_summary'),
                           gaap_net_income=_gaap_net_income(rb, mtd_start, ytd_start, as_of, branch_id))


def _bs_company_branch(branch_id):
    """(company dict, branch_name-or-None) for the Balance Sheet export/print headers."""
    from app.settings import AppSettings
    from app.branches.models import Branch
    company = {
        'name': AppSettings.get_setting('company_name', ''),
        'address': AppSettings.get_setting('company_address', ''),
        'tin': AppSettings.get_setting('company_tin', ''),
    }
    branch = db.session.get(Branch, branch_id) if branch_id else None
    branch_name = branch.name if (branch and Branch.query.count() > 1) else None
    return company, branch_name


@reports_bp.route('/reports/sales-by-product-line')
@login_required
def sales_by_product_line():
    from app.reports.product_line import build_sales_by_product_line
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    data = build_sales_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id)
    return render_template('reports/sales_by_product_line.html',
                           data=data, as_of=as_of, mtd_start=mtd_start, ytd_start=ytd_start)


@reports_bp.route('/reports/sales-by-product-line/print')
@login_required
def sales_by_product_line_print():
    from app.reports.product_line import build_sales_by_product_line, sales_by_product_line_rows
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    data = build_sales_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id)
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/sales_by_product_line_print.html',
                           data=data, rows=sales_by_product_line_rows(data), as_of=as_of,
                           company=company, branch_name=branch_name)


@reports_bp.route('/reports/sales-by-product-line/export/excel')
@login_required
def sales_by_product_line_export_excel():
    from app.reports.product_line import build_sales_by_product_line, sales_by_product_line_rows
    from app.utils.export import export_to_excel
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    data = build_sales_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id)
    rows = [{'line': r['label'], 'mtd': r['mtd'], 'ytd': r['ytd']}
            for r in sales_by_product_line_rows(data)]
    headers = ['Product Line', as_of.strftime('%b %Y'), f'YTD {as_of.year}']
    filename = f'Sales_by_Product_Line_{as_of.isoformat()}.xlsx'
    return export_to_excel(rows, ['line', 'mtd', 'ytd'], headers, filename,
                           title='Sales by Product Line')


@reports_bp.route('/reports/income-statement-by-product-line')
@login_required
def income_statement_by_product_line():
    from app.reports.income_statement_by_product_line import generate_income_statement_by_product_line
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    data = generate_income_statement_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id, reporting_basis=rb)
    return render_template('reports/income_statement_by_product_line.html',
                           data=data, as_of=as_of, mtd_start=mtd_start, ytd_start=ytd_start,
                           basis_summary=data.get('basis_summary'),
                           gaap_net_income=_gaap_net_income(rb, mtd_start, ytd_start, as_of, branch_id))


@reports_bp.route('/reports/income-statement-by-product-line/print')
@login_required
def income_statement_by_product_line_print():
    from app.reports.income_statement_by_product_line import generate_income_statement_by_product_line
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    data = generate_income_statement_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id, reporting_basis=rb)
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/income_statement_by_product_line_print.html',
                           data=data, as_of=as_of, company=company, branch_name=branch_name)


@reports_bp.route('/reports/income-statement-by-product-line/export/excel')
@login_required
def income_statement_by_product_line_export_excel():
    from app.reports.income_statement_by_product_line import generate_income_statement_by_product_line
    from app.utils.export import export_to_excel
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    data = generate_income_statement_by_product_line(as_of, mtd_start, ytd_start, branch_id=branch_id, reporting_basis=rb)
    col_keys = [c['category_id'] for c in data['columns']]
    col_headers = [c['name'] for c in data['columns']]
    rows = []
    for period_key, period_label in (('mtd', as_of.strftime('%b %Y')), ('ytd', f'YTD {as_of.year}')):
        for r in data[period_key]['rows']:
            row = {'period': period_label, 'caption': r['label']}
            for ck in col_keys:
                row[str(ck)] = r['by_column'].get(ck, 0.0)
            rows.append(row)
    columns = ['period', 'caption'] + [str(ck) for ck in col_keys]
    headers = ['Period', 'Caption'] + col_headers
    filename = f'Income_Statement_by_Product_Line_{as_of.isoformat()}.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title='Income Statement by Product Line' + (f' - {OWNERS_NOTE}' if rb == OWNERS else ''))


@reports_bp.route('/reports/budget-variance')
@login_required
@full_access_required
def budget_variance():
    from app.reports.budget_variance import generate_budget_variance
    fiscal_year, month, branch_id = _budget_variance_params()
    data = generate_budget_variance(branch_id, fiscal_year, month)
    return render_template('reports/budget_variance.html', data=data)


@reports_bp.route('/reports/budget-variance/print')
@login_required
@full_access_required
def budget_variance_print():
    from app.reports.budget_variance import generate_budget_variance
    fiscal_year, month, branch_id = _budget_variance_params()
    data = generate_budget_variance(branch_id, fiscal_year, month)
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/budget_variance_print.html', data=data,
                           company=company, branch_name=branch_name)


@reports_bp.route('/reports/budget-variance/export/excel')
@login_required
@full_access_required
def budget_variance_export_excel():
    from app.reports.budget_variance import generate_budget_variance
    from app.utils.export import export_to_excel
    fiscal_year, month, branch_id = _budget_variance_params()
    data = generate_budget_variance(branch_id, fiscal_year, month)
    rows = []
    for r in data['rows']:
        if r['is_header']:
            continue
        rows.append({
            'code': r['account'].code, 'name': r['account'].name,
            'mtd_budget': r['mtd_budget'], 'mtd_actual': r['mtd_actual'],
            'mtd_variance': r['mtd_variance'],
            'mtd_variance_pct': r['mtd_variance_pct'] if r['mtd_variance_pct'] is not None else '',
            'ytd_budget': r['ytd_budget'], 'ytd_actual': r['ytd_actual'],
            'ytd_variance': r['ytd_variance'],
            'ytd_variance_pct': r['ytd_variance_pct'] if r['ytd_variance_pct'] is not None else '',
        })
    columns = ['code', 'name', 'mtd_budget', 'mtd_actual', 'mtd_variance', 'mtd_variance_pct',
               'ytd_budget', 'ytd_actual', 'ytd_variance', 'ytd_variance_pct']
    headers = ['Code', 'Account', 'MTD Budget', 'MTD Actual', 'MTD Variance', 'MTD Variance %',
               'YTD Budget', 'YTD Actual', 'YTD Variance', 'YTD Variance %']
    filename = f'Budget_Variance_{data["fiscal_year"]}_{data["month"]:02d}.xlsx'
    return export_to_excel(rows, columns, headers, filename, title='Budget-vs-Actual Variance')


def _wo_costing_params():
    """(status, date_from, date_to, branch_id) for the WO Costing & Variance report."""
    from datetime import date as _date
    status = request.args.get('status', 'completed')
    date_from = None
    date_to = None
    raw_from = request.args.get('date_from')
    raw_to = request.args.get('date_to')
    if raw_from:
        try:
            date_from = _date.fromisoformat(raw_from)
        except ValueError:
            date_from = None
    if raw_to:
        try:
            date_to = _date.fromisoformat(raw_to)
        except ValueError:
            date_to = None
    return status, date_from, date_to, session.get('selected_branch_id')


@reports_bp.route('/reports/work-order-costing-variance')
@login_required
@accountant_or_above_required
def work_order_costing_variance():
    from app.reports.work_order_costing import generate_work_order_costing_variance_report
    status, date_from, date_to, branch_id = _wo_costing_params()
    data = generate_work_order_costing_variance_report(
        branch_id, status=status, date_from=date_from, date_to=date_to)
    return render_template('reports/work_order_costing_variance.html', data=data, status=status)


@reports_bp.route('/reports/work-order-costing-variance/print')
@login_required
@accountant_or_above_required
def work_order_costing_variance_print():
    from app.reports.work_order_costing import generate_work_order_costing_variance_report
    status, date_from, date_to, branch_id = _wo_costing_params()
    data = generate_work_order_costing_variance_report(
        branch_id, status=status, date_from=date_from, date_to=date_to)
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/work_order_costing_variance_print.html', data=data,
                           status=status, company=company, branch_name=branch_name)


@reports_bp.route('/reports/work-order-costing-variance/export/excel')
@login_required
@accountant_or_above_required
def work_order_costing_variance_export_excel():
    from app.reports.work_order_costing import generate_work_order_costing_variance_report
    from app.utils.export import export_to_excel
    status, date_from, date_to, branch_id = _wo_costing_params()
    data = generate_work_order_costing_variance_report(
        branch_id, status=status, date_from=date_from, date_to=date_to)
    rows = []
    for r in data['rows']:
        # Hand export_to_excel the generator's Decimals/dates UNCHANGED -- its own
        # format_value() turns a Decimal into a numeric cell but sends a plain float
        # through str(), which writes a TEXT cell that only looks like a number.
        # Same passthrough shape as budget_variance_export_excel above. A None
        # becomes '' there too, so only variance_pct (a float already) needs a guard.
        rows.append({
            'wo_number': r['wo_number'],
            'product': r['product_name'],
            'qty_completed': r['qty_completed'],
            'material_cost': r['material_cost'], 'labor_cost': r['labor_cost'],
            'actual_total': r['actual_total'],
            'standard_baseline': r['standard_baseline'],
            'variance_amount': r['variance_amount'],
            'variance_pct': r['variance_pct'] if r['variance_pct'] is not None else '',
            'completion_date': r['completion_date'],
        })
    columns = ['wo_number', 'product', 'qty_completed', 'material_cost', 'labor_cost',
               'actual_total', 'standard_baseline', 'variance_amount', 'variance_pct',
               'completion_date']
    headers = ['WO #', 'Product', 'Qty Completed', 'Material Cost', 'Labor Cost', 'Actual Total',
               'Standard Cost', 'Variance', 'Variance %', 'Completed']
    filename = 'Work_Order_Costing_Variance.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title='Work Order Costing & Variance Report')


@reports_bp.route('/reports/balance-sheet')
@login_required
def balance_sheet():
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    bs = generate_balance_sheet(as_of_date, branch_id=branch_id, reporting_basis=rb)
    return render_template('reports/balance_sheet.html',
                           balance_sheet=bs, as_of_date=as_of_date,
                           basis_summary=bs.get('basis_summary'))


@reports_bp.route('/reports/balance-sheet/export/excel')
@login_required
def balance_sheet_export_excel():
    """Export Balance Sheet to a formatted Excel workbook."""
    from app.reports.statement_export import build_balance_sheet_xlsx
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    bs = generate_balance_sheet(as_of_date, branch_id=branch_id, reporting_basis=rb)
    company, branch_name = _bs_company_branch(branch_id)
    as_of_label = f'As of {as_of_date.strftime("%B %d, %Y")}'
    filename = f'Balance_Sheet_{as_of_date.isoformat()}.xlsx'
    return build_balance_sheet_xlsx(bs, as_of_label, company, branch_name, filename, basis_note=_export_note(rb))


@reports_bp.route('/reports/balance-sheet/print')
@login_required
def balance_sheet_print():
    from app.reports.statement_export import balance_sheet_lines
    as_of_date, branch_id = _tb_params()
    rb = _basis()
    bs = generate_balance_sheet(as_of_date, branch_id=branch_id, reporting_basis=rb)
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/balance_sheet_print.html',
                           lines=balance_sheet_lines(bs), as_of_date=as_of_date,
                           company=company, branch_name=branch_name,
                           basis_summary=bs.get('basis_summary'))


@reports_bp.route('/reports/cash-flow')
@login_required
def cash_flow():
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    data = merge_cf_two_column(
        generate_cash_flow(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb),
        generate_cash_flow(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb))
    return render_template('reports/cash_flow.html', cash_flow=data, as_of=as_of,
                           mtd_start=mtd_start, ytd_start=ytd_start,
                           basis_summary=_owners_summary(rb, ytd_start, as_of, branch_id,
                                                         exclude_closing=True))


@reports_bp.route('/reports/cash-flow/export/excel')
@login_required
def cash_flow_export_excel():
    """Export the two-column Statement of Cash Flows to a formatted Excel workbook."""
    from app.reports.statement_export import build_cash_flow_xlsx
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    cf = merge_cf_two_column(
        generate_cash_flow(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb),
        generate_cash_flow(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb))
    company, branch_name = _bs_company_branch(branch_id)
    as_of_label = f'As of {as_of.strftime("%B %d, %Y")}'
    filename = f'Cash_Flow_{as_of.isoformat()}.xlsx'
    return build_cash_flow_xlsx(cf, as_of_label, company, branch_name, filename, basis_note=_export_note(rb))


@reports_bp.route('/reports/cash-flow/print')
@login_required
def cash_flow_print():
    from app.reports.statement_export import cash_flow_lines
    as_of, mtd_start, ytd_start, branch_id = _stmt_params()
    rb = _basis()
    cf = merge_cf_two_column(
        generate_cash_flow(mtd_start, as_of, branch_id=branch_id, reporting_basis=rb),
        generate_cash_flow(ytd_start, as_of, branch_id=branch_id, reporting_basis=rb))
    company, branch_name = _bs_company_branch(branch_id)
    return render_template('reports/cash_flow_print.html',
                           lines=cash_flow_lines(cf), as_of=as_of,
                           company=company, branch_name=branch_name,
                           basis_summary=_owners_summary(rb, ytd_start, as_of, branch_id,
                                                         exclude_closing=True))


def _descendant_leaf_ids(account):
    """IDs of all postable leaf accounts under `account` (recursive).

    Returns [] when `account` is itself a leaf (no children) — the caller then
    falls back to the single-account ledger path.
    """
    leaves = []
    stack = list(account.children)
    while stack:
        node = stack.pop()
        kids = list(node.children)
        if kids:
            stack.extend(kids)
        else:
            leaves.append(node.id)
    return leaves


def _aggregated_ledger_response(account, leaf_ids, start_date, end_date, branch_id):
    """Combined ledger of a parent group's descendant leaves, signed by the
    parent's normal_balance (the group's net movement). Each line is tagged
    with the child account it came from."""
    from app import db
    from app.journal_entries.models import JournalEntry, JournalEntryLine
    from sqlalchemy import func
    from decimal import Decimal

    sign = 1 if (account.normal_balance or 'debit').lower() == 'debit' else -1

    opening_raw = db.session.query(
        func.coalesce(func.sum(JournalEntryLine.debit_amount - JournalEntryLine.credit_amount), 0)
    ).join(JournalEntry).filter(
        JournalEntry.status == 'posted',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date < start_date,
        JournalEntryLine.account_id.in_(leaf_ids),
    ).scalar()
    running = Decimal(str(opening_raw or '0'))
    opening = float(running) * sign

    rows = db.session.query(JournalEntryLine, JournalEntry, Account).join(
        JournalEntry, JournalEntryLine.entry_id == JournalEntry.id
    ).join(Account, Account.id == JournalEntryLine.account_id).filter(
        JournalEntry.status == 'posted',
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= start_date,
        JournalEntry.entry_date <= end_date,
        JournalEntryLine.account_id.in_(leaf_ids),
    ).order_by(
        JournalEntry.entry_date, JournalEntry.entry_number, JournalEntryLine.line_number
    ).all()

    lines = []
    for line, entry, acct in rows:
        running += (line.debit_amount - line.credit_amount)
        source = entry.display_number or entry.reference or entry.entry_number or ''
        lines.append({
            'date': entry.entry_date.isoformat() if hasattr(entry.entry_date, 'isoformat') else str(entry.entry_date),
            'source': source,
            'particulars': line.description or entry.description or '',
            'account': {'code': acct.code, 'name': acct.name},
            'debit': float(line.debit_amount),
            'credit': float(line.credit_amount),
            'balance': float(running) * sign,
        })

    return jsonify({
        'account': {'code': account.code, 'name': account.name},
        'aggregated': True,
        'lines': lines,
        'opening': opening,
        'closing': float(running) * sign,
    })


@reports_bp.route('/reports/account-ledger')
@login_required
def account_ledger_json():
    """JSON endpoint: per-account ledger for a date range (FS drill-down).

    Deliberately GAAP-only: this is the Chart-of-Accounts drill-down, not one of the seven
    basis-aware reports, so it never reads ?basis and always shows the books as posted.

    GET /reports/account-ledger?account_id=<id>&start=<YYYY-MM-DD>&end=<YYYY-MM-DD>

    Returns:
        {
            'account': {'code': str, 'name': str},
            'lines': [{'date', 'source', 'particulars', 'debit', 'credit', 'balance'}],
            'opening': float,   # signed by normal_balance
            'closing': float,
        }
    Opening/closing are signed by the account's normal_balance:
        debit-normal  → debit − credit (positive = debit balance)
        credit-normal → credit − debit (positive = credit balance)
    """
    account_id = request.args.get('account_id', type=int)
    start_str = request.args.get('start', '')
    end_str = request.args.get('end', '')

    try:
        start_date = date.fromisoformat(start_str)
    except (ValueError, TypeError):
        start_date = date(date.today().year, 1, 1)

    try:
        end_date = date.fromisoformat(end_str)
    except (ValueError, TypeError):
        end_date = date.today()

    if not account_id:
        return jsonify({'error': 'account_id is required'}), 400

    account = db.session.get(Account, account_id)
    if account is None:
        return jsonify({'error': 'Account not found'}), 404

    branch_id = session.get('selected_branch_id')

    # Parent (group) accounts have no postings of their own — aggregate the
    # ledgers of all postable descendant leaves into one combined ledger.
    leaf_ids = _descendant_leaf_ids(account)
    if leaf_ids:
        return _aggregated_ledger_response(account, leaf_ids, start_date, end_date, branch_id)

    # Reuse generate_general_ledger for the single-account ledger.
    # When branch_id is None the helper filters branch_id == None (no-branch JEs).
    # Mirror the GL report's behaviour: pass branch_id from session unchanged.
    from app.reports.financial import generate_general_ledger
    ledger = generate_general_ledger(start_date, end_date, branch_id, account_id=account_id)

    # generate_general_ledger stores opening/running in raw debit-positive form.
    # Apply normal_balance sign convention so callers get a meaningful balance sign.
    normal_balance = (account.normal_balance or 'debit').lower()
    sign = 1 if normal_balance == 'debit' else -1

    acct_data = ledger['accounts'][0] if ledger['accounts'] else None
    if acct_data is None:
        # No activity at all for this account in this period.
        return jsonify({
            'account': {'code': account.code, 'name': account.name},
            'aggregated': False,
            'lines': [],
            'opening': 0.0,
            'closing': 0.0,
        })

    opening = float(acct_data['opening_balance']) * sign

    lines = []
    for gl_line in acct_data['lines']:
        # Derive source label: use display_number (JV/reversal) or reference (auto-posted docs)
        source = gl_line.get('display_number') or gl_line.get('reference') or gl_line.get('entry_number', '')
        lines.append({
            'date': gl_line['entry_date'].isoformat() if hasattr(gl_line['entry_date'], 'isoformat') else str(gl_line['entry_date']),
            'source': source,
            'particulars': gl_line.get('description', ''),
            'debit': gl_line['debit'],
            'credit': gl_line['credit'],
            'balance': float(gl_line['running_balance']) * sign,
        })

    closing = float(acct_data['closing_balance']) * sign

    return jsonify({
        'account': {'code': account.code, 'name': account.name},
        'aggregated': False,
        'lines': lines,
        'opening': opening,
        'closing': closing,
    })


@reports_bp.route('/reports/ap-aging/export/excel')
@login_required
def ap_aging_export_excel():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    current_branch_id = session.get('selected_branch_id')
    vendors_list, grand_totals = _build_ap_aging_data(as_of_date, current_branch_id)
    rows = [
        {
            'name': v['name'],
            'current': v['current'],
            '1-30': v['1-30'],
            '31-60': v['31-60'],
            '61-90': v['61-90'],
            '90+': v['90+'],
            'total': v['total'],
        }
        for v in vendors_list
    ]
    rows.append({
        'name': 'GRAND TOTAL',
        'current': grand_totals['current'],
        '1-30': grand_totals['1-30'],
        '31-60': grand_totals['31-60'],
        '61-90': grand_totals['61-90'],
        '90+': grand_totals['90+'],
        'total': grand_totals['total'],
    })
    columns = ['name', 'current', '1-30', '31-60', '61-90', '90+', 'total']
    headers = ['Vendor', 'Current', '1-30', '31-60', '61-90', '90+', 'Total']
    return export_to_excel(rows, columns, headers,
                           filename=f'ap_aging_{as_of_date.isoformat()}.xlsx',
                           title=f'AP Aging as of {as_of_date}')


@reports_bp.route('/reports/ap-aging/export/csv')
@login_required
def ap_aging_export_csv():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    current_branch_id = session.get('selected_branch_id')
    vendors_list, grand_totals = _build_ap_aging_data(as_of_date, current_branch_id)
    rows = [
        {
            'name': v['name'],
            'current': v['current'],
            '1-30': v['1-30'],
            '31-60': v['31-60'],
            '61-90': v['61-90'],
            '90+': v['90+'],
            'total': v['total'],
        }
        for v in vendors_list
    ]
    rows.append({
        'name': 'GRAND TOTAL',
        'current': grand_totals['current'],
        '1-30': grand_totals['1-30'],
        '31-60': grand_totals['31-60'],
        '61-90': grand_totals['61-90'],
        '90+': grand_totals['90+'],
        'total': grand_totals['total'],
    })
    columns = ['name', 'current', '1-30', '31-60', '61-90', '90+', 'total']
    headers = ['Vendor', 'Current', '1-30', '31-60', '61-90', '90+', 'Total']
    return export_to_csv(rows, columns, headers,
                         filename=f'ap_aging_{as_of_date.isoformat()}.csv')


@reports_bp.route('/reports/ar-aging/export/excel')
@login_required
def ar_aging_export_excel():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    current_branch_id = session.get('selected_branch_id')
    customers_list, grand_totals = _build_ar_aging_data(as_of_date, [current_branch_id])
    rows = [
        {
            'name': c['name'],
            'current': c['current'],
            '1-30': c['1-30'],
            '31-60': c['31-60'],
            '61-90': c['61-90'],
            '90+': c['90+'],
            'total': c['total'],
        }
        for c in customers_list
    ]
    rows.append({
        'name': 'GRAND TOTAL',
        'current': grand_totals['current'],
        '1-30': grand_totals['1-30'],
        '31-60': grand_totals['31-60'],
        '61-90': grand_totals['61-90'],
        '90+': grand_totals['90+'],
        'total': grand_totals['total'],
    })
    columns = ['name', 'current', '1-30', '31-60', '61-90', '90+', 'total']
    headers = ['Customer', 'Current', '1-30', '31-60', '61-90', '90+', 'Total']
    return export_to_excel(rows, columns, headers,
                           filename=f'ar_aging_{as_of_date.isoformat()}.xlsx',
                           title=f'AR Aging as of {as_of_date}')


@reports_bp.route('/reports/ar-aging/export/csv')
@login_required
def ar_aging_export_csv():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    current_branch_id = session.get('selected_branch_id')
    customers_list, grand_totals = _build_ar_aging_data(as_of_date, [current_branch_id])
    rows = [
        {
            'name': c['name'],
            'current': c['current'],
            '1-30': c['1-30'],
            '31-60': c['31-60'],
            '61-90': c['61-90'],
            '90+': c['90+'],
            'total': c['total'],
        }
        for c in customers_list
    ]
    rows.append({
        'name': 'GRAND TOTAL',
        'current': grand_totals['current'],
        '1-30': grand_totals['1-30'],
        '31-60': grand_totals['31-60'],
        '61-90': grand_totals['61-90'],
        '90+': grand_totals['90+'],
        'total': grand_totals['total'],
    })
    columns = ['name', 'current', '1-30', '31-60', '61-90', '90+', 'total']
    headers = ['Customer', 'Current', '1-30', '31-60', '61-90', '90+', 'Total']
    return export_to_csv(rows, columns, headers,
                         filename=f'ar_aging_{as_of_date.isoformat()}.csv')


def _combined_ar_export_rows(as_of_date):
    """Invoice-level rows for the combined AR aging exports, plus a total row.

    Invoice-level rather than the per-branch export's customer summary, because
    the Branch column belongs to an invoice. Non-viewable rows are included:
    the figures are already visible on screen, and dropping them would make the
    export's total disagree with the page. branch_ids=None (no branch filter,
    see _build_ar_aging_data) so a dangling branch_id is still exported.
    """
    customers_list, grand_totals = _build_ar_aging_data(
        as_of_date, None, include_branch=True)
    rows = []
    for c in customers_list:
        for inv in c['invoices']:
            rows.append({
                'customer': c['name'],
                'branch': inv['branch_code'],
                'invoice_number': inv['invoice_number'],
                'invoice_date': inv['invoice_date'].isoformat() if inv['invoice_date'] else '',
                'due_date': inv['due_date'].isoformat() if inv['due_date'] else '',
                'days_overdue': inv['days_overdue'],
                'bucket': inv['bucket'],
                'balance_due': inv['balance_due'],
            })
    rows.append({
        'customer': 'GRAND TOTAL', 'branch': '', 'invoice_number': '',
        'invoice_date': '', 'due_date': '', 'days_overdue': '', 'bucket': '',
        'balance_due': grand_totals['total'],
    })
    columns = ['customer', 'branch', 'invoice_number', 'invoice_date',
               'due_date', 'days_overdue', 'bucket', 'balance_due']
    headers = ['Customer', 'Branch', 'Invoice #', 'Invoice Date', 'Due Date',
               'Days Overdue', 'Aging', 'Balance']
    return rows, columns, headers


@reports_bp.route('/reports/ar-aging-combined/export/excel')
@login_required
def ar_aging_combined_export_excel():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    rows, columns, headers = _combined_ar_export_rows(as_of_date)
    return export_to_excel(rows, columns, headers,
                           filename=f'ar_aging_all_branches_{as_of_date.isoformat()}.xlsx',
                           title=f'AR Aging (All Branches) as of {as_of_date}')


@reports_bp.route('/reports/ar-aging-combined/export/csv')
@login_required
def ar_aging_combined_export_csv():
    as_of_str = request.args.get('as_of', date.today().isoformat())
    try:
        as_of_date = date.fromisoformat(as_of_str)
    except ValueError:
        as_of_date = date.today()
    rows, columns, headers = _combined_ar_export_rows(as_of_date)
    return export_to_csv(rows, columns, headers,
                         filename=f'ar_aging_all_branches_{as_of_date.isoformat()}.csv')


# ============================================================================
# BOOKS OF ACCOUNTS — General Journal
# ============================================================================

def _general_journal_entries(branch_id, period):
    """Voucher-type journal entries for the given branch and period, ordered by date+id."""
    return JournalEntry.query.filter(
        JournalEntry.entry_type.in_(VOUCHER_ENTRY_TYPES),
        JournalEntry.branch_id == branch_id,
        JournalEntry.entry_date >= period['date_from'],
        JournalEntry.entry_date <= period['date_to'],
    ).order_by(JournalEntry.entry_date, JournalEntry.id).all()


def _gj_remapped(rb, branch_id, period):
    """{entry_id: [LedgerLine]} for the owners' basis, or None for GAAP."""
    if rb != OWNERS:
        return None
    from app.reports.ledger import ledger_lines
    remapped = {}
    for ln in ledger_lines(period['date_from'], period['date_to'], branch_id, reporting_basis=rb):
        remapped.setdefault(ln.entry_id, []).append(ln)
    return remapped


@reports_bp.route('/reports/general-journal')
@login_required
def general_journal():
    """General Journal screen view — voucher entries only."""
    branch_id = session.get('selected_branch_id')
    if not branch_id:
        flash('Please select a branch to view the General Journal.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    period = resolve_period(request.args, ph_now().date())
    rb = _basis()
    remapped = _gj_remapped(rb, branch_id, period)
    gj = build_general_journal(_general_journal_entries(branch_id, period), remapped=remapped)
    return render_template('reports/general_journal.html', gj=gj, period=period,
                           basis_summary=_owners_summary(rb, period['date_from'],
                                                         period['date_to'], branch_id))


@reports_bp.route('/reports/general-journal/print')
@login_required
def general_journal_print():
    """General Journal printable view."""
    branch_id = session.get('selected_branch_id')
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    period = resolve_period(request.args, ph_now().date())
    rb = _basis()
    remapped = _gj_remapped(rb, branch_id, period)
    gj = build_general_journal(_general_journal_entries(branch_id, period), remapped=remapped)
    return render_template('reports/general_journal_print.html', gj=gj, period=period,
                           company=get_company_identity(), printed_at=ph_now(),
                           basis_summary=_owners_summary(rb, period['date_from'],
                                                         period['date_to'], branch_id))


@reports_bp.route('/reports/general-journal/export')
@login_required
def general_journal_export():
    """General Journal Excel export."""
    from flask import send_file
    from app.branches.models import Branch
    branch_id = session.get('selected_branch_id')
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    period = resolve_period(request.args, ph_now().date())
    rb = _basis()
    remapped = _gj_remapped(rb, branch_id, period)
    gj = build_general_journal(_general_journal_entries(branch_id, period), remapped=remapped)
    branch = db.session.get(Branch, branch_id)
    branch_name = branch.name if branch else None
    period_label = period['label'] + (f' - {OWNERS_NOTE} {NOT_BOOK_OF_RECORD}' if rb == OWNERS else '')
    bio = build_general_journal_xlsx(gj, period_label, get_company_identity(),
                                     branch_name, 'General_Journal.xlsx')
    return send_file(bio, as_attachment=True, download_name='General_Journal.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ============================================================================
# BOOKS OF ACCOUNTS — Hub
# ============================================================================

@reports_bp.route('/reports/books-of-accounts')
@login_required
@accountant_or_admin_required
def books_of_accounts():
    """Hub page listing all six BIR books of accounts with per-book View links."""
    year = ph_now().year
    date_from = request.args.get('date_from', f'{year}-01-01')
    date_to = request.args.get('date_to', f'{year}-12-31')
    return render_template('reports/books_of_accounts.html',
                           books=BOOKS, date_from=date_from, date_to=date_to)


@reports_bp.route('/reports/books-of-accounts/print-all')
@login_required
@accountant_or_admin_required
def books_print_all():
    """Render all six BIR books stacked in a single print-ready page."""
    from app.reports.books_data import collect_books
    branch_id = session.get('selected_branch_id')
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))
    bundle = collect_books(branch_id, request.args)
    # Build ordered list so the template can iterate with loop.first
    books = [{'title': m['title'], **bundle['books'][m['key']]} for m in BOOKS]
    return render_template(
        'reports/books_print_all.html',
        company=get_company_identity(),
        period=bundle['period'],
        books=books,
        printed_at=ph_now(),
    )


@reports_bp.route('/reports/books-of-accounts/export-all')
@login_required
@accountant_or_admin_required
def books_export_all():
    """One openpyxl workbook with one sheet per BIR book."""
    from io import BytesIO
    from flask import send_file
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    from app.reports.books_data import collect_books
    from app.utils.bir_books import write_bir_book_header

    branch_id = session.get('selected_branch_id')
    if not branch_id:
        flash('Please select a branch.', 'warning')
        return redirect(url_for('users.select_branch', next=request.url))

    bundle = collect_books(branch_id, request.args)
    company = get_company_identity()
    period_label = bundle['period']['label']
    NUM = '#,##0.00;(#,##0.00)'

    wb = Workbook()
    wb.remove(wb.active)  # remove default empty sheet

    for meta in BOOKS:
        ws = wb.create_sheet(meta['sheet'])
        book = bundle['books'][meta['key']]
        write_bir_book_header(ws, company, meta['title'].upper(), period_label)

        if book['kind'] == 'gj':
            gj = book['data']
            ws.append(['Date', 'Particulars', 'Ref', 'Debit', 'Credit'])
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
            _write_gj_rows(ws, gj)
            for col_letter in ('D', 'E'):
                for cell in ws[col_letter]:
                    cell.number_format = NUM

        elif book['kind'] == 'columnar':
            m = book['data']
            header = ['Date', 'Ref', 'Particulars'] + [col['name'] for col in m['columns']]
            ws.append(header)
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
            for r in m['rows']:
                if r.get('is_voided') and r.get('entry') is None:
                    # Voided row — emit a [VOIDED] marker row mirroring the print
                    # template's col-row-voided rendering: date from the source
                    # document, "[VOIDED]" in the Ref column, doc number in
                    # Particulars, blank/zero amounts.  Sales Journal rows carry
                    # key 'invoice'; Purchase Journal rows carry key 'ap'; Cash
                    # Receipts Book rows 'crv'; Cash Disbursements Book rows 'cdv'.
                    inv = r.get('invoice')
                    ap = r.get('ap')
                    crv = r.get('crv')
                    cdv = r.get('cdv')
                    if inv:
                        date_str = inv.invoice_date.strftime('%m/%d/%Y') if inv.invoice_date else ''
                        particulars = inv.invoice_number or ''
                    elif ap:
                        date_str = ap.ap_date.strftime('%m/%d/%Y') if ap.ap_date else ''
                        particulars = ap.ap_number or ''
                    elif crv:
                        date_str = crv.crv_date.strftime('%m/%d/%Y') if crv.crv_date else ''
                        particulars = crv.crv_number or ''
                    elif cdv:
                        date_str = cdv.cdv_date.strftime('%m/%d/%Y') if cdv.cdv_date else ''
                        particulars = cdv.cdv_number or ''
                    else:
                        date_str = ''
                        particulars = ''
                    ws.append([date_str, '[VOIDED]', particulars] + [None] * len(m['columns']))
                    continue
                if r.get('is_cancelled'):
                    # Cancelled rows: JE exists; reference is the document number.
                    e = r['entry']
                    date_str = e.entry_date.strftime('%m/%d/%Y') if e.entry_date else ''
                    ws.append([date_str, '[CANCELLED]', e.reference or '']
                              + [None] * len(m['columns']))
                    continue
                e = r['entry']
                ws.append(
                    [e.entry_date.strftime('%m/%d/%Y'), e.display_number, e.description or ''] +
                    [float(r['cells'].get(col['account_id'], 0) or 0) for col in m['columns']]
                )
            totals_row = ['', '', 'TOTAL'] + [
                float(m['totals'].get(col['account_id'], 0) or 0)
                for col in m['columns']
            ]
            ws.append(totals_row)
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
            # Apply number format to amount columns (D onward)
            for col_idx in range(4, 4 + len(m['columns'])):
                col_letter = get_column_letter(col_idx)
                for cell in ws[col_letter]:
                    cell.number_format = NUM

        else:  # 'gl' — pointer row; full detail is available via the standalone GL export
            ws.append(['See the General Ledger report for full per-account detail.'])
            ws.cell(ws.max_row, 1).font = Font(italic=True)

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return send_file(
        bio,
        as_attachment=True,
        download_name='Books_of_Accounts.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


def _stock_ledger_movements(product_id, branch_id=None):
    """(products, movements) -- shared query for the screen/print/export
    variants of the Stock Ledger report. Read-only, branch-scoped.

    branch_id is an OPTIONAL filter narrowing to a single branch; it must
    itself be one of the user's accessible branches (fails closed -- an
    inaccessible/bogus branch_id is silently ignored, falling back to the
    full accessible set, same "no data leak, no 500" shape as the rest of
    this report's branch-scoping)."""
    from app.stock_adjustments.models import StockMovement
    from app.products.models import Product
    from app.users.utils import get_accessible_branches
    accessible_branches = get_accessible_branches(current_user)
    branch_ids = [b.id for b in accessible_branches]
    if branch_id is not None and branch_id in branch_ids:
        branch_ids = [branch_id]
    products = Product.query.filter_by(is_active=True, track_inventory=True).order_by(Product.name).all()
    movements = []
    if product_id and branch_ids:
        movements = (StockMovement.query
                     .filter(StockMovement.product_id == product_id,
                             StockMovement.branch_id.in_(branch_ids))
                     .order_by(StockMovement.id).all())
    return products, movements


@reports_bp.route('/reports/stock-ledger')
@login_required
def stock_ledger():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.users.utils import get_accessible_branches
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, movements = _stock_ledger_movements(product_id, branch_id)
    return render_template('reports/stock_ledger.html', products=products,
                           product_id=product_id, branch_id=branch_id,
                           branches=get_accessible_branches(current_user), movements=movements)


@reports_bp.route('/reports/stock-ledger/print')
@login_required
def stock_ledger_print():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, movements = _stock_ledger_movements(product_id, branch_id)
    product = next((p for p in products if p.id == product_id), None)
    company, branch_name = _bs_company_branch(None)
    return render_template('reports/stock_ledger_print.html', product=product,
                           movements=movements, company=company, branch_name=branch_name)


@reports_bp.route('/reports/stock-ledger/export/excel')
@login_required
def stock_ledger_export_excel():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, movements = _stock_ledger_movements(product_id, branch_id)
    product = next((p for p in products if p.id == product_id), None)
    rows = [{
        'date': m.created_at.strftime('%Y-%m-%d %H:%M') if m.created_at else '',
        'movement_type': m.movement_type,
        'quantity': m.quantity,
        'unit_cost': m.unit_cost,
        'balance_qty_after': m.balance_qty_after,
        'balance_avg_cost_after': m.balance_avg_cost_after,
        'balance_value_after': m.balance_value_after,
    } for m in movements]
    columns = ['date', 'movement_type', 'quantity', 'unit_cost',
               'balance_qty_after', 'balance_avg_cost_after', 'balance_value_after']
    headers = ['Date', 'Movement Type', 'Qty', 'Unit Cost',
               'Balance Qty', 'Balance Avg Cost', 'Balance Value']
    filename = f"Stock_Ledger_{_file_part(product.name) if product else 'export'}.xlsx"
    return export_to_excel(rows, columns, headers, filename,
                           title=f"Stock Ledger — {product.name}" if product else 'Stock Ledger')


def _fifo_layers(product_id, branch_id=None):
    """(products, layers) -- shared query for the screen/export variants of
    the FIFO Layers on Hand report. products is filtered to FIFO-costed
    tracked products only."""
    from app.stock_adjustments.models import StockCostLayer
    from app.products.models import Product
    from app.users.utils import get_accessible_branches
    accessible_branches = get_accessible_branches(current_user)
    branch_ids = [b.id for b in accessible_branches]
    if branch_id is not None and branch_id in branch_ids:
        branch_ids = [branch_id]
    products = Product.query.filter_by(is_active=True, track_inventory=True,
                                       costing_method='fifo').order_by(Product.name).all()
    layers = []
    if product_id and branch_ids:
        layers = (StockCostLayer.query
                 .filter(StockCostLayer.product_id == product_id,
                         StockCostLayer.branch_id.in_(branch_ids))
                 .order_by(StockCostLayer.received_at, StockCostLayer.id).all())
    return products, layers


@reports_bp.route('/reports/fifo-layers')
@login_required
def fifo_layers():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.users.utils import get_accessible_branches
    from app.utils import ph_now
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, layers = _fifo_layers(product_id, branch_id)
    return render_template('reports/fifo_layers.html', products=products,
                           product_id=product_id, branch_id=branch_id,
                           branches=get_accessible_branches(current_user), layers=layers,
                           today=ph_now().date())


@reports_bp.route('/reports/fifo-layers/export/excel')
@login_required
def fifo_layers_export_excel():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.utils.export import export_to_excel
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, layers = _fifo_layers(product_id, branch_id)
    product = next((p for p in products if p.id == product_id), None)
    rows = [{
        'received_at': ('Opening' if l.received_at and l.received_at.year == 1
                        else (l.received_at.strftime('%Y-%m-%d') if l.received_at else '')),
        'original_qty': l.original_qty,
        'remaining_qty': l.remaining_qty,
        'unit_cost': l.unit_cost,
        'value': (l.remaining_qty * l.unit_cost),
    } for l in layers]
    columns = ['received_at', 'original_qty', 'remaining_qty', 'unit_cost', 'value']
    headers = ['Received', 'Original Qty', 'Remaining Qty', 'Unit Cost', 'Value']
    filename = f'FIFO_Layers_{_file_part(product.name) if product else "all"}.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title=f'FIFO Layers — {product.name}' if product else 'FIFO Layers')


def _specific_id_lots(product_id, branch_id=None):
    """(products, lots) -- shared query for the screen/export variants of
    the Specific-ID Lots on Hand report. products is filtered to
    specific-identification-costed tracked products only."""
    from app.stock_adjustments.models import StockLot
    from app.products.models import Product
    from app.users.utils import get_accessible_branches
    accessible_branches = get_accessible_branches(current_user)
    branch_ids = [b.id for b in accessible_branches]
    if branch_id is not None and branch_id in branch_ids:
        branch_ids = [branch_id]
    products = Product.query.filter_by(is_active=True, track_inventory=True,
                                       costing_method='specific_identification').order_by(Product.name).all()
    lots = []
    if product_id and branch_ids:
        lots = (StockLot.query
               .filter(StockLot.product_id == product_id,
                       StockLot.branch_id.in_(branch_ids))
               .order_by(StockLot.received_at, StockLot.id).all())
    return products, lots


@reports_bp.route('/reports/specific-id-lots')
@login_required
def specific_id_lots():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.users.utils import get_accessible_branches
    from app.utils import ph_now
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, lots = _specific_id_lots(product_id, branch_id)
    return render_template('reports/specific_id_lots.html', products=products,
                           product_id=product_id, branch_id=branch_id,
                           branches=get_accessible_branches(current_user), lots=lots,
                           today=ph_now().date())


@reports_bp.route('/reports/specific-id-lots/export/excel')
@login_required
def specific_id_lots_export_excel():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.utils.export import export_to_excel
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    products, lots = _specific_id_lots(product_id, branch_id)
    product = next((p for p in products if p.id == product_id), None)
    rows = [{
        'reference': (l.lot_reference or l.received_at.strftime('%Y-%m-%d')),
        'received_at': l.received_at.strftime('%Y-%m-%d') if l.received_at else '',
        'remaining_qty': l.remaining_qty, 'unit_cost': l.unit_cost,
        'value': (l.remaining_qty * l.unit_cost),
    } for l in lots]
    columns = ['reference', 'received_at', 'remaining_qty', 'unit_cost', 'value']
    headers = ['Reference', 'Received', 'Remaining Qty', 'Unit Cost', 'Value']
    filename = f'Specific_ID_Lots_{_file_part(product.name) if product else "all"}.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title=f'Specific-ID Lots on Hand — {product.name}' if product else 'Specific-ID Lots on Hand')


def _lifo_products():
    """LIFO-costed, active, tracked products -- shared across all three routes below."""
    from app.products.models import Product
    return Product.query.filter_by(is_active=True, track_inventory=True,
                                   costing_method='lifo').order_by(Product.name).all()


def _lifo_single_branch_id(branch_id):
    """Resolve to exactly one accessible branch id, or None if the caller must
    pick one explicitly. A LIFO stack is inherently per-branch (Task 1/2's
    replay walks one product/branch's own StockMovement history) -- unlike
    FIFO's aggregate SQL query (a plain WHERE branch_id IN (...) over a
    persisted layer table), there is no safe way to silently combine multiple
    branches' stacks into one "All Branches" result, so an ambiguous request
    (2+ accessible branches, none chosen) returns None rather than guessing."""
    from app.users.utils import get_accessible_branches
    accessible_branches = get_accessible_branches(current_user)
    branch_ids = [b.id for b in accessible_branches]
    if branch_id is not None and branch_id in branch_ids:
        return branch_id
    if len(branch_ids) == 1:
        return branch_ids[0]
    return None


@reports_bp.route('/reports/lifo-valuation')
@login_required
def lifo_valuation():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.stock_adjustments.lifo_shadow import current_lifo_valuation
    from app.users.utils import get_accessible_branches
    from app.utils import ph_now
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    today = ph_now().date()
    as_of = today
    raw_as_of = request.args.get('as_of')
    if raw_as_of:
        try:
            as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            as_of = today
    products = _lifo_products()
    single_branch_id = _lifo_single_branch_id(branch_id)
    layers = []
    if product_id and single_branch_id:
        layers = current_lifo_valuation(product_id, single_branch_id, as_of_date=as_of)
    return render_template('reports/lifo_valuation.html', products=products,
                           product_id=product_id, branch_id=branch_id,
                           branches=get_accessible_branches(current_user), layers=layers,
                           cogs_lines=None, start_date=None, end_date=None,
                           as_of=as_of, today=today, resolved_branch_id=single_branch_id,
                           branch_ambiguous=(product_id and not single_branch_id))


@reports_bp.route('/reports/lifo-valuation/cogs')
@login_required
def lifo_valuation_cogs():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.stock_adjustments.lifo_shadow import lifo_cogs_for_range
    from app.users.utils import get_accessible_branches
    from app.utils import ph_now
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)

    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, ''))
        except (ValueError, TypeError):
            return fallback

    today = ph_now().date()
    start_date = _parse('start_date', date(today.year, today.month, 1))
    end_date = _parse('end_date', today)
    products = _lifo_products()
    single_branch_id = _lifo_single_branch_id(branch_id)
    cogs_lines = []
    if product_id and single_branch_id:
        cogs_lines = lifo_cogs_for_range(product_id, single_branch_id, start_date, end_date)
    return render_template('reports/lifo_valuation.html', products=products,
                           product_id=product_id, branch_id=branch_id,
                           branches=get_accessible_branches(current_user), layers=None,
                           cogs_lines=cogs_lines, start_date=start_date, end_date=end_date,
                           as_of=None, today=today, resolved_branch_id=single_branch_id,
                           branch_ambiguous=(product_id and not single_branch_id))


@reports_bp.route('/reports/lifo-valuation/export/excel')
@login_required
def lifo_valuation_export_excel():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.stock_adjustments.lifo_shadow import current_lifo_valuation
    from app.utils.export import export_to_excel
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)
    as_of = None
    raw_as_of = request.args.get('as_of')
    if raw_as_of:
        try:
            as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            as_of = None
    products = _lifo_products()
    single_branch_id = _lifo_single_branch_id(branch_id)
    product = next((p for p in products if p.id == product_id), None)
    layers = (current_lifo_valuation(product_id, single_branch_id, as_of_date=as_of)
              if product_id and single_branch_id else [])
    rows = [{
        'received_at': l.received_at.strftime('%Y-%m-%d') if l.received_at else '',
        'qty': l.qty, 'unit_cost': l.unit_cost, 'value': (l.qty * l.unit_cost),
    } for l in layers]
    columns = ['received_at', 'qty', 'unit_cost', 'value']
    headers = ['Received', 'Qty', 'Unit Cost', 'Value']
    filename = f'LIFO_Valuation_{_file_part(product.name) if product else "all"}.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title=f'LIFO Valuation (Internal) — {product.name}' if product else 'LIFO Valuation (Internal)')


@reports_bp.route('/reports/lifo-valuation/cogs/export/excel')
@login_required
def lifo_valuation_cogs_export_excel():
    from app.users.module_access import module_enabled
    if not module_enabled('stock_adjustments'):
        flash('The Stock Adjustments module is not enabled.', 'error')
        return redirect(url_for('dashboard.index'))
    from app.stock_adjustments.lifo_shadow import lifo_cogs_for_range
    from app.utils.export import export_to_excel
    product_id = request.args.get('product_id', type=int)
    branch_id = request.args.get('branch_id', type=int)

    def _parse(param, fallback):
        try:
            return date.fromisoformat(request.args.get(param, ''))
        except (ValueError, TypeError):
            return fallback

    today = ph_now().date()
    start_date = _parse('start_date', date(today.year, today.month, 1))
    end_date = _parse('end_date', today)
    products = _lifo_products()
    single_branch_id = _lifo_single_branch_id(branch_id)
    product = next((p for p in products if p.id == product_id), None)
    lines = lifo_cogs_for_range(product_id, single_branch_id, start_date, end_date) if product_id and single_branch_id else []
    rows = [{
        'date': l.date.strftime('%Y-%m-%d') if l.date else '', 'qty': l.quantity,
        'lifo_unit_cost': l.lifo_unit_cost, 'lifo_cost': l.lifo_cost,
        'actual_unit_cost': l.actual_unit_cost, 'actual_cost': l.actual_cost, 'variance': l.variance,
    } for l in lines]
    columns = ['date', 'qty', 'lifo_unit_cost', 'lifo_cost', 'actual_unit_cost', 'actual_cost', 'variance']
    headers = ['Date', 'Qty', 'LIFO Unit Cost', 'LIFO Cost', 'Actual Unit Cost', 'Actual Cost', 'Variance']
    filename = f'LIFO_vs_Actual_COGS_{_file_part(product.name) if product else "all"}.xlsx'
    return export_to_excel(rows, columns, headers, filename,
                           title=f'LIFO vs Actual COGS — {product.name}' if product else 'LIFO vs Actual COGS')


# --- R-07 P5: Production Run Cost of Production Report -------------------------
# Process costing's three-schedule statement for one CLOSED period. Deliberately
# NOT a mirror of D5's Work Order LIST: a Work Order is a job, a Production Run is
# a period, and the domain's deliverable here is a statement. Route trio, auth and
# branch scoping DO mirror D5.

def _run_cost_report_or_redirect(run_id):
    """(data, None) or (None, redirect). Keeps the guard in one place across all
    three routes -- a report that refused on screen but rendered on /print would be
    the worst of both."""
    from app.reports.production_run_costing import generate_production_run_cost_report
    branch_id = session.get('selected_branch_id')
    try:
        return generate_production_run_cost_report(run_id, branch_id), None
    except ValueError as exc:
        flash(str(exc), 'error')
        return None, redirect(url_for('production_runs.list'))


@reports_bp.route('/reports/production-run-cost/<int:run_id>')
@login_required
@accountant_or_above_required
def production_run_cost(run_id):
    data, bail = _run_cost_report_or_redirect(run_id)
    if bail:
        return bail
    return render_template('reports/production_run_cost.html', data=data)


@reports_bp.route('/reports/production-run-cost/<int:run_id>/print')
@login_required
@accountant_or_above_required
def production_run_cost_print(run_id):
    data, bail = _run_cost_report_or_redirect(run_id)
    if bail:
        return bail
    company, branch_name = _bs_company_branch(session.get('selected_branch_id'))
    return render_template('reports/production_run_cost_print.html', data=data,
                           company=company, branch_name=branch_name)


@reports_bp.route('/reports/production-run-cost/<int:run_id>/export/excel')
@login_required
@accountant_or_above_required
def production_run_cost_export_excel(run_id):
    from app.utils.export import export_to_excel
    data, bail = _run_cost_report_or_redirect(run_id)
    if bail:
        return bail
    run = data['run']
    # A statement is not a table, so this exports as a two-column label/value sheet
    # with the schedule headings as section rows (owner decision) rather than being
    # forced into D5's column layout.
    # Every figure is handed over as the generator's own Decimal, UNCHANGED --
    # format_value() turns a Decimal into a numeric cell but sends a plain float
    # through str(), writing TEXT that only looks like a number (the D5 defect).
    rows = [
        {'label': 'QUANTITY SCHEDULE', 'value': None},
        {'label': 'Beginning work in process', 'value': data['beginning_wip_units']},
        {'label': 'Started this period', 'value': data['units_started']},
        {'label': 'Units to account for', 'value': data['units_to_account_for']},
        {'label': 'Completed & transferred out', 'value': data['units_completed_and_transferred']},
        {'label': 'Ending work in process', 'value': data['units_ending_wip']},
        {'label': 'Units accounted for', 'value': data['units_accounted_for']},
        {'label': 'Unaccounted (loss / shrinkage)', 'value': data['unaccounted_units']},
    ]
    # Only when an expectation exists to split against -- a 0.0000 abnormal row
    # would read as someone having judged the loss, rather than nobody having set
    # a rate. Same rule the two templates follow.
    if data['abnormal_loss_units'] > 0:
        rows += [
            {'label': 'Normal loss', 'value': data['normal_loss_units']},
            {'label': 'Abnormal loss', 'value': data['abnormal_loss_units']},
        ]
    rows += [
        {'label': '', 'value': None},
        {'label': 'EQUIVALENT UNITS', 'value': None},
        {'label': 'Completed & transferred out', 'value': data['units_completed_and_transferred']},
        {'label': 'Ending work in process equivalents', 'value': data['ending_wip_equivalent_units']},
    ]
    if data['abnormal_loss_units'] > 0:
        rows += [{'label': 'Abnormal loss equivalents', 'value': data['abnormal_loss_units']}]
    rows += [
        {'label': 'Equivalent units', 'value': data['equivalent_units']},
        {'label': 'Cost per equivalent unit', 'value': data['cost_per_equivalent_unit']},
        {'label': '', 'value': None},
        {'label': 'COSTS TO ACCOUNT FOR', 'value': None},
        {'label': 'Beginning work in process brought forward', 'value': data['beginning_wip_cost']},
        {'label': 'Material added this period', 'value': data['material_added']},
        {'label': 'Conversion applied', 'value': data['conversion_applied']},
        {'label': 'Total cost pool', 'value': data['total_to_account_for']},
        {'label': '', 'value': None},
        {'label': 'COSTS ACCOUNTED FOR', 'value': None},
        {'label': 'Transferred out', 'value': data['transferred_out']},
    ]
    if data['abnormal_loss_charged'] > 0:
        rows += [{'label': 'Abnormal loss charged out',
                  'value': data['abnormal_loss_charged']}]
    rows += [
        {'label': 'Ending work in process', 'value': data['ending_wip_cost']},
        {'label': 'Total accounted for', 'value': data['total_accounted_for']},
        {'label': 'Difference', 'value': data['difference']},
    ]
    return export_to_excel(
        rows, ['label', 'value'], ['', ''],
        f'Cost_of_Production_{run.run_number}.xlsx',
        title=f'Cost of Production Report — Run {run.run_number}')
