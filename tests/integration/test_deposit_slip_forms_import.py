"""SLIP-NEW task 6: export and import on the Deposit Slip Forms screen (HS-10), full access only.

Spec app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, Revision 1: "an imported file is
sanitized like a save, needs full access, and is audited". The import screen reads the file and shows each form as
new or as replacing a form; nothing happens until a form is ticked. A file is never stored (owner rule, 21/23 Oct
2026: nothing stores uploaded files): the read text rides in the confirm form.
"""
import io
import json

import pytest

from app import db
from app.audit.models import AuditLog
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import DepositSlipForm
from tests.integration.test_cd_check_print import _open
from tests.unit.test_deposit_slip_transfer import SPEC_EXAMPLE, XS

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

MB = 'metrobank_mb_i_dep_i'
CBC = 'chinabank_bnk108'


def _audits(action):
    return AuditLog.query.filter_by(module='deposit_slip_form', action=action).order_by(AuditLog.id).all()


def _read(client, text):
    return client.post('/deposit-slip-forms/import', data={'step': 'read', 'file': (io.BytesIO(text.encode()), 'x.json')},
                       content_type='multipart/form-data', follow_redirects=True)


def _apply(client, text, **picks):
    return client.post('/deposit-slip-forms/import', data=dict({'step': 'apply', 'payload': text}, **picks),
                       follow_redirects=True)


def _as(text, **changes):
    data = json.loads(text)
    data['forms'][0].update(changes)
    return json.dumps(data)


class TestTheGate:

    @pytest.mark.parametrize('method, url', [
        ('get', '/deposit-slip-forms/1/export'), ('get', '/deposit-slip-forms/export'),
        ('get', '/deposit-slip-forms/import'), ('post', '/deposit-slip-forms/import'),
    ])
    def test_staff_are_turned_away(self, client, db_session, staff_user, main_branch, method, url):
        staff_user.set_branches([main_branch]); db_session.commit()
        _open(client, main_branch, u=staff_user.username, p='staff123')
        resp = getattr(client, method)(url, data={'step': 'apply', 'payload': SPEC_EXAMPLE, 'take_0': 'on'})
        assert resp.status_code == 302 and '/deposit-slip-forms' not in resp.headers['Location']
        assert DepositSlipForm.query.count() == 2


class TestExport:

    def test_one_form_downloads_as_its_file_and_is_audited(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        resp = client.get('/deposit-slip-forms/1/export')
        assert resp.status_code == 200 and resp.mimetype == 'application/json'
        assert 'attachment' in resp.headers['Content-Disposition']
        assert 'chinabank_bnk108.deposit-slip-form.json' in resp.headers['Content-Disposition']
        data = json.loads(resp.get_data(as_text=True))
        assert data['format'] == 'deposit-slip-form' and [f['key'] for f in data['forms']] == [CBC]
        assert data['forms'][0]['fields']['deposit_date'] == {'x_mm': 11.11, 'top_mm': 16.14, 'width_mm':
                                                              data['forms'][0]['fields']['deposit_date']['width_mm'],
                                                              'align': 'left', 'font_pt': 10.0, 'bold': True}
        (row,) = _audits('export')
        assert row.record_id == 1 and CBC in row.notes

    def test_export_all_takes_the_active_forms_only(self, client, db_session, admin_user, main_branch):
        db.session.get(DepositSlipForm, 2).is_active = False
        db.session.commit()
        _open(client, main_branch)
        resp = client.get('/deposit-slip-forms/export')
        assert 'deposit-slip-forms.json' in resp.headers['Content-Disposition'] or \
            'chinabank_bnk108.deposit-slip-form.json' in resp.headers['Content-Disposition']
        assert [f['key'] for f in json.loads(resp.get_data(as_text=True))['forms']] == [CBC]
        assert len(_audits('export')) == 1


class TestImport:

    def test_reading_shows_the_forms_and_changes_nothing(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = _read(client, SPEC_EXAMPLE).get_data(as_text=True)
        assert 'Metrobank Deposit Slip (MB-I-DEP-I)' in html and 'New form' in html
        assert 'name="take_0"' in html and 'checked' not in html.split('name="take_0"')[1].split('>')[0]
        assert DepositSlipForm.query.count() == 2 and _audits('import') == []

    def test_a_ticked_form_comes_in_not_test_printed_with_its_layout(self, client, db_session, admin_user,
                                                                     main_branch):
        _open(client, main_branch)
        _apply(client, SPEC_EXAMPLE, take_0='on', how_0='new')
        f = DepositSlipForm.query.filter_by(key=MB).one()
        assert f.name == 'Metrobank Deposit Slip (MB-I-DEP-I)' and f.digit_boxes == 13 and f.is_active
        assert not f.test_printed and f.created_by_id == admin_user.id
        lay = ds.get_layout(MB)
        assert lay['account_boxes']['xs_mm'] == XS and lay['page']['nudge']['rotate_deg'] == -0.93
        (row,) = _audits('import')
        assert row.record_id == f.id and row.old_values is None and 'xs_mm' in row.new_values

    def test_an_unticked_form_does_not_come_in(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = _apply(client, SPEC_EXAMPLE).get_data(as_text=True)
        assert 'Nothing was imported: no form was ticked.' in html
        assert DepositSlipForm.query.count() == 2 and _audits('import') == []

    def test_a_taken_key_offers_replace_and_replaces_in_place(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        text = _as(SPEC_EXAMPLE, key=CBC, name='Chinabank Slip, Recalibrated')
        html = _read(client, text).get_data(as_text=True)
        assert 'Replaces &#34;Chinabank Check Deposit Slip (BNK-108)&#34;' in html or \
            'Replaces "Chinabank Check Deposit Slip (BNK-108)"' in html
        _apply(client, text, take_0='on', how_0='replace')
        f = db.session.get(DepositSlipForm, 1)
        assert f.key == CBC and f.name == 'Chinabank Slip, Recalibrated' and not f.test_printed
        assert DepositSlipForm.query.count() == 2
        (row,) = _audits('import')
        assert 'Chinabank Check Deposit Slip (BNK-108)' in row.old_values

    def test_a_taken_key_can_come_in_as_a_new_form(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        _apply(client, _as(SPEC_EXAMPLE, key=CBC), take_0='on', how_0='new')
        assert DepositSlipForm.query.filter_by(key='chinabank_bnk108_2').one().name == \
            'Metrobank Deposit Slip (MB-I-DEP-I)'
        assert db.session.get(DepositSlipForm, 1).name == 'Chinabank Check Deposit Slip (BNK-108)'

    def test_a_refused_file_says_why_and_changes_nothing(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = _read(client, json.dumps({'format': 'deposit-slip-form', 'version': 2, 'forms': []})) \
            .get_data(as_text=True)
        assert 'This file is version 2; CAS reads version 1. Nothing was imported.' in html
        html = _apply(client, 'not json', take_0='on').get_data(as_text=True)
        assert 'it is not JSON' in html
        assert DepositSlipForm.query.count() == 2 and _audits('import') == []

    def test_notes_show_before_import(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        data = json.loads(SPEC_EXAMPLE)
        data['forms'][0]['fields']['teller_stamp'] = {}
        html = _read(client, json.dumps(data)).get_data(as_text=True)
        assert 'Skipped a field CAS does not know: teller_stamp.' in html

    def test_a_form_goes_out_and_comes_back_the_same(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        text = client.get('/deposit-slip-forms/2/export').get_data(as_text=True)
        _apply(client, text, take_0='on', how_0='new')
        assert ds.get_layout('bdo_v062019_2') == ds.get_layout('bdo_v062019')

    def test_the_list_links_export_and_import(self, client, db_session, admin_user, main_branch):
        _open(client, main_branch)
        html = client.get('/deposit-slip-forms/').get_data(as_text=True)
        for href in ('/deposit-slip-forms/import', '/deposit-slip-forms/export', '/deposit-slip-forms/1/export'):
            assert f'href="{href}"' in html
