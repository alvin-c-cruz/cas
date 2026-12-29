"""SLIP-NEW task 2: the slip page, the payees and the vouchers read the forms from the table.

Design approved 8 Dec 2026 ("SN-OK A"), app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md,
section 5: the picker lists the active forms; the default comes from each record's bank names, matched as
before; a voucher whose saved form was retired still opens on it, marked "(retired)", so a reprint matches;
a payee whose chosen form was retired follows its bank name, with a notice, never quietly.
"""
import re

import pytest

from app import db
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import DepositSlipForm
from tests.integration.test_cd_check_print import _check_cdv, _open

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

CBC, BDO, MB = 'chinabank_bnk108', 'bdo_v062019', 'metrobank_mb_i_dep_i'


def _metrobank(active=True):
    f = DepositSlipForm(key=MB, name='Metrobank Deposit Slip (MB-I-DEP-I)', bank_names='METROBANK,MBTC,METROPOLITAN',
                        width_mm=215.2, height_mm=104.8, digit_boxes=13, is_active=active,
                        fields='account_name,account_boxes,check_bank,check_number,check_amount,total_amount,total_deposit')
    db.session.add(f)
    db.session.commit()
    return f


def _retire(key):
    db.session.query(DepositSlipForm).filter_by(key=key).one().is_active = False
    db.session.commit()


def _slip(client, cdv, query=''):
    return client.get(f'/cash-disbursements/{cdv.id}/deposit-slip{query}')


def _notice(html):
    m = re.search(r'<div class="ds-notice[^"]*"[^>]*>(.*?)</div>', html, re.S)
    return m.group(1).strip() if m else None


def _options(html):
    m = re.search(r'<select id="dsForm"[^>]*>(.*?)</select>', html, re.S)
    assert m, 'the form picker is not rendered'
    return re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', m.group(1))


class TestRegistry:

    def test_active_forms_in_the_order_they_were_made(self, db_session):
        _metrobank()
        assert [f.key for f in ds.active_forms()] == [CBC, BDO, MB]
        _retire(BDO)
        assert [f.key for f in ds.active_forms()] == [CBC, MB]
        assert ds.get_form(BDO).key == BDO and ds.get_form('nope') is None

    @pytest.mark.parametrize('bank', ['METROBANK', 'Metrobank - Ortigas', 'MBTC', 'Metropolitan Bank'])
    def test_a_new_forms_bank_names_set_the_default(self, db_session, bank):
        _metrobank()
        assert ds.form_for_bank(bank) == MB

    def test_the_old_banks_still_match(self, db_session):
        assert ds.form_for_bank('China Bank') == CBC and ds.form_for_bank('Banco de Oro') == BDO
        assert ds.form_for_bank('BPI') is None and ds.form_for_bank('') is None

    def test_a_retired_form_is_no_bank_default(self, db_session):
        _metrobank(active=False)
        assert ds.form_for_bank('METROBANK') is None

    def test_no_bank_starts_on_the_first_active_form(self, db_session):
        assert ds.default_form_for('') == CBC
        _retire(CBC)
        assert ds.default_form_for('') == BDO

    def test_a_payees_retired_form_follows_the_bank_with_a_notice(self, db_session):
        _metrobank(active=False)
        key, notice = ds.pick_form(MB, 'BDO Unibank', payee='vendor')
        assert key == BDO
        assert 'Metrobank Deposit Slip (MB-I-DEP-I)' in notice and 'retired' in notice

    def test_picker_lists_active_forms_and_the_current_retired_one(self, db_session):
        _metrobank(active=False)
        assert ds.picker_forms(None) == [(CBC, 'Chinabank Check Deposit Slip (BNK-108)'),
                                         (BDO, 'BDO Check Transaction Slip (V062019)')]
        assert ds.picker_forms(MB)[-1] == (MB, 'Metrobank Deposit Slip (MB-I-DEP-I) (retired)')


class TestTheSlipPage:

    def test_the_picker_offers_a_new_form(self, client, db_session, admin_user, main_branch):
        _metrobank()
        cdv = _check_cdv(db_session, main_branch)
        cdv.vendor.bank_name = 'Metrobank'
        db.session.commit()
        _open(client, main_branch)
        html = _slip(client, cdv).get_data(as_text=True)
        assert [k for k, _ in _options(html)] == [CBC, BDO, MB]
        assert re.search(r'<option value="%s"[^>]*selected' % MB, html)

    def test_a_vouchers_saved_retired_form_still_opens_marked_retired(
            self, client, db_session, admin_user, main_branch):
        _metrobank()
        cdv = _check_cdv(db_session, main_branch)
        cdv.slip_form = MB
        db.session.commit()
        _retire(MB)
        _open(client, main_branch)
        resp = _slip(client, cdv)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert re.search(r'<option value="%s"[^>]*selected[^>]*>Metrobank Deposit Slip \(MB-I-DEP-I\) \(retired\)' % MB,
                         html)

    def test_a_retired_form_asked_for_by_url_is_not_found(self, client, db_session, admin_user, main_branch):
        _metrobank(active=False)
        cdv = _check_cdv(db_session, main_branch)
        _open(client, main_branch)
        assert _slip(client, cdv, f'?form={MB}').status_code == 404

    def test_a_vendors_retired_form_opens_on_the_bank_with_a_notice(
            self, client, db_session, admin_user, main_branch):
        _metrobank()
        cdv = _check_cdv(db_session, main_branch)
        cdv.vendor.bank_name = 'BDO'
        cdv.vendor.deposit_slip_form = MB
        db.session.commit()
        _retire(MB)
        _open(client, main_branch)
        html = _slip(client, cdv).get_data(as_text=True)
        assert re.search(r'<option value="%s"[^>]*selected' % BDO, html)
        assert 'retired' in (_notice(html) or '')

    def test_saving_a_new_forms_layout_is_allowed(self, client, db_session, admin_user, main_branch):
        _metrobank()
        _open(client, main_branch)
        resp = client.post(f'/cash-disbursements/deposit-slip-layout/{MB}', json={})
        assert resp.status_code == 200 and resp.get_json()['ok'] is True
        assert client.post('/cash-disbursements/deposit-slip-layout/nope', json={}).status_code == 404


class TestPayeePickers:

    def test_the_vendor_form_lists_active_forms_and_its_retired_one(
            self, client, db_session, admin_user, main_branch):
        from tests.integration.test_vendor_views import make_vat_category, make_vendor
        _metrobank()
        make_vat_category(db_session)
        vendor = make_vendor(db_session, code='DS010', name='Retired Slip')
        vendor.deposit_slip_form = MB
        db.session.commit()
        _retire(MB)
        _open(client, main_branch)
        html = client.get(f'/vendors/{vendor.id}/edit').get_data(as_text=True)
        m = re.search(r'<select[^>]*name="deposit_slip_form"[^>]*>(.*?)</select>', html, re.S)
        assert m
        assert re.findall(r'<option[^>]*value="([^"]*)"', m.group(1)) == ['', CBC, BDO, MB]
        assert 'Metrobank Deposit Slip (MB-I-DEP-I) (retired)' in m.group(1)

    def test_the_vendor_form_refuses_a_retired_form_it_did_not_have(
            self, client, db_session, admin_user, main_branch):
        from app.vendors.models import Vendor
        from tests.integration.test_vendor_views import make_vat_category
        _metrobank(active=False)
        make_vat_category(db_session)
        _open(client, main_branch)
        client.post('/vendors/create', data={'code': 'DS011', 'name': 'New Slip', 'payment_terms': 'Net 30',
                                             'default_vat_category': 'V12DG', 'is_active': '1',
                                             'deposit_slip_form': MB}, follow_redirects=True)
        assert Vendor.query.filter_by(code='DS011').first() is None

    def test_the_employee_form_lists_a_new_form(self, client, db_session, admin_user, main_branch):
        _metrobank()
        _open(client, main_branch)
        html = client.get('/employees/create').get_data(as_text=True)
        m = re.search(r'<select[^>]*name="deposit_slip_form"[^>]*>(.*?)</select>', html, re.S)
        assert m and f'value="{MB}"' in m.group(1)
