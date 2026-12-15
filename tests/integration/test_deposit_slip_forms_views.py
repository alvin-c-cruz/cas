"""SLIP-NEW task 4: the Deposit Slip Forms screen (full access only).

Design approved 8 Dec 2026 ("SN-OK A"), app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md,
section 3: create (name, bank names, size, fields, boxes), edit (the key never changes), deactivate and
reactivate, delete only a form nothing has used; every one of them audited, old to new (module
`deposit_slip_form`). HS-8: a full-access user marks a form test-printed. HS-9: a feed note per form.
"""
import json

import pytest

from app import db
from app.audit.models import AuditLog
from app.deposit_slip_forms.models import DepositSlipForm
from tests.integration.test_cd_check_print import _check_cdv, _open

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

CBC = 'chinabank_bnk108'


def _post(**extra):
    data = {'name': 'Metrobank Deposit Slip (MB-I-DEP-I)', 'bank_names': 'Metrobank, mbtc , METROPOLITAN',
            'width_mm': '215.2', 'height_mm': '104.8', 'digit_boxes': '13', 'feed_note': '',
            'fields': ['account_name', 'account_boxes', 'check_bank', 'check_number', 'check_amount',
                       'total_amount', 'total_deposit']}
    data.update(extra)
    return data


def _audits(action=None):
    q = AuditLog.query.filter_by(module='deposit_slip_form')
    if action:
        q = q.filter_by(action=action)
    return q.order_by(AuditLog.id).all()


def _made(client, **extra):
    client.post('/deposit-slip-forms/create', data=_post(**extra), follow_redirects=True)
    return DepositSlipForm.query.filter(DepositSlipForm.key.notin_([CBC, 'bdo_v062019'])).order_by(
        DepositSlipForm.id.desc()).first()


class TestTheGate:

    @pytest.mark.parametrize('method, url', [
        ('get', '/deposit-slip-forms/'), ('get', '/deposit-slip-forms/create'), ('post', '/deposit-slip-forms/create'),
        ('get', '/deposit-slip-forms/1/edit'), ('post', '/deposit-slip-forms/1/edit'),
        ('post', '/deposit-slip-forms/1/active'), ('post', '/deposit-slip-forms/1/delete'),
        ('post', '/deposit-slip-forms/1/test-printed'),
    ])
    def test_staff_are_turned_away(self, client, db_session, staff_user, main_branch, method, url):
        staff_user.set_branches([main_branch]); db_session.commit()
        _open(client, main_branch, u=staff_user.username, p='staff123')
        resp = getattr(client, method)(url, data=_post())
        assert resp.status_code == 302 and '/deposit-slip-forms' not in resp.headers['Location']
        assert DepositSlipForm.query.count() == 2 and db.session.get(DepositSlipForm, 1).is_active


class TestCreate:

    def test_create_makes_the_key_from_the_name_and_audits(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        f = _made(client)
        assert f is not None, 'the form was not created'
        assert f.key == 'metrobank_deposit_slip_mb_i_de' and len(f.key) <= 30
        assert f.bank_name_list() == ['METROBANK', 'MBTC', 'METROPOLITAN']
        assert (f.width_mm, f.height_mm, f.digit_boxes) == (215.2, 104.8, 13)
        assert f.field_list() == ['account_name', 'account_boxes', 'total_amount', 'total_deposit', 'check_bank',
                                  'check_number', 'check_amount']       # FIELD_KEYS order
        assert f.is_active and not f.test_printed and f.created_by_id == admin_user.id
        row = _audits('create')[-1]
        assert row.record_id == f.id and 'METROBANK' in row.new_values

    def test_a_taken_key_gets_a_number(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        first = _made(client)
        second = _made(client)
        assert second.id != first.id and second.key == 'metrobank_deposit_slip_mb_i_2'

    @pytest.mark.parametrize('extra, message', [
        ({'name': ''}, 'Name is required.'),
        ({'width_mm': '30'}, 'Width must be 50 to 216 mm.'),
        ({'height_mm': '300'}, 'Height must be 30 to 279.4 mm.'),
        ({'digit_boxes': '21'}, 'Boxes must be 0 to 20.'),
        ({'fields': []}, 'Tick at least one field.'),
        ({'fields': ['account_boxes'], 'digit_boxes': '0'}, 'Set how many account-number boxes the form has.'),
    ])
    def test_bad_entries_are_refused(self, client, db_session, admin_user, main_branch, extra, message):
        _open(client, main_branch)
        html = client.post('/deposit-slip-forms/create', data=_post(**extra)).get_data(as_text=True)
        assert message in html
        assert DepositSlipForm.query.count() == 2


class TestEdit:

    def test_edit_keeps_the_key_and_audits_old_to_new(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        f = _made(client)
        key = f.key
        client.post(f'/deposit-slip-forms/{f.id}/edit',
                    data=_post(name='Metrobank Slip', digit_boxes='12', feed_note='Face up, logo first.'),
                    follow_redirects=True)
        db.session.refresh(f)
        assert f.key == key and f.name == 'Metrobank Slip' and f.digit_boxes == 12
        assert f.feed_note == 'Face up, logo first.'
        row = _audits('update')[-1]
        assert 'Metrobank Deposit Slip (MB-I-DEP-I)' in row.old_values and 'Metrobank Slip' in row.new_values

    def test_the_edit_page_shows_the_key_and_the_ticks(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = client.get('/deposit-slip-forms/1/edit').get_data(as_text=True)
        assert CBC in html and 'Chinabank Check Deposit Slip (BNK-108)' in html
        assert 'value="deposit_date" checked' in html or 'checked value="deposit_date"' in html


class TestActiveAndDelete:

    def test_deactivate_and_reactivate_are_audited(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        client.post('/deposit-slip-forms/2/active', follow_redirects=True)
        assert not db.session.get(DepositSlipForm, 2).is_active
        client.post('/deposit-slip-forms/2/active', follow_redirects=True)
        assert db.session.get(DepositSlipForm, 2).is_active
        assert [r.action for r in _audits()] == ['deactivate', 'reactivate']

    def test_an_unused_form_can_be_deleted_with_a_snapshot(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        f = _made(client)
        fid = f.id
        client.post(f'/deposit-slip-forms/{fid}/delete', follow_redirects=True)
        assert db.session.get(DepositSlipForm, fid) is None
        row = _audits('delete')[-1]
        assert row.record_id == fid and 'METROBANK' in row.old_values

    @pytest.mark.parametrize('use', ['vendor', 'cdv', 'print'])
    def test_a_used_form_cannot_be_deleted(self, client, db_session, admin_user, main_branch, use):
        cdv = _check_cdv(db_session, main_branch)
        _open(client, main_branch)
        f = _made(client)
        if use == 'vendor':
            cdv.vendor.deposit_slip_form = f.key
        elif use == 'cdv':
            cdv.slip_form = f.key
        else:
            db.session.add(AuditLog(module='cash_receipts', action='print_deposit_slip', record_id=9,
                                    notes=f'check 123 / {f.key}'))
        db.session.commit()
        html = client.post(f'/deposit-slip-forms/{f.id}/delete', follow_redirects=True).get_data(as_text=True)
        assert db.session.get(DepositSlipForm, f.id) is not None
        assert 'has been used, so it can only be deactivated' in html
        assert _audits('delete') == []

    def test_the_list_shows_how_much_each_form_is_used(self, client, db_session, admin_user, main_branch):
        cdv = _check_cdv(db_session, main_branch)
        cdv.slip_form = CBC
        cdv.vendor.deposit_slip_form = CBC
        db.session.commit()
        _open(client, main_branch)
        html = client.get('/deposit-slip-forms/').get_data(as_text=True)
        assert 'Chinabank Check Deposit Slip (BNK-108)' in html and 'BDO Check Transaction Slip (V062019)' in html
        assert 'data-used="1 voucher, 1 payee"' in html


class TestTestPrinted:

    def test_marking_records_who_and_when_and_audits(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        f = _made(client)
        client.post(f'/deposit-slip-forms/{f.id}/test-printed', follow_redirects=True)
        db.session.refresh(f)
        assert f.test_printed and f.test_printed_by == 'admin' and f.test_printed_at is not None
        client.post(f'/deposit-slip-forms/{f.id}/test-printed', follow_redirects=True)
        db.session.refresh(f)
        assert not f.test_printed and f.test_printed_by is None
        assert [r.action for r in _audits() if r.action != 'create'] == ['mark_test_printed', 'clear_test_printed']


class TestLinks:

    def test_the_slip_page_links_to_the_forms_for_full_access(self, client, db_session, admin_user, main_branch):
        cdv = _check_cdv(db_session, main_branch)
        _open(client, main_branch)
        html = client.get(f'/cash-disbursements/{cdv.id}/deposit-slip').get_data(as_text=True)
        assert 'href="/deposit-slip-forms/"' in html

    def test_the_vendor_form_links_to_the_forms(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = client.get('/vendors/create').get_data(as_text=True)
        assert 'href="/deposit-slip-forms/"' in html
