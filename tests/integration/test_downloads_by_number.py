"""CV-ORD step 2: the AP, SI and CR journal downloads and the document list exports run by document number, lowest
first, compared as numbers.

Owner, typed in the root Mon 28 Dec 2026, after CV-ORD "A" (the downloaded CV file by CV number, lowest first, in
both CORP and EXTRA): "follow this in SI, CR, AP and GJ. In all documents we have. but do CV first". The root's go
for this step (28 Dec): the AP, SI and CR journals and the PO, PR, RR, AP, CR, SI, CV and JV list exports; mixed
prefixes use step 1's key (SORT-MIX A, the root's working default). The GJ downloads, the Books of Accounts bundle and
View Journal / Print are held for his answers, so they are not changed here.

Journals, October 2026, four documents whose date order, text order and number order all differ:
    1000 on 1 Oct (posted), 1002 on 5 Oct (draft), 999 on 20 Oct (posted), 1001 on 25 Oct (voided, no entry)
by number: 999, 1000, 1001, 1002. By date (the old order): 1000, 1002, 999, 1001.
List exports, three documents: 1000 on 1 Jul, 10000 on 5 Jul, 999 on 9 Jul. By number: 999, 1000, 10000. Newest
first (the old order): 999, 10000, 1000.
"""
import csv
import io
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from app import db
from app.accounts.models import Account
from app.journal_entries.models import JournalEntry, JournalEntryLine
from tests.integration.test_purchase_orders_crud import po_enabled, _create as _create_po  # noqa: F401
from tests.integration.test_purchase_requests_crud import pr_enabled, _create as _create_pr  # noqa: F401
from tests.integration.test_receiving_reports_crud import rr_enabled, _approved_po, _create_rr  # noqa: F401
from tests.integration.test_accounts_payable_views import make_vendor, make_ap
from tests.integration.test_sales_invoice_views import make_customer, make_invoice
from tests.integration.test_ap_journal_columnar import _voided_bill
from tests.integration.test_si_journal_views import _voided_si
from tests.integration.test_cr_journal import _voided_crv
from tests.integration.test_cd_journal_views import _voided_cdv

pytestmark = [pytest.mark.integration, pytest.mark.journals]

JOURNAL_ORDER = ['999', '1000', '1001', '1002']
LIST_ORDER = ['999', '1000', '10000']
LIST_DATES = {'1000': date(2026, 7, 1), '10000': date(2026, 7, 5), '999': date(2026, 7, 9)}


def _login(client, user, branch):
    with client.session_transaction() as s:
        s['_user_id'] = str(user.id)
        s['_fresh'] = True
        s['selected_branch_id'] = branch.id


def _acct(code, name, atype, normal):
    a = Account.query.filter_by(code=code).first()
    if not a:
        a = Account(code=code, name=name, account_type=atype, normal_balance=normal, is_active=True)
        db.session.add(a)
        db.session.commit()
    return a


def _je(branch, entry_type, day, number, entry_number, debit, credit, amount, status='posted'):
    je = JournalEntry(entry_number=entry_number, entry_date=day, description=f'Test {entry_type}',
                      reference=number, entry_type=entry_type, branch_id=branch.id, status=status,
                      is_balanced=True, total_debit=Decimal(amount), total_credit=Decimal(amount))
    db.session.add(je)
    db.session.flush()
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=1, account_id=debit.id,
                                    debit_amount=Decimal(amount), credit_amount=Decimal('0')))
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=2, account_id=credit.id,
                                    debit_amount=Decimal('0'), credit_amount=Decimal(amount)))
    db.session.commit()


def _october_entries(branch, entry_type, debit, credit):
    _je(branch, entry_type, date(2026, 10, 1), '1000', 'JE-2026-0003', debit, credit, '100.00')
    _je(branch, entry_type, date(2026, 10, 5), '1002', 'JE-2026-0001', debit, credit, '200.00', status='draft')
    _je(branch, entry_type, date(2026, 10, 20), '999', 'JE-2026-0002', debit, credit, '300.00')


def _xlsx_numbers(data, first_row=6, col=1):
    ws = load_workbook(io.BytesIO(data)).active
    out = []
    for row in ws.iter_rows(min_row=first_row):
        if row[0].value is None and row[col].value is None:
            break
        out.append(str(row[col].value))
    return out


def _csv_numbers(body, wanted):
    """The order in which the `wanted` numbers appear as whole cells in the CSV."""
    hits = []
    for row in csv.reader(io.StringIO(body)):
        for cell in row:
            if cell.strip() in wanted:
                hits.append(cell.strip())
                break
    return hits


# --- The three journal downloads -------------------------------------------------------------------------------------

class TestJournalDownloadsRunByNumber:

    def test_ap_journal(self, client, db_session, admin_user, main_branch):
        exp = _acct('60400', 'Rent Expense', 'Expense', 'debit')
        ap = _acct('20101', 'Accounts Payable - Trade', 'Liability', 'credit')
        _october_entries(main_branch, 'purchase', exp, ap)
        _voided_bill(main_branch.id, '1001', date(2026, 10, 25))
        _login(client, admin_user, main_branch)
        resp = client.get('/journals/ap/export?mode=month&year=2026&month=10')
        assert resp.status_code == 200
        assert _xlsx_numbers(resp.data) == JOURNAL_ORDER

    def test_si_journal(self, client, db_session, admin_user, main_branch):
        ar = _acct('10201', 'Accounts Receivable - Trade', 'Asset', 'debit')
        sales = _acct('40101', 'Sales', 'Income', 'credit')
        _october_entries(main_branch, 'sale', ar, sales)
        _voided_si(db_session, main_branch.id, '1001', date(2026, 10, 25))
        _login(client, admin_user, main_branch)
        resp = client.get('/journals/si/export?mode=month&year=2026&month=10')
        assert resp.status_code == 200
        assert _xlsx_numbers(resp.data) == JOURNAL_ORDER

    def test_cr_journal(self, client, db_session, admin_user, main_branch):
        cash = _acct('10101', 'Cash on Hand', 'Asset', 'debit')
        ar = _acct('10201', 'Accounts Receivable - Trade', 'Asset', 'debit')
        _october_entries(main_branch, 'receipt', cash, ar)
        _voided_crv(main_branch.id, '1001', date(2026, 10, 25), cash)
        _login(client, admin_user, main_branch)
        resp = client.get('/journals/cr/export?mode=month&year=2026&month=10')
        assert resp.status_code == 200
        assert _xlsx_numbers(resp.data) == JOURNAL_ORDER

    def test_the_jv_download_journal_is_not_changed_in_this_step(self, client, db_session, admin_user,
                                                                  main_branch):
        """GJ-BLOCKS is with the owner: the JV list's Download Journal keeps (date, number) for now."""
        dr = _acct('60400', 'Rent Expense', 'Expense', 'debit')
        cr = _acct('10101', 'Cash on Hand', 'Asset', 'debit')
        _je(main_branch, 'adjustment', date(2026, 10, 1), 'JV-2026-10-0002', 'JV-2026-10-0002', dr, cr, '10.00')
        _je(main_branch, 'adjustment', date(2026, 10, 9), 'JV-2026-10-0001', 'JV-2026-10-0001', dr, cr, '20.00')
        _login(client, admin_user, main_branch)
        resp = client.get('/journals/voucher/journal?mode=custom&date_from=2026-10-01&date_to=2026-10-31')
        assert resp.status_code == 200
        ws = load_workbook(io.BytesIO(resp.data)).active
        seen = [c.value for row in ws.iter_rows() for c in row if isinstance(c.value, str) and
                c.value.startswith('JV-2026-10-')]
        assert seen == ['JV-2026-10-0002', 'JV-2026-10-0001'], seen


# --- The list exports ------------------------------------------------------------------------------------------------

def _redate(model, field, number_field):
    for number, day in LIST_DATES.items():
        obj = model.query.filter(getattr(model, number_field) == number).one()
        setattr(obj, field, day)
    db.session.commit()


class TestListExportsRunByNumber:

    def test_purchase_orders(self, client, db_session, admin_user, main_branch, vl_vendor):
        from app.purchase_orders.models import PurchaseOrder
        _login(client, admin_user, main_branch)
        for n in ('1000', '10000', '999'):
            _create_po(client, vl_vendor, po_number=n)
        _redate(PurchaseOrder, 'order_date', 'po_number')
        for fmt in ('csv', 'excel'):
            resp = client.get(f'/purchase-orders/export/{fmt}')
            got = (_csv_numbers(resp.get_data(as_text=True), set(LIST_ORDER)) if fmt == 'csv'
                   else _xlsx_col(resp.data, 'PO #'))
            assert got == LIST_ORDER, (fmt, got)

    def test_purchase_requests(self, client, db_session, admin_user, main_branch):
        from app.purchase_requests.models import PurchaseRequest
        _login(client, admin_user, main_branch)
        for n in ('1000', '10000', '999'):
            _create_pr(client, pr_number=n)
        _redate(PurchaseRequest, 'request_date', 'pr_number')
        assert _csv_numbers(client.get('/purchase-requests/export/csv').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_receiving_reports(self, client, db_session, admin_user, main_branch, vl_vendor):
        from app.receiving_reports.models import ReceivingReport
        po = _approved_po(db_session, main_branch, vl_vendor)
        _login(client, admin_user, main_branch)
        for n in ('1000', '10000', '999'):
            _create_rr(client, po, received=10, rr_number=n)
        _redate(ReceivingReport, 'receipt_date', 'rr_number')
        assert _csv_numbers(client.get('/receiving-reports/export/csv').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_accounts_payable(self, client, db_session, admin_user, main_branch):
        vendor = make_vendor(db_session)
        for n in ('1000', '10000', '999'):
            make_ap(db_session, vendor, main_branch, n, ap_date=LIST_DATES[n])
        _login(client, admin_user, main_branch)
        assert _csv_numbers(client.get('/accounts-payable/export/csv?date_from=2026-07-01&date_to=2026-07-31').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_sales_invoices(self, client, db_session, admin_user, main_branch):
        from app.sales_invoices.models import SalesInvoice
        customer = make_customer(db_session, code='DLN1', name='Number Order Buyer')
        for n in ('1000', '10000', '999'):
            make_invoice(db_session, customer, main_branch, n)
        _redate(SalesInvoice, 'invoice_date', 'invoice_number')
        _login(client, admin_user, main_branch)
        assert _csv_numbers(client.get('/sales-invoices/export/csv?date_from=2026-07-01&date_to=2026-07-31').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_cash_receipts(self, client, db_session, admin_user, main_branch):
        cash = _acct('10101', 'Cash on Hand', 'Asset', 'debit')
        for n in ('1000', '10000', '999'):
            _voided_crv(main_branch.id, n, LIST_DATES[n], cash)
        _login(client, admin_user, main_branch)
        assert _csv_numbers(client.get('/cash-receipts/export/csv').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_cash_disbursements(self, client, db_session, admin_user, main_branch):
        cash = _acct('10101', 'Cash on Hand', 'Asset', 'debit')
        for n in ('1000', '10000', '999'):
            _voided_cdv(main_branch.id, n, LIST_DATES[n], cash)
        _login(client, admin_user, main_branch)
        assert _csv_numbers(client.get('/cash-disbursements/export/csv').get_data(as_text=True),
                            set(LIST_ORDER)) == LIST_ORDER

    def test_journal_voucher_list(self, client, db_session, admin_user, main_branch):
        dr = _acct('60400', 'Rent Expense', 'Expense', 'debit')
        cr = _acct('10101', 'Cash on Hand', 'Asset', 'debit')
        for n in ('1000', '10000', '999'):
            _je(main_branch, 'adjustment', LIST_DATES[n], n, n, dr, cr, '10.00')
        _login(client, admin_user, main_branch)
        resp = client.get('/journals/voucher/export?date_from=2026-07-01&date_to=2026-07-31')
        assert resp.status_code == 200
        ws = load_workbook(io.BytesIO(resp.data)).active
        seen = [str(c.value) for row in ws.iter_rows() for c in row if str(c.value) in LIST_ORDER]
        assert seen == LIST_ORDER, seen


def _xlsx_col(data, header):
    ws = load_workbook(io.BytesIO(data)).active
    for r in ws.iter_rows():
        vals = [c.value for c in r]
        if header in vals:
            col = vals.index(header)
            break
    else:
        raise AssertionError(f'no {header!r} header')
    return [str(c[col].value) for c in ws.iter_rows(min_row=r[0].row + 1) if c[col].value is not None
            and str(c[col].value) in LIST_ORDER]
