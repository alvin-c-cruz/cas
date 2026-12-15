"""CANC-M (owner, 2 Dec 2026: "CANC-M A"): cancelling a posted document posts no reversal JE.

The owner's words: "Cancelation of a document, ei. CV, should not automatically trigger a JV
entry. Cancelled should have no amount in the Journals and Ledgers." His choice A: the
cancelled document's own entry leaves the books in its own month, which must be open; a closed
month is refused and the accountant makes an adjusting JV by hand.

Covers, for SI, APV, CDV and CRV:
  * no reversal JE is made, and the cancel needs no reversal date;
  * the document's own entry is kept (lines and amounts readable) but marked cancelled, so it
    drops out of the trial balance;
  * a cancel in a closed own month, or of an entry cleared in a bank reconciliation, is refused;
  * the book of original entry still lists the number, marked CANCELLED, with no amounts and
    outside the totals -- on screen, in print, in the download and in the books bundle;
  * an older cancel (original entry still posted, reversal JE beside it) is listed as before.
And for a JV cancel (CANC-3, folded into CANC-M item 5): a reason, and refusal of an entry
that belongs to a document or to a reversal.
"""
import io
import json
from datetime import date
from decimal import Decimal

import pytest

from app.accounts.models import Account
from app.audit.models import AuditLog
from app.journal_entries.models import JournalEntry, JournalEntryLine
from app.periods.models import AccountingPeriod
from app.utils import ph_now

pytestmark = [pytest.mark.integration]

OPEN_DATE = date(2099, 3, 10)
CLOSED_DATE = date(2024, 1, 15)
AMT = Decimal('7654.32')
OTHER_AMT = Decimal('1111.11')
REASON = 'Encoded twice by mistake - cancelling'


# ── fixtures and factories ───────────────────────────────────────────────────

def _login(client, branch_id):
    client.post('/login', data={'username': 'admin', 'password': 'admin123'},
                follow_redirects=True)
    with client.session_transaction() as s:
        s['selected_branch_id'] = branch_id


def _accounts(db_session):
    dr = Account.query.filter_by(code='19901').first()
    if dr is None:
        dr = Account(code='19901', name='CANCM Debit Side', account_type='Asset',
                     normal_balance='debit', is_active=True)
        cr = Account(code='19902', name='CANCM Credit Side', account_type='Liability',
                     normal_balance='credit', is_active=True)
        db_session.add_all([dr, cr])
        db_session.flush()
    else:
        cr = Account.query.filter_by(code='19902').first()
    return dr, cr


def _doc_je(db_session, branch_id, user, entry_type, reference, entry_date, amount):
    dr, cr = _accounts(db_session)
    je = JournalEntry(
        entry_number=f'JE-{reference}', entry_date=entry_date,
        description=f'{reference} entry', reference=reference, entry_type=entry_type,
        branch_id=branch_id, created_by_id=user.id, status='posted', is_balanced=True,
        total_debit=amount, total_credit=amount, posted_by_id=user.id, posted_at=ph_now())
    db_session.add(je)
    db_session.flush()
    db_session.add_all([
        JournalEntryLine(entry_id=je.id, line_number=1, account_id=dr.id,
                         description='debit side', debit_amount=amount,
                         credit_amount=Decimal('0.00')),
        JournalEntryLine(entry_id=je.id, line_number=2, account_id=cr.id,
                         description='credit side', debit_amount=Decimal('0.00'),
                         credit_amount=amount),
    ])
    db_session.flush()
    return je


def _customer(db_session):
    from app.customers.models import Customer
    c = Customer.query.filter_by(code='CCANCM').first()
    if c is None:
        c = Customer(code='CCANCM', name='Cancm Customer', is_active=True)
        db_session.add(c)
        db_session.flush()
    return c


def _vendor(db_session):
    from app.vendors.models import Vendor
    v = Vendor.query.filter_by(code='VCANCM').first()
    if v is None:
        v = Vendor(code='VCANCM', name='Cancm Vendor', check_payee_name='Cancm Vendor',
                   is_active=True)
        db_session.add(v)
        db_session.flush()
    return v


def _si(db_session, branch_id, user, number, d, amount):
    from app.sales_invoices.models import SalesInvoice
    c = _customer(db_session)
    je = _doc_je(db_session, branch_id, user, 'sale', number, d, amount)
    doc = SalesInvoice(
        branch_id=branch_id, invoice_number=number, invoice_date=d, due_date=d,
        customer_id=c.id, customer_name=c.name, notes='cancm si', status='posted',
        subtotal=amount, vat_amount=Decimal('0.00'), total_before_wt=amount,
        withholding_tax_amount=Decimal('0.00'), total_amount=amount,
        amount_paid=Decimal('0.00'), balance=amount, created_by_id=user.id,
        journal_entry_id=je.id)
    db_session.add(doc)
    db_session.commit()
    return doc, je


def _ap(db_session, branch_id, user, number, d, amount):
    from app.accounts_payable.models import AccountsPayable
    v = _vendor(db_session)
    je = _doc_je(db_session, branch_id, user, 'purchase', number, d, amount)
    doc = AccountsPayable(
        branch_id=branch_id, ap_number=number, ap_date=d, due_date=d, payee_type='vendor',
        payee_id=v.id, vendor_id=v.id, vendor_name=v.name, notes='cancm apv', status='posted',
        subtotal=amount, vat_amount=Decimal('0.00'), total_before_wt=amount,
        withholding_tax_amount=Decimal('0.00'), total_amount=amount,
        amount_paid=Decimal('0.00'), balance=amount, journal_entry_id=je.id,
        created_by_id=user.id)
    db_session.add(doc)
    db_session.commit()
    return doc, je


def _cdv(db_session, branch_id, user, number, d, amount):
    from app.cash_disbursements.models import CashDisbursementVoucher
    v = _vendor(db_session)
    dr, cr = _accounts(db_session)
    je = _doc_je(db_session, branch_id, user, 'disbursement', number, d, amount)
    doc = CashDisbursementVoucher(
        branch_id=branch_id, cdv_number=number, cdv_date=d, vendor_id=v.id,
        vendor_name=v.name, payment_method='cash', cash_account_id=cr.id, status='posted',
        notes='cancm cdv', total_ap_applied=Decimal('0.00'), total_expense=amount,
        total_vat=Decimal('0.00'), total_wt=Decimal('0.00'), total_amount=amount,
        journal_entry_id=je.id)
    db_session.add(doc)
    db_session.commit()
    return doc, je


def _crv(db_session, branch_id, user, number, d, amount):
    from app.cash_receipts.models import CashReceiptVoucher
    c = _customer(db_session)
    dr, cr = _accounts(db_session)
    je = _doc_je(db_session, branch_id, user, 'receipt', number, d, amount)
    doc = CashReceiptVoucher(
        branch_id=branch_id, crv_number=number, crv_date=d, customer_id=c.id,
        customer_name=c.name, payment_method='cash', cash_account_id=dr.id, status='posted',
        notes='cancm crv', total_ar_applied=Decimal('0.00'), total_revenue=amount,
        total_vat=Decimal('0.00'), total_wt=Decimal('0.00'), total_amount=amount,
        journal_entry_id=je.id)
    db_session.add(doc)
    db_session.commit()
    return doc, je


# kind -> (factory, url prefix, audit module, journal path, book key, first number, second number)
KINDS = {
    'si':  (_si,  '/sales-invoices',      'sales_invoice',     '/journals/si', 'sales_journal',
            'SI-CM-0001', 'SI-CM-0002'),
    'apv': (_ap,  '/accounts-payable',    'accounts_payable',  '/journals/ap', 'purchase_journal',
            'AP-CM-0001', 'AP-CM-0002'),
    'cdv': (_cdv, '/cash-disbursements',  'cash_disbursement', '/journals/cd', 'cash_disbursements',
            'CD-CM-0001', 'CD-CM-0002'),
    'crv': (_crv, '/cash-receipts',       'cash_receipt',      '/journals/cr', 'cash_receipts',
            'CR-CM-0001', 'CR-CM-0002'),
}
KIND_IDS = list(KINDS)


def _make(kind, db_session, branch_id, user, d=OPEN_DATE, amount=AMT, second=False):
    factory, *_rest = KINDS[kind]
    number = KINDS[kind][6] if second else KINDS[kind][5]
    return factory(db_session, branch_id, user, number, d, amount)


def _cancel(client, kind, doc, **extra):
    data = {'cancel_reason': REASON}
    data.update(extra)
    return client.post(f'{KINDS[kind][1]}/{doc.id}/cancel', data=data, follow_redirects=True)


def _month_args():
    return 'mode=month&year=2099&month=3'


# ── 1. No reversal JE; the document's own entry leaves the books ─────────────

@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_posts_no_reversal_entry(kind, client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    before = JournalEntry.query.count()

    _cancel(client, kind, doc)          # no reversal_date: the step is gone

    db_session.refresh(doc)
    assert doc.status == 'cancelled'
    assert JournalEntry.query.count() == before, 'no new journal entry may be made'
    assert JournalEntry.query.filter_by(entry_type='reversal').count() == 0


@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_takes_own_entry_out_of_books(kind, client, db_session, admin_user, main_branch):
    from app.reports.financial import generate_trial_balance
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    tb = generate_trial_balance(as_of_date=date(2099, 12, 31), branch_id=main_branch.id)
    assert Decimal(str(tb['total_debit'])) == AMT          # in the books before

    _cancel(client, kind, doc)

    db_session.refresh(doc)
    db_session.refresh(je)
    assert doc.cancel_reason == REASON
    assert je.status == 'cancelled'
    assert je.cancelled_at is not None
    assert je.lines.count() == 2, 'the lines stay, readable from the document'
    assert je.total_debit == AMT
    tb = generate_trial_balance(as_of_date=date(2099, 12, 31), branch_id=main_branch.id)
    assert Decimal(str(tb['total_debit'])) == Decimal('0.00'), 'no amount left in the books'


@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_ignores_a_posted_reversal_date(kind, client, db_session, admin_user,
                                               main_branch):
    """An old form still sending reversal_date (even a closed month's) changes nothing."""
    _login(client, main_branch.id)
    db_session.add(AccountingPeriod(year=CLOSED_DATE.year, month=CLOSED_DATE.month,
                                    status='closed'))
    db_session.commit()
    doc, je = _make(kind, db_session, main_branch.id, admin_user)

    _cancel(client, kind, doc, reversal_date=CLOSED_DATE.isoformat())

    db_session.refresh(doc)
    assert doc.status == 'cancelled'
    assert JournalEntry.query.filter_by(entry_type='reversal').count() == 0


@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_refused_when_own_month_closed(kind, client, db_session, admin_user,
                                              main_branch):
    _login(client, main_branch.id)
    db_session.add(AccountingPeriod(year=CLOSED_DATE.year, month=CLOSED_DATE.month,
                                    status='closed'))
    db_session.commit()
    doc, je = _make(kind, db_session, main_branch.id, admin_user, d=CLOSED_DATE)
    before = JournalEntry.query.count()

    resp = _cancel(client, kind, doc, reversal_date=date(2099, 6, 1).isoformat())

    db_session.refresh(doc)
    db_session.refresh(je)
    assert doc.status == 'posted'
    assert je.status == 'posted'
    assert JournalEntry.query.count() == before
    page = resp.data.decode().lower()
    assert 'january 2024 is closed' in page
    assert 'adjusting journal voucher' in page


@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_refused_when_entry_cleared_in_bank_reconciliation(
        kind, client, db_session, admin_user, main_branch):
    from app.bank_accounts.models import BankAccount
    from app.bank_reconciliation.models import BankReconciliation, ReconciliationItem
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    dr, cr = _accounts(db_session)
    bank = BankAccount(branch_id=main_branch.id, code='CANCMBK', name='Cancm Bank',
                       account_id=cr.id)
    db_session.add(bank)
    db_session.flush()
    rec = BankReconciliation(bank_account_id=bank.id, statement_date=OPEN_DATE,
                             statement_ending_balance=Decimal('0'),
                             beginning_balance=Decimal('0'))
    db_session.add(rec)
    db_session.flush()
    db_session.add(ReconciliationItem(reconciliation_id=rec.id,
                                      je_line_id=je.lines.first().id))
    db_session.commit()

    resp = _cancel(client, kind, doc)

    db_session.refresh(doc)
    db_session.refresh(je)
    assert doc.status == 'posted'
    assert je.status == 'posted'
    assert 'bank reconciliation' in resp.data.decode().lower()


@pytest.mark.parametrize('kind', KIND_IDS)
def test_cancel_audit_row_says_no_reversal(kind, client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)

    _cancel(client, kind, doc)

    row = (AuditLog.query.filter_by(module=KINDS[kind][2], action='cancel', record_id=doc.id)
           .order_by(AuditLog.id.desc()).first())
    assert row is not None
    assert REASON in row.notes
    assert 'no reversal' in row.notes.lower()
    assert '7,654.32' in row.notes, 'the amount taken out stays readable in the audit log'


@pytest.mark.parametrize('kind', KIND_IDS)
def test_detail_page_cancel_form_asks_no_reversal_date(kind, client, db_session, admin_user,
                                                       main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)

    resp = client.get(f'{KINDS[kind][1]}/{doc.id}')

    assert resp.status_code == 200
    assert b'name="cancel_reason"' in resp.data
    assert b'name="reversal_date"' not in resp.data
    assert b'will create a reversal' not in resp.data, \
        'the cancel dialog no longer speaks of a reversal entry'
    assert b'out of the books' in resp.data, 'the dialog says what a cancel now does'


# ── 2. The journals still list the number: CANCELLED, no amounts, not in totals ──

@pytest.mark.parametrize('kind', KIND_IDS)
def test_journal_lists_cancelled_document_without_amounts(kind, client, db_session, admin_user,
                                                          main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _make(kind, db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    _cancel(client, kind, doc)

    resp = client.get(f'{KINDS[kind][3]}?{_month_args()}')

    assert resp.status_code == 200
    page = resp.data.decode()
    assert KINDS[kind][5] in page, 'the cancelled number stays listed'
    assert 'cancelled' in page.lower()
    assert '7,654.32' not in page, 'no amount on the cancelled row'
    assert '1,111.11' in page, 'the other document and the totals are unchanged'
    assert '8,765.43' not in page, 'the cancelled amount is not in the totals'


@pytest.mark.parametrize('kind', KIND_IDS)
def test_journal_print_marks_cancelled(kind, client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _make(kind, db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    _cancel(client, kind, doc)

    resp = client.get(f'{KINDS[kind][3]}/print?{_month_args()}')

    assert resp.status_code == 200
    page = resp.data.decode()
    assert '[CANCELLED]' in page
    assert KINDS[kind][5] in page
    assert '7,654.32' not in page


@pytest.mark.parametrize('kind', KIND_IDS)
def test_journal_download_marks_cancelled(kind, client, db_session, admin_user, main_branch):
    from openpyxl import load_workbook
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _make(kind, db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    _cancel(client, kind, doc)

    resp = client.get(f'{KINDS[kind][3]}/export?{_month_args()}')

    assert resp.status_code == 200
    ws = load_workbook(io.BytesIO(resp.data)).active
    rows = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    mine = [r for r in rows if KINDS[kind][5] in r]
    assert len(mine) == 1
    assert any(isinstance(c, str) and '[CANCELLED]' in c for c in mine[0])
    amounts = {abs(Decimal(str(c))) for r in rows for c in r if isinstance(c, (int, float))}
    assert AMT not in amounts, 'the cancelled amount appears nowhere in the download'
    assert OTHER_AMT in amounts


@pytest.mark.parametrize('kind', KIND_IDS)
def test_books_bundle_lists_cancelled_document(kind, client, db_session, admin_user,
                                               main_branch):
    from app.reports.books_data import collect_books
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _make(kind, db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    _cancel(client, kind, doc)

    book = collect_books(main_branch.id, {'mode': 'month', 'year': '2099', 'month': '3'})[
        'books'][KINDS[kind][4]]['data']

    mine = [r for r in book['rows'] if r.get('entry') is not None
            and r['entry'].reference == KINDS[kind][5]]
    assert len(mine) == 1
    assert mine[0]['is_cancelled'] is True
    assert mine[0]['cells'] == {}
    assert {abs(v) for v in book['totals'].values()} == {OTHER_AMT}


def test_older_cancel_with_reversal_is_listed_as_before(client, db_session, admin_user,
                                                        main_branch):
    """A CDV cancelled before CANC-M (own entry still posted, reversal JE beside it) is not
    converted: the CD journal keeps showing it struck through, inside the totals."""
    _login(client, main_branch.id)
    doc, je = _make('cdv', db_session, main_branch.id, admin_user)
    doc.status = 'cancelled'
    db_session.commit()

    resp = client.get(f'/journals/cd?{_month_args()}')

    page = resp.data.decode()
    assert 'cd-jrnl-cancelled' in page
    assert '7,654.32' in page
    db_session.refresh(je)
    assert je.status == 'posted'


# ── 2b. CANCELLED / VOID stamp on the document prints (CANC-1; owner, 3 Dec 2026:
#        "#3 A", then "PRINT-1 A": a cancelled or voided SI, APV, CDV or CRV prints again,
#        stamped, on the standard and the pre-printed form; cheque printing stays refused) ──

PRINT_SETTINGS = {'si': 'sv_print_form', 'apv': 'ap_print_form', 'cdv': 'cd_print_form',
                  'crv': 'cr_print_form'}


def _voided(kind, db_session, branch_id, user):
    """A draft voided before posting: status 'voided', its draft entry deleted."""
    doc, je = _make(kind, db_session, branch_id, user)
    doc.status = 'voided'
    doc.journal_entry_id = None
    db_session.flush()
    JournalEntryLine.query.filter_by(entry_id=je.id).delete()
    db_session.delete(je)
    db_session.commit()
    return doc


@pytest.mark.parametrize('form', ['current', 'preprinted'])
@pytest.mark.parametrize('kind', KIND_IDS)
def test_print_of_a_cancelled_document_is_stamped(kind, form, client, db_session, admin_user,
                                                  main_branch):
    from app.settings import AppSettings
    AppSettings.set_setting(PRINT_SETTINGS[kind], form)
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _cancel(client, kind, doc)

    resp = client.get(f'{KINDS[kind][1]}/{doc.id}/print')

    assert resp.status_code == 200, 'a cancelled document prints again'
    page = resp.data.decode()
    assert 'data-doc-stamp="cancelled"' in page
    assert '>CANCELLED<' in page


@pytest.mark.parametrize('form', ['current', 'preprinted'])
@pytest.mark.parametrize('kind', KIND_IDS)
def test_print_of_a_voided_document_is_stamped(kind, form, client, db_session, admin_user,
                                               main_branch):
    from app.settings import AppSettings
    AppSettings.set_setting(PRINT_SETTINGS[kind], form)
    _login(client, main_branch.id)
    doc = _voided(kind, db_session, main_branch.id, admin_user)

    resp = client.get(f'{KINDS[kind][1]}/{doc.id}/print')

    assert resp.status_code == 200, 'a voided document prints again'
    page = resp.data.decode()
    assert 'data-doc-stamp="voided"' in page
    assert '>VOID<' in page


@pytest.mark.parametrize('kind', KIND_IDS)
def test_print_of_a_posted_document_has_no_stamp(kind, client, db_session, admin_user,
                                                 main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)

    resp = client.get(f'{KINDS[kind][1]}/{doc.id}/print')

    assert resp.status_code == 200
    assert 'data-doc-stamp' not in resp.data.decode()


@pytest.mark.parametrize('kind', KIND_IDS)
def test_detail_page_of_a_cancelled_document_offers_print(kind, client, db_session, admin_user,
                                                          main_branch):
    _login(client, main_branch.id)
    doc, je = _make(kind, db_session, main_branch.id, admin_user)
    _cancel(client, kind, doc)

    page = client.get(f'{KINDS[kind][1]}/{doc.id}').data.decode()

    assert f'href="{KINDS[kind][1]}/{doc.id}/print"' in page


def _cancelled_cheque_voucher(kind, client, db_session, branch_id, user):
    doc, je = _make(kind, db_session, branch_id, user)
    doc.payment_method = 'check'
    doc.check_number = '3599001'
    db_session.commit()
    _cancel(client, kind, doc)
    return doc


@pytest.mark.parametrize('access', ['posted_only', 'draft_and_posted'])
def test_cheque_of_a_cancelled_cdv_still_does_not_print(access, client, db_session, admin_user,
                                                        main_branch):
    """Guard (already true before CANC-1): the voucher prints stamped, the cheque never."""
    from app.settings import AppSettings
    AppSettings.set_setting('cd_check_print_access', access)
    _login(client, main_branch.id)
    doc = _cancelled_cheque_voucher('cdv', client, db_session, main_branch.id, admin_user)

    resp = client.get(f'/cash-disbursements/{doc.id}/print-check', follow_redirects=True)

    assert 'This voucher is not eligible for check printing.' in resp.data.decode()


@pytest.mark.parametrize('kind', ['cdv', 'crv'])
def test_deposit_slip_of_a_cancelled_voucher_still_does_not_print(kind, client, db_session,
                                                                  admin_user, main_branch):
    """Guard (already true before CANC-1): deposit slips keep their own status rule."""
    _login(client, main_branch.id)
    doc = _cancelled_cheque_voucher(kind, client, db_session, main_branch.id, admin_user)

    resp = client.get(f'{KINDS[kind][1]}/{doc.id}/deposit-slip', follow_redirects=True)

    assert 'is not eligible for a deposit slip.' in resp.data.decode()


# ── 3. JV cancel (CANC-3 inside CANC-M item 5) ───────────────────────────────

def _own_jv(db_session, branch_id, user, d=OPEN_DATE, number='JV-2099-03-0001', **kw):
    dr, cr = _accounts(db_session)
    je = JournalEntry(entry_number=number, entry_date=d, description='own voucher',
                      entry_type='adjustment', branch_id=branch_id, created_by_id=user.id,
                      status='posted', is_balanced=True, total_debit=AMT, total_credit=AMT,
                      **kw)
    db_session.add(je)
    db_session.flush()
    db_session.add_all([
        JournalEntryLine(entry_id=je.id, line_number=1, account_id=dr.id,
                         debit_amount=AMT, credit_amount=Decimal('0.00')),
        JournalEntryLine(entry_id=je.id, line_number=2, account_id=cr.id,
                         debit_amount=Decimal('0.00'), credit_amount=AMT),
    ])
    db_session.commit()
    return je


@pytest.mark.parametrize('reason', ['', 'too short'])
def test_jv_cancel_needs_a_reason(reason, client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)

    resp = client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': reason},
                       follow_redirects=True)

    db_session.refresh(je)
    assert je.status == 'posted'
    assert 'at least 10 characters' in resp.data.decode()


def test_jv_cancel_keeps_the_reason(client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)
    before = JournalEntry.query.count()

    client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': REASON},
                follow_redirects=True)

    db_session.refresh(je)
    assert je.status == 'cancelled'
    assert JournalEntry.query.count() == before, 'a JV cancel makes no reversal either'
    row = (AuditLog.query.filter_by(module='journal_entry', action='cancel', record_id=je.id)
           .order_by(AuditLog.id.desc()).first())
    assert REASON in row.notes
    assert json.loads(row.new_values)['cancel_reason'] == REASON
    page = client.get(f'/journal-entries/{je.id}').data.decode()
    assert REASON in page, 'the detail page shows why it was cancelled'


def test_jv_cancel_refuses_a_documents_entry(client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    doc, je = _make('cdv', db_session, main_branch.id, admin_user)

    resp = client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': REASON},
                       follow_redirects=True)

    db_session.refresh(je)
    db_session.refresh(doc)
    assert je.status == 'posted'
    assert doc.status == 'posted'
    assert 'belongs to a document' in resp.data.decode()


def test_jv_cancel_refuses_part_of_a_reversal(client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    original = _own_jv(db_session, main_branch.id, admin_user)
    reversal = _own_jv(db_session, main_branch.id, admin_user, number='JV-2099-03-0002',
                       reversed_entry_id=original.id, is_reversing=True)

    resp = client.post(f'/journal-entries/{reversal.id}/cancel',
                       data={'cancel_reason': REASON}, follow_redirects=True)

    db_session.refresh(reversal)
    assert reversal.status == 'posted'
    assert 'part of a reversal' in resp.data.decode()


def test_jv_cancel_refused_when_own_month_closed(client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    db_session.add(AccountingPeriod(year=CLOSED_DATE.year, month=CLOSED_DATE.month,
                                    status='closed'))
    db_session.commit()
    je = _own_jv(db_session, main_branch.id, admin_user, d=CLOSED_DATE,
                 number='JV-2024-01-0001')

    resp = client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': REASON},
                       follow_redirects=True)

    db_session.refresh(je)
    assert je.status == 'posted'
    page = resp.data.decode().lower()
    assert 'january 2024 is closed' in page
    assert 'adjusting journal voucher' in page


def test_jv_cancel_refused_when_line_cleared_in_bank_reconciliation(
        client, db_session, admin_user, main_branch):
    from app.bank_accounts.models import BankAccount
    from app.bank_reconciliation.models import BankReconciliation, ReconciliationItem
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)
    dr, cr = _accounts(db_session)
    bank = BankAccount(branch_id=main_branch.id, code='CANCMBK', name='Cancm Bank',
                       account_id=cr.id)
    db_session.add(bank)
    db_session.flush()
    rec = BankReconciliation(bank_account_id=bank.id, statement_date=OPEN_DATE,
                             statement_ending_balance=Decimal('0'),
                             beginning_balance=Decimal('0'))
    db_session.add(rec)
    db_session.flush()
    db_session.add(ReconciliationItem(reconciliation_id=rec.id,
                                      je_line_id=je.lines.first().id))
    db_session.commit()

    resp = client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': REASON},
                       follow_redirects=True)

    db_session.refresh(je)
    assert je.status == 'posted'
    assert 'bank reconciliation' in resp.data.decode().lower()


# ── 4. The CANCELLED mark on the JV print (CANC-1; owner, 3 Dec 2026: "#3 A") ──

@pytest.mark.parametrize('form', ['current', 'preprinted'])
def test_jv_print_of_a_cancelled_voucher_is_stamped(form, client, db_session, admin_user,
                                                    main_branch):
    from app.settings import AppSettings
    AppSettings.set_setting('jv_print_form', form)
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)
    client.post(f'/journal-entries/{je.id}/cancel', data={'cancel_reason': REASON},
                follow_redirects=True)

    resp = client.get(f'/journal-entries/{je.id}/print')

    assert resp.status_code == 200
    page = resp.data.decode()
    assert 'data-doc-stamp="cancelled"' in page
    assert '>CANCELLED<' in page


@pytest.mark.parametrize('form', ['current', 'preprinted'])
def test_jv_print_of_a_posted_voucher_has_no_stamp(form, client, db_session, admin_user,
                                                   main_branch):
    from app.settings import AppSettings
    AppSettings.set_setting('jv_print_form', form)
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)

    resp = client.get(f'/journal-entries/{je.id}/print')

    assert resp.status_code == 200
    assert 'data-doc-stamp' not in resp.data.decode()


def test_jv_detail_asks_for_a_reason(client, db_session, admin_user, main_branch):
    _login(client, main_branch.id)
    je = _own_jv(db_session, main_branch.id, admin_user)

    page = client.get(f'/journal-entries/{je.id}').data.decode()

    assert f'action="/journal-entries/{je.id}/cancel"' in page
    assert 'name="cancel_reason"' in page


def test_jv_detail_offers_no_cancel_on_a_documents_entry(client, db_session, admin_user,
                                                         main_branch):
    _login(client, main_branch.id)
    doc, je = _make('cdv', db_session, main_branch.id, admin_user)

    page = client.get(f'/journal-entries/{je.id}').data.decode()

    assert f'action="/journal-entries/{je.id}/cancel"' not in page
