"""CDV-OVR widened to the CRV (OVR-2 A, owner 24 Dec 2026). The CRV had the same faults as the CDV: the edit page sent
the four override fields as "0" (a save of the page as loaded switched a saved override off), and the save that
switched an override off kept the old amount in the header.

The tests read the hidden fields off the edit page the way a browser submits them.

Figures: one revenue line of 5,000.00 at 2% CWT (auto 100.00), WHT overridden to 900.00, so the cash received is
4,100.00. Switched off: CWT 100.00, cash 4,900.00.
"""
import json
import re
from decimal import Decimal

import pytest

from app import db
from app.accounts.models import Account
from app.cash_receipts.models import CashReceiptVoucher
from app.journal_entries.models import JournalEntry
from app.sales_vat_categories.models import SalesVATCategory
from app.utils import ph_now
from app.withholding_tax.models import WithholdingTax
from tests.integration.test_crv_views import login, make_customer, setup_accounts

pytestmark = [pytest.mark.integration, pytest.mark.cash_receipts]

REASON = 'Particulars corrected per the signed OR'
OVERRIDE_FIELDS = ('vat_override', 'vat_override_value', 'wt_override', 'wt_override_value')


def _hidden(html, name):
    tag = re.search(r'<input[^>]*\bname="%s"[^>]*>' % re.escape(name), html)
    assert tag, f'no input named {name} on the page'
    value = re.search(r'\bvalue="([^"]*)"', tag.group(0))
    return value.group(1) if value else ''


def _overrides_on_page(client, crv_id):
    resp = client.get(f'/cash-receipts/{crv_id}/edit')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    return {f: _hidden(html, f) for f in OVERRIDE_FIELDS}, html


def _setup(db_session):
    ar, wt, cash, rev = setup_accounts(db_session)          # wt = 10212 Creditable WHT Receivable
    out_vat = Account(code='21305', name='Output VAT', account_type='Liability', normal_balance='credit',
                      is_active=True)
    db_session.add(out_vat)
    db_session.commit()
    cwt = WithholdingTax(code='WC160', name='CWT 2%', rate=Decimal('2.00'), is_active=True)
    vat = SalesVATCategory(code='V12', name='VATABLE', rate=Decimal('12'), is_active=True,
                           transaction_nature='regular', output_vat_account_id=out_vat.id)
    db_session.add_all([cwt, vat])
    db_session.commit()
    customer = make_customer(db_session)
    return {'cash': cash, 'rev': rev, 'wt_acct': wt, 'cwt': cwt, 'vat_acct': out_vat, 'customer': customer}


def _lines(s, kind):
    if kind == 'vat':      # 1,120.00 VAT-inclusive: auto VAT 120.00
        return [{'description': 'Service', 'amount': 1120.00, 'vat_category': 'V12',
                 'account_id': s['rev'].id, 'wt_id': None}]
    if kind == 'both':     # 1,120.00 VAT-inclusive at 2%: auto VAT 120.00, auto CWT 20.00
        return [{'description': 'Service', 'amount': 1120.00, 'vat_category': 'V12',
                 'account_id': s['rev'].id, 'wt_id': s['cwt'].id}]
    return [{'description': 'Service', 'amount': 5000.00, 'vat_category': '',
             'account_id': s['rev'].id, 'wt_id': s['cwt'].id}]


OVERRIDES = {
    'wt':   {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '1', 'wt_override_value': '900.00'},
    'vat':  {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '0', 'wt_override_value': '0'},
    'both': {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '1', 'wt_override_value': '25.00'},
    'none': {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '0', 'wt_override_value': '0'},
}


def _form(crv, s, revenue_lines, overrides, notes):
    data = {
        'crv_number': crv.crv_number if crv else 'CR-OVR-0001',
        'crv_date': ph_now().date().isoformat(),
        'customer_id': s['customer'].id,
        'payment_method': 'cash',
        'cash_account_id': s['cash'].id,
        'notes': notes,
        'ar_lines': json.dumps([]),
        'revenue_lines': json.dumps(revenue_lines),
    }
    if crv is not None:
        data['row_version'] = crv.row_version
    data.update(overrides)
    return data


def _create(client, s, kind):
    resp = client.post('/cash-receipts/create',
                       data=_form(None, s, _lines(s, kind), OVERRIDES[kind], 'Service fee'),
                       follow_redirects=True)
    assert resp.status_code == 200
    crv = CashReceiptVoucher.query.order_by(CashReceiptVoucher.id.desc()).first()
    assert crv is not None, 'the CRV was not saved'
    return crv


def _reload(db_session, crv_id):
    db_session.expire_all()
    return db_session.get(CashReceiptVoucher, crv_id)


def _save_as_loaded(client, db_session, crv, s, kind, notes='Service fee, per OR 1234', extra=None):
    on_page, _ = _overrides_on_page(client, crv.id)
    data = _form(crv, s, _lines(s, kind), on_page, notes)
    data.update(extra or {})
    resp = client.post(f'/cash-receipts/{crv.id}/edit', data=data, follow_redirects=True)
    assert resp.status_code == 200
    return _reload(db_session, crv.id)


def _entry_amounts(crv, s):
    je = db.session.get(JournalEntry, crv.journal_entry_id)
    cash_dr = sum((l.debit_amount for l in je.lines if l.account_id == s['cash'].id), Decimal('0'))
    wt_dr = sum((l.debit_amount for l in je.lines if l.account_id == s['wt_acct'].id), Decimal('0'))
    vat_cr = sum((l.credit_amount for l in je.lines if l.account_id == s['vat_acct'].id), Decimal('0'))
    return cash_dr, wt_dr, vat_cr


class TestEditPageLoadsTheSavedOverride:

    @pytest.mark.parametrize('kind', ['wt', 'vat', 'both', 'none'])
    def test_hidden_fields_carry_the_saved_override(self, client, db_session, admin_user, main_branch, kind):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, kind)
        on_page, _ = _overrides_on_page(client, crv.id)
        assert on_page == OVERRIDES[kind]

    def test_summary_opens_in_override_mode_with_the_saved_amount(self, client, db_session, admin_user,
                                                                  main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'wt')
        _, html = _overrides_on_page(client, crv.id)
        assert re.search(r'id="wtOverrideInput"[^>]*value="900.00"', html)
        assert 'wtOverrideActive = true' in html
        assert re.search(r'id="wtDisplayMode"[^>]*style="display:none"', html)


class TestSaveKeepsTheOverride:

    def test_wt_override_survives_a_particulars_only_save(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'wt')
        assert (crv.total_wt, crv.total_amount) == (Decimal('900.00'), Decimal('4100.00'))
        crv = _save_as_loaded(client, db_session, crv, s, 'wt')
        assert crv.notes == 'Service fee, per OR 1234'
        assert (crv.wt_override, crv.total_wt, crv.total_amount) == (True, Decimal('900.00'), Decimal('4100.00'))
        assert _entry_amounts(crv, s)[:2] == (Decimal('4100.00'), Decimal('900.00'))

    def test_vat_and_wt_overrides_survive_together(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'both')
        crv = _save_as_loaded(client, db_session, crv, s, 'both')
        assert (crv.vat_override, crv.wt_override) == (True, True)
        assert (crv.total_vat, crv.total_wt, crv.total_amount) == (Decimal('119.50'), Decimal('25.00'),
                                                                   Decimal('1095.00'))
        assert _entry_amounts(crv, s) == (Decimal('1095.00'), Decimal('25.00'), Decimal('119.50'))

    def test_no_override_saves_as_before(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'none')
        assert (crv.wt_override, crv.total_wt, crv.total_amount) == (False, Decimal('100.00'), Decimal('4900.00'))
        crv = _save_as_loaded(client, db_session, crv, s, 'none')
        assert (crv.wt_override, crv.total_wt, crv.total_amount) == (False, Decimal('100.00'), Decimal('4900.00'))
        assert _entry_amounts(crv, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))


class TestSwitchingTheOverrideOff:

    def test_header_matches_the_entry_after_one_save(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'wt')
        client.post(f'/cash-receipts/{crv.id}/edit',
                    data=_form(crv, s, _lines(s, 'wt'), OVERRIDES['none'], 'Override taken off'),
                    follow_redirects=True)
        crv = _reload(db_session, crv.id)
        assert (crv.wt_override, crv.total_wt, crv.total_amount) == (False, Decimal('100.00'), Decimal('4900.00'))
        assert _entry_amounts(crv, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))

    def test_vat_override_off_recomputes_the_vat(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'vat')
        client.post(f'/cash-receipts/{crv.id}/edit',
                    data=_form(crv, s, _lines(s, 'vat'), OVERRIDES['none'], 'VAT override taken off'),
                    follow_redirects=True)
        crv = _reload(db_session, crv.id)
        assert (crv.vat_override, crv.total_vat) == (False, Decimal('120.00'))
        assert _entry_amounts(crv, s)[2] == Decimal('120.00')


class TestAdminEditOfAPostedCrv:

    def test_posted_crv_keeps_its_override(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        crv = _create(client, s, 'wt')
        client.post(f'/cash-receipts/{crv.id}/post', follow_redirects=True)
        crv = _reload(db_session, crv.id)
        assert crv.status == 'posted'
        crv = _save_as_loaded(client, db_session, crv, s, 'wt', extra={'admin_reason': REASON})
        assert crv.status == 'posted'
        assert crv.notes == 'Service fee, per OR 1234', 'the admin edit did not save'
        assert (crv.wt_override, crv.total_wt, crv.total_amount) == (True, Decimal('900.00'), Decimal('4100.00'))
        assert _entry_amounts(crv, s)[:2] == (Decimal('4100.00'), Decimal('900.00'))
