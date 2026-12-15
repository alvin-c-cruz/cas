"""CHQ-DUP: a check number already on another voucher of the same bank account gives a clear message.

Seen on a live book, 14 Dec 2026: saving a check number on a CDV gave only "An unexpected error occurred
while updating the CDV". The check was already on another draft CDV of the same bank account.
Work order: app-docs/bug-reports/2026-12-15-cdv-duplicate-check-message.md beside the checkout.
"""
import pytest

from app import db
from app.accounts.models import Account
from app.cash_disbursements.models import CashDisbursementVoucher
from tests.integration.test_cdv_check_date_default import _post, _saved, book  # noqa: F401 (fixture)

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

GENERIC = b'An unexpected error occurred while updating the CDV'


def _other_bank(db_session):
    a = Account(code='111099', name='Cash in Bank - Other', account_type='Asset',
                normal_balance='debit', is_active=True)
    db_session.add(a)
    db_session.commit()
    return a


class TestEditingInADuplicateCheck:
    def test_names_the_other_voucher_and_its_status(self, client, book):
        _post(client, '/cash-disbursements/create', *book, cdv_number='9026E', check_number='5000048')
        _post(client, '/cash-disbursements/create', *book, cdv_number='9028E', check_number='')
        cdv = _saved('9028E')
        assert _saved('9026E').status == 'draft'

        resp = _post(client, f'/cash-disbursements/{cdv.id}/edit', *book, cdv_number='9028E',
                     check_number='5000048', row_version=cdv.row_version)

        assert resp.status_code == 200
        assert GENERIC not in resp.data
        assert (b'Check number &#34;5000048&#34; is already used on 9026E (draft) for this cash/bank account.'
                in resp.data)

    def test_keeps_the_form_filled_and_saves_nothing(self, client, book):
        _post(client, '/cash-disbursements/create', *book, cdv_number='9026E', check_number='5000048')
        _post(client, '/cash-disbursements/create', *book, cdv_number='9028E', check_number='5000047')
        cdv = _saved('9028E')

        resp = _post(client, f'/cash-disbursements/{cdv.id}/edit', *book, cdv_number='9028E',
                     check_number='5000048', notes='Typed on the edit form', row_version=cdv.row_version)

        assert b'value="5000048"' in resp.data
        assert b'Typed on the edit form' in resp.data
        assert _saved('9028E').check_number == '5000047'
        assert _saved('9026E').check_number == '5000048'

    def test_same_check_on_another_bank_account_still_saves(self, client, db_session, book):
        vendor, cash, exp = book
        other = _other_bank(db_session)
        _post(client, '/cash-disbursements/create', vendor, other, exp, cdv_number='9084',
              check_number='5000046')
        _post(client, '/cash-disbursements/create', *book, cdv_number='9024E', check_number='')
        cdv = _saved('9024E')

        resp = _post(client, f'/cash-disbursements/{cdv.id}/edit', *book, cdv_number='9024E',
                     check_number='5000046', row_version=cdv.row_version)

        assert resp.status_code == 200
        assert GENERIC not in resp.data
        assert _saved('9024E').check_number == '5000046'


class TestCreatingWithADuplicateCheck:
    def test_names_the_other_voucher_and_its_status(self, client, book):
        _post(client, '/cash-disbursements/create', *book, cdv_number='9026E', check_number='5000048')

        resp = _post(client, '/cash-disbursements/create', *book, cdv_number='9029E',
                     check_number='5000048')

        assert resp.status_code == 200
        assert (b'Check number &#34;5000048&#34; is already used on 9026E (draft) for this cash/bank account.'
                in resp.data)
        assert CashDisbursementVoucher.query.filter_by(cdv_number='9029E').first() is None
        db.session.rollback()
