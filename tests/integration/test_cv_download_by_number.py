"""CV-ORD A (owner, typed in the root Mon 28 Dec 2026 ~16:25): the downloaded CV journal is sorted by CV number,
lowest first, in both CORP and EXTRA.

As put to him: "CV-ORD: how should the downloaded CV file be sorted? A (my pick): by CV number, lowest first, in both
CORP and EXTRA / B: by date, then by CV number within each date / C: leave it as it is". He answered "A (my pick)".

Before: the rows ran by date, then by the journal-entry number (the order each CV's entry was saved), and a voided
CV by its number as text. The numbers are compared as numbers (999 before 1000, 1370E by its digits); voided and
cancelled CVs take their place in the number order; contents, period and totals stay the same. Only the download
changes: View Journal and Print keep their order (a separate question to him).

October 2026 below, five CVs whose date order, text order and number order all differ:
    CV    date     entry number   status
    1000  1 Oct    JE-2026-0003   posted
    1002  5 Oct    JE-2026-0001   draft
    999   20 Oct   JE-2026-0002   posted
    1001  25 Oct   (none)         voided
    998   30 Oct   JE-2026-0004   cancelled (out of the books)
by number: 998, 999, 1000, 1001, 1002. By date (the old order): 1000, 1002, 999, 1001, 998. As text: 1000, 1001,
1002, 998, 999.
"""
import io
import re
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from app import db
from app.journal_entries.models import JournalEntry, JournalEntryLine
from tests.integration.test_cd_journal_views import (branch, accountant, cash_acct, expense_acct,  # noqa: F401
                                                      _login, _voided_cdv)

pytestmark = [pytest.mark.journals, pytest.mark.integration, pytest.mark.cash_disbursements]

OCT = '/journals/cd/export?mode=month&year=2026&month=10'


def _je(branch_id, entry_date, cv_number, entry_number, cash_acct, expense_acct, amount, status='posted'):
    je = JournalEntry(entry_number=entry_number, entry_date=entry_date, description='Test disbursement',
                      reference=cv_number, entry_type='disbursement', branch_id=branch_id, status=status,
                      is_balanced=True, total_debit=Decimal(amount), total_credit=Decimal(amount))
    db.session.add(je)
    db.session.flush()
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=1, account_id=expense_acct.id,
                                    debit_amount=Decimal(amount), credit_amount=Decimal('0')))
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=2, account_id=cash_acct.id,
                                    debit_amount=Decimal('0'), credit_amount=Decimal(amount)))
    db.session.commit()
    return je


def _october(branch, cash_acct, expense_acct, suffix=''):
    n = lambda base: f'{base}{suffix}'                                        # noqa: E731
    _je(branch.id, date(2026, 10, 1), n(1000), f'JE-2026-0003{suffix}', cash_acct, expense_acct, '100.00')
    _je(branch.id, date(2026, 10, 5), n(1002), f'JE-2026-0001{suffix}', cash_acct, expense_acct, '200.00',
        status='draft')
    _je(branch.id, date(2026, 10, 20), n(999), f'JE-2026-0002{suffix}', cash_acct, expense_acct, '300.00')
    _voided_cdv(branch.id, n(1001), date(2026, 10, 25), cash_acct)
    _je(branch.id, date(2026, 10, 30), n(998), f'JE-2026-0004{suffix}', cash_acct, expense_acct, '400.00',
        status='cancelled')


def _numbers(ws):
    """The No. column (B) of the journal rows, from row 6 down to the blank row before Total."""
    out = []
    for row in ws.iter_rows(min_row=6):
        if row[0].value is None and row[1].value is None:
            break
        out.append(row[1].value)
    return out


def _download(client):
    resp = client.get(OCT)
    assert resp.status_code == 200
    return load_workbook(io.BytesIO(resp.data)).active


class TestTheDownloadRunsByCvNumber:

    def test_corp_numbers_lowest_first_compared_as_numbers(self, client, accountant, branch, cash_acct,
                                                           expense_acct, db_session):
        _october(branch, cash_acct, expense_acct)
        _login(client, 'acc_cd')
        assert _numbers(_download(client)) == ['998', '999', '1000', '1001', '1002']

    def test_extra_numbers_by_their_digits(self, client, accountant, branch, cash_acct, expense_acct,
                                           db_session):
        _october(branch, cash_acct, expense_acct, suffix='E')
        _login(client, 'acc_cd')
        assert _numbers(_download(client)) == ['998E', '999E', '1000E', '1001E', '1002E']

    def test_the_rows_and_the_totals_are_the_same_as_before(self, client, accountant, branch, cash_acct,
                                                            expense_acct, db_session):
        """Each row keeps its own date, status and amounts; only their order changes. The Total row is the same."""
        _october(branch, cash_acct, expense_acct)
        _login(client, 'acc_cd')
        ws = _download(client)
        rows = {r[1].value: [c.value for c in r] for r in ws.iter_rows(min_row=6, max_row=10)}
        assert rows['1000'][0] == '01-Oct-2026' and rows['1000'][-3:] == [-100, 100, 'Yes']
        assert rows['1002'][0] == '05-Oct-2026' and rows['1002'][-3:] == [-200, 200, 'No']      # draft
        assert rows['999'][0] == '20-Oct-2026' and rows['999'][-3:] == [-300, 300, 'Yes']
        assert rows['1001'][0] == '25-Oct-2026' and rows['1001'][-3:] == [None, None, 'No']     # voided
        assert rows['998'][0] == '30-Oct-2026' and rows['998'][5:7] == [None, None]             # cancelled
        assert all(c.value is None for c in ws[11])
        assert (ws['A12'].value, ws['F12'].value, ws['G12'].value) == ('Total', '=SUM(F5:F11)', '=SUM(G5:G11)')


class TestTheScreenKeepsItsOrder:
    """He was asked about the downloaded file only: View Journal and Print stay in date order for now."""

    @pytest.mark.parametrize('path', ['/journals/cd?mode=month&year=2026&month=10',
                                      '/journals/cd/print?mode=month&year=2026&month=10'])
    def test_view_and_print_still_run_by_date(self, client, accountant, branch, cash_acct, expense_acct,
                                              db_session, path):
        _october(branch, cash_acct, expense_acct)
        _login(client, 'acc_cd')
        html = client.get(path).get_data(as_text=True)
        found = {n: re.search(rf'>\s*{n}\s*<', html) for n in ('1000', '1002', '999', '1001', '998')}
        assert all(found.values()), found
        at = {n: m.start() for n, m in found.items()}
        assert at['1000'] < at['1002'] < at['999'] < at['1001'] < at['998'], at


class TestTheNumberKey:

    def test_numbers_compare_as_numbers_and_blanks_go_last(self):
        from app.journals.doc_order import document_number_key as k
        given = ['1000', '', '999', '1370E', '0998', None, '1369E', '10000', ' 1001 ']
        assert sorted(given, key=k) == ['0998', '999', '1000', ' 1001 ', '1369E', '1370E', '10000', '', None]

    def test_mixed_prefixes_never_raise(self):
        from app.journals.doc_order import document_number_key as k
        given = ['CV-2026-0010', 'CV-2026-0009', 'A1', '12', 'x']
        assert sorted(given, key=k) == ['12', 'A1', 'CV-2026-0009', 'CV-2026-0010', 'x']
