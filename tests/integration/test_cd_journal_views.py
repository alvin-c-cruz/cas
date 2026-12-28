"""Integration tests for the Cash Disbursements Journal view and export."""
from datetime import date
from decimal import Decimal
import pytest

from app import db
from app.accounts.models import Account
from app.branches.models import Branch
from app.journal_entries.models import JournalEntry, JournalEntryLine
from app.users.models import User

pytestmark = [pytest.mark.journals, pytest.mark.integration, pytest.mark.cash_disbursements]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def branch(db_session):
    b = Branch(name='Test Branch', code='TST')
    db.session.add(b)
    db.session.commit()
    return b


@pytest.fixture()
def accountant(db_session, branch):
    from app.users.module_access import default_all_permissions
    u = User(username='acc_cd', email='acc_cd@test.com', full_name='CD Accountant',
             role='accountant', is_active=True)
    u.set_password('pass')
    # Accountants are now gated by book_permissions (Task 3); grant all so this
    # fixture user can reach /journals/cd (payments module) and siblings.
    u.set_book_permissions(default_all_permissions())
    db.session.add(u)
    db.session.flush()
    u.branches.append(branch)
    db.session.commit()
    return u


@pytest.fixture()
def cash_acct(db_session):
    a = Account.query.filter_by(code='10101').first()
    if not a:
        a = Account(code='10101', name='Cash on Hand', account_type='Asset',
                    normal_balance='debit', is_active=True)
        db.session.add(a)
        db.session.commit()
    return a


@pytest.fixture()
def expense_acct(db_session):
    a = Account.query.filter_by(code='60400').first()
    if not a:
        a = Account(code='60400', name='Rent Expense', account_type='Expense',
                    normal_balance='debit', is_active=True)
        db.session.add(a)
        db.session.commit()
    return a


def _login(client, username, password='pass'):
    client.post('/login', data={'username': username, 'password': password}, follow_redirects=True)
    with client.session_transaction() as s:
        from app.branches.models import Branch
        branch = Branch.query.first()
        if branch:
            s['selected_branch_id'] = branch.id


def _disbursement_je(branch_id, entry_date, number, cash_acct, expense_acct, amount, status='posted'):
    """Post a disbursement JE: Dr Expense, Cr Cash."""
    je = JournalEntry(
        entry_number=number, entry_date=entry_date,
        description='Test disbursement', reference=number,
        entry_type='disbursement',
        branch_id=branch_id, status=status, is_balanced=True,
        total_debit=Decimal(str(amount)), total_credit=Decimal(str(amount)),
    )
    db.session.add(je)
    db.session.flush()
    db.session.add(JournalEntryLine(
        entry_id=je.id, line_number=1, account_id=expense_acct.id,
        debit_amount=Decimal(str(amount)), credit_amount=Decimal('0')))
    db.session.add(JournalEntryLine(
        entry_id=je.id, line_number=2, account_id=cash_acct.id,
        debit_amount=Decimal('0'), credit_amount=Decimal(str(amount))))
    db.session.commit()
    return je


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestCDJournalView:
    def test_redirects_to_login_when_unauthenticated(self, client):
        resp = client.get('/journals/cd', follow_redirects=False)
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']

    def test_returns_200_when_authenticated(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd')
        assert resp.status_code == 200
        assert b'Cash Disbursements Journal' in resp.data

    def test_empty_state_when_no_entries(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd?month=1&year=2020')
        assert resp.status_code == 200
        assert b'No CD entries found' in resp.data

    def test_shows_period_label(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd?mode=month&year=2026&month=6')
        assert resp.status_code == 200
        assert b'June 2026' in resp.data

    def test_shows_disbursement_entry(self, client, accountant, branch, cash_acct, expense_acct, db_session):
        je = _disbursement_je(branch.id, date(2026, 6, 10), 'CD-2026-06-0001',
                              cash_acct, expense_acct, 5000)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd?mode=month&year=2026&month=6')
        assert resp.status_code == 200
        assert b'CD-2026-06-0001' in resp.data
        assert b'5,000.00' in resp.data

    def test_custom_range_filter(self, client, accountant, branch, cash_acct, expense_acct, db_session):
        _disbursement_je(branch.id, date(2026, 5, 15), 'CD-2026-05-0001',
                         cash_acct, expense_acct, 3000)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd?mode=custom&date_from=2026-05-01&date_to=2026-05-31')
        assert resp.status_code == 200
        assert b'CD-2026-05-0001' in resp.data

    def test_entry_outside_period_not_shown(self, client, accountant, branch, cash_acct, expense_acct, db_session):
        _disbursement_je(branch.id, date(2026, 4, 1), 'CD-2026-04-0001',
                         cash_acct, expense_acct, 1000)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd?mode=month&year=2026&month=6')
        assert b'CD-2026-04-0001' not in resp.data

    def test_shows_download_and_print_buttons(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd')
        assert b'Download Excel' in resp.data
        assert b'Print' in resp.data

    def test_print_route_returns_200(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/print')
        assert resp.status_code == 200
        assert b'CASH DISBURSEMENTS JOURNAL' in resp.data


class TestCDJournalExport:
    def test_export_redirects_unauthenticated(self, client):
        resp = client.get('/journals/cd/export', follow_redirects=False)
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']

    def test_export_returns_xlsx(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2026&month=6')
        assert resp.status_code == 200
        assert 'spreadsheetml' in resp.headers['Content-Type']
        assert 'CD-Journal-' in resp.headers['Content-Disposition']

    def test_export_filename_uses_year_month(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2026&month=3')
        assert '2026-03' in resp.headers['Content-Disposition']

    def test_export_filename_custom_range(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=custom&date_from=2026-01-01&date_to=2026-03-31')
        assert '2026-01-01' in resp.headers['Content-Disposition']

    def test_export_contains_entry_data(self, client, accountant, branch, cash_acct, expense_acct, db_session):
        from openpyxl import load_workbook
        import io
        _disbursement_je(branch.id, date(2026, 6, 5), 'CD-2026-06-0001',
                         cash_acct, expense_acct, 8000)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2026&month=6')
        wb = load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        all_text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
        assert 'Disbursement Journal' in all_text
        assert 'CD-2026-06-0001' in all_text

    def test_export_has_the_alvinltv_layout_with_drafts_counted(
            self, client, accountant, branch, cash_acct, expense_acct, db_session):
        """Owner, 22 Oct 2026: titles in row 5 (cash first), drafts with amounts and
        Posted = No, and the Total row the RIC Excel template reads."""
        from openpyxl import load_workbook
        import io
        _disbursement_je(branch.id, date(2026, 6, 5), 'CD-POSTED', cash_acct, expense_acct, 8000)
        _disbursement_je(branch.id, date(2026, 6, 6), 'CD-DRAFT', cash_acct, expense_acct, 500,
                         status='draft')
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2026&month=6')
        ws = load_workbook(io.BytesIO(resp.data)).active
        assert ws.title == 'CDJ'
        assert ws['A2'].value == 'Disbursement Journal'      # one branch: no suffix
        assert ws['A3'].value == 'From June 01 to 30, 2026'
        assert [c.value for c in ws[5]] == ['Date', 'No.', 'Check Number', 'Vendor', 'Particulars',
                                            cash_acct.name, expense_acct.name, 'Posted']
        # CV-ORD A (28 Dec 2026): the download runs by CV number, so 'CD-DRAFT' comes before 'CD-POSTED'.
        assert (ws['B6'].value, ws['F6'].value, ws['G6'].value, ws['H6'].value) == ('CD-DRAFT', -500, 500, 'No')
        assert (ws['B7'].value, ws['F7'].value, ws['G7'].value, ws['H7'].value) == ('CD-POSTED', -8000, 8000, 'Yes')
        assert all(c.value is None for c in ws[8])
        assert (ws['A9'].value, ws['F9'].value, ws['G9'].value) == ('Total', '=SUM(F5:F8)', '=SUM(G5:G8)')

    def test_export_empty_period_still_returns_xlsx(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2020&month=1')
        assert resp.status_code == 200
        assert 'spreadsheetml' in resp.headers['Content-Type']


def _voided_cdv(branch_id, number, cdv_date, cash_acct, check_number='3596872',
                vendor='JOHNSON HARDWARE', notes='Payment for October', amount='113745.28'):
    """A CDV voided from draft, as the void route leaves it: status 'voided', no JE."""
    from app.cash_disbursements.models import CashDisbursementVoucher
    cdv = CashDisbursementVoucher(
        branch_id=branch_id, cdv_number=number, cdv_date=cdv_date,
        vendor_name=vendor, payment_method='check', check_number=check_number,
        cash_account_id=cash_acct.id, notes=notes,
        total_amount=Decimal(amount), status='voided',
        void_reason='Printing error on check - check spoiled.')
    db.session.add(cdv)
    db.session.commit()
    return cdv


class TestCDJournalVoidedCDVs:
    """Bug report #5 (30 Oct 2026, CDV 1672): "Voided transactions should still be
    included in downloadable Cash Disbursements Journal". A voided CDV has no JE, so it
    is listed like the AP and SI journals' voided rows: marked, cheque number kept,
    no amounts, outside the totals."""

    def test_journal_lists_a_voided_cdv_with_its_cheque_number(
            self, client, accountant, branch, cash_acct, expense_acct, db_session):
        _disbursement_je(branch.id, date(2026, 10, 1), 'CD-POSTED', cash_acct, expense_acct, 8000)
        cdv = _voided_cdv(branch.id, '1672', date(2026, 10, 1), cash_acct)
        _login(client, 'acc_cd')
        html = client.get('/journals/cd?mode=month&year=2026&month=10').get_data(as_text=True)
        assert '<tr class="cd-jrnl-voided">' in html
        assert f'href="/cash-disbursements/{cdv.id}"' in html
        assert '>1672</a>' in html
        assert '<span class="cd-jrnl-voided-badge cd-jrnl-no-strike">VOIDED</span>' in html
        assert '<td>3596872</td>' in html

    def test_a_voided_cdv_shows_no_amount_and_leaves_the_totals_alone(
            self, client, accountant, branch, cash_acct, expense_acct, db_session):
        _disbursement_je(branch.id, date(2026, 10, 1), 'CD-POSTED', cash_acct, expense_acct, 8000)
        _voided_cdv(branch.id, '1672', date(2026, 10, 2), cash_acct)
        _login(client, 'acc_cd')
        html = client.get('/journals/cd?mode=month&year=2026&month=10').get_data(as_text=True)
        assert '113,745.28' not in html
        total_row = html[html.index('<tr class="cd-jrnl-total">'):]
        assert '(8,000.00)' in total_row and '8,000.00' in total_row

    def test_only_voided_cdvs_of_this_branch_and_period_are_listed(
            self, client, accountant, branch, cash_acct, db_session):
        other = Branch(name='Other Branch', code='OTH')
        db.session.add(other)
        db.session.commit()
        _voided_cdv(branch.id, 'V-IN', date(2026, 10, 5), cash_acct, check_number='111')
        _voided_cdv(branch.id, 'V-SEPT', date(2026, 9, 30), cash_acct, check_number='222')
        _voided_cdv(other.id, 'V-OTHER', date(2026, 10, 5), cash_acct, check_number='333')
        _login(client, 'acc_cd')
        html = client.get('/journals/cd?mode=month&year=2026&month=10').get_data(as_text=True)
        assert '>V-IN</a>' in html
        assert '>V-SEPT</a>' not in html
        assert '>V-OTHER</a>' not in html

    def test_print_marks_the_voided_cdv(
            self, client, accountant, branch, cash_acct, db_session):
        _voided_cdv(branch.id, '1672', date(2026, 10, 1), cash_acct)
        _login(client, 'acc_cd')
        html = client.get('/journals/cd/print?mode=month&year=2026&month=10').get_data(as_text=True)
        assert '<tr class="cdj-row-voided">' in html
        assert '<td class="no-strike">1672</td>' in html
        assert '<td>3596872</td>' in html
        assert '[VOIDED] Payment for October' in html
        assert '113,745.28' not in html

    def test_download_lists_the_voided_cdv_with_no_amounts(
            self, client, accountant, branch, cash_acct, expense_acct, db_session):
        """The owner's ask: the downloadable journal. Posted = No, as it never reached the books."""
        from openpyxl import load_workbook
        import io
        _disbursement_je(branch.id, date(2026, 10, 1), 'CD-POSTED', cash_acct, expense_acct, 8000)
        _voided_cdv(branch.id, '1672', date(2026, 10, 1), cash_acct)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=month&year=2026&month=10')
        ws = load_workbook(io.BytesIO(resp.data)).active
        voided = next(r for r in ws.iter_rows(min_row=6, max_row=7) if r[1].value == '1672')
        assert [c.value for c in voided] == ['01-Oct-2026', '1672', '3596872', 'JOHNSON HARDWARE',
                                             '[VOIDED] Payment for October', None, None, 'No']
        assert (ws['A9'].value, ws['F9'].value, ws['G9'].value) == ('Total', '=SUM(F5:F8)', '=SUM(G5:G8)')
        posted = next(r for r in ws.iter_rows(min_row=6, max_row=7) if r[1].value == 'CD-POSTED')
        assert (posted[5].value, posted[6].value, posted[7].value) == (-8000, 8000, 'Yes')

    def test_cdv_list_download_journal_carries_the_voided_cdv(
            self, client, accountant, branch, cash_acct, db_session):
        """The CDV list's Download Journal button uses the same export."""
        from openpyxl import load_workbook
        import io
        _voided_cdv(branch.id, '1672', date(2026, 10, 1), cash_acct)
        _login(client, 'acc_cd')
        resp = client.get('/journals/cd/export?mode=custom&date_from=2026-10-01&date_to=2026-10-31')
        ws = load_workbook(io.BytesIO(resp.data)).active
        assert (ws['B6'].value, ws['C6'].value, ws['E6'].value) == (
            '1672', '3596872', '[VOIDED] Payment for October')


class TestCDVListDownloadJournal:
    """The CDV list's Download Journal button sits beside the From / To boxes
    and downloads the period those boxes name (owner, 21 Oct 2026). Before,
    it was a bare link in the card header and always gave the current month."""

    @staticmethod
    def _filter_form(html):
        import re
        m = re.search(r'<form[^>]*class="cdv-filter-bar"[^>]*>(.*?)</form>', html, re.S)
        assert m, 'CDV filter form not found'
        return m.group(1)

    def test_link_carries_the_from_and_to_dates(self, client, accountant, branch):
        _login(client, 'acc_cd')
        resp = client.get('/cash-disbursements?date_from=2026-10-01&date_to=2026-10-31')
        assert resp.status_code == 200
        assert (b'/journals/cd/export?mode=custom&amp;date_from=2026-10-01&amp;date_to=2026-10-31'
                in resp.data)

    @staticmethod
    def _this_month():
        import calendar
        from app.utils import ph_now
        today = ph_now().date()
        last = calendar.monthrange(today.year, today.month)[1]
        return today.replace(day=1).isoformat(), today.replace(day=last).isoformat()

    def test_boxes_default_to_the_first_and_last_day_of_this_month(self, client, accountant, branch):
        """Owner, 22 Oct 2026: the From / To boxes open on BOM and EOM, not the whole year."""
        bom, eom = self._this_month()
        _login(client, 'acc_cd')
        form = self._filter_form(client.get('/cash-disbursements').get_data(as_text=True))
        assert f'name="date_from" value="{bom}"' in form
        assert f'name="date_to" value="{eom}"' in form

    def test_link_carries_the_default_dates_the_boxes_show(self, client, accountant, branch):
        bom, eom = self._this_month()
        _login(client, 'acc_cd')
        resp = client.get('/cash-disbursements')
        assert (f'/journals/cd/export?mode=custom&amp;date_from={bom}&amp;date_to={eom}'
                .encode() in resp.data)

    def test_list_offers_no_excel_or_csv_export(self, client, accountant, branch):
        """Owner, 22 Oct 2026: Export Excel / CSV are redundant for now and come off
        the list. The routes stay so the buttons can come back."""
        _login(client, 'acc_cd')
        html = client.get('/cash-disbursements').get_data(as_text=True)
        assert '/cash-disbursements/export/' not in html
        assert 'Export Excel' not in html
        assert 'Export CSV' not in html

    def test_default_list_leaves_out_an_earlier_month(self, client, accountant, branch,
                                                      cash_acct, db_session):
        from datetime import timedelta
        from app.cash_disbursements.models import CashDisbursementVoucher
        bom, _ = self._this_month()
        earlier = date.fromisoformat(bom) - timedelta(days=1)
        for number, when in (('CDV-THIS-MONTH', date.fromisoformat(bom)), ('CDV-LAST-MONTH', earlier)):
            db.session.add(CashDisbursementVoucher(
                cdv_number=number, cdv_date=when, branch_id=branch.id, cash_account_id=cash_acct.id,
                vendor_name='Test Payee', payment_method='cash', status='draft'))
        db.session.commit()
        _login(client, 'acc_cd')
        html = client.get('/cash-disbursements').get_data(as_text=True)
        assert 'CDV-THIS-MONTH' in html
        assert 'CDV-LAST-MONTH' not in html
        # An explicit range still reaches back.
        html = client.get(f'/cash-disbursements?date_from={earlier.isoformat()}&date_to={bom}').get_data(as_text=True)
        assert 'CDV-LAST-MONTH' in html

    def test_button_sits_right_after_the_to_date(self, client, accountant, branch):
        import re
        _login(client, 'acc_cd')
        html = client.get('/cash-disbursements?date_from=2026-10-01&date_to=2026-10-31').get_data(as_text=True)
        form = self._filter_form(html)
        to_box = form.index('name="date_to"')
        download = re.search(r'<a [^>]*id="journal-download"', form).start()
        filter_btn = form.index('type="submit"')
        assert to_box < download < filter_btn
        # Nothing else stands between the To box and the button.
        between = form[to_box:download]
        assert not re.search(r'<(input|select|button|a)\b', between)

    def test_button_appears_once_and_not_in_the_card_header(self, client, accountant, branch):
        _login(client, 'acc_cd')
        html = client.get('/cash-disbursements').get_data(as_text=True)
        assert html.count('>Download Journal</a>') == 1
        assert 'Download Journal' in self._filter_form(html)

    def test_link_downloads_exactly_that_period(self, client, accountant, branch,
                                                cash_acct, expense_acct, db_session):
        import html as html_lib
        import io
        import re
        from openpyxl import load_workbook
        _disbursement_je(branch.id, date(2026, 10, 15), 'CD-IN-RANGE',
                         cash_acct, expense_acct, 1200)
        _disbursement_je(branch.id, date(2026, 11, 2), 'CD-OUT-OF-RANGE',
                         cash_acct, expense_acct, 3400)
        _login(client, 'acc_cd')
        page = client.get('/cash-disbursements?date_from=2026-10-01&date_to=2026-10-31').get_data(as_text=True)
        href = re.search(r'<a href="([^"]+)"\s+id="journal-download"', page).group(1)
        resp = client.get(html_lib.unescape(href))
        assert resp.status_code == 200
        assert 'CD-Journal-2026-10-01_2026-10-31.xlsx' in resp.headers['Content-Disposition']
        ws = load_workbook(io.BytesIO(resp.data)).active
        text = ' '.join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
        assert 'From October 01 to 31, 2026' in text
        assert 'CD-IN-RANGE' in text
        assert 'CD-OUT-OF-RANGE' not in text
