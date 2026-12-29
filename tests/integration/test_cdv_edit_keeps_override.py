"""CDV-OVR (work order 2026-12-24-cdv-edit-drops-vat-wt-override.md, 22 Dec 2026).

A CDV saved with a VAT or WHT override lost it on the next save: the edit page rendered the four hidden override
fields as "0", so saving the page as it loaded (only the particulars changed) switched the override off. And on the
save that switched an override off, the header kept the old total while the entry was rebuilt from the lines.

The tests read the hidden fields off the edit page the way a browser submits them, so a page that does not carry
the saved override fails here, not only a view that mishandles one.

Figures (made up): one line of 5,000.00 at 2% EWT (auto 100.00), WHT overridden to 900.00, so the net cash
is 4,100.00. Switched off: EWT 100.00, cash 4,900.00.
"""
import json
import re
from decimal import Decimal

import pytest

from app.accounts.models import Account
from app.cash_disbursements.models import CashDisbursementVoucher
from app.journal_entries.models import JournalEntry
from app.utils import ph_now
from app.vat_categories.models import VATCategory
from app.withholding_tax.models import WithholdingTax
from tests.integration.test_cdv_views import login, make_vendor, setup_accounts

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

REASON = 'Particulars corrected per the signed CV'
OVERRIDE_FIELDS = ('vat_override', 'vat_override_value', 'wt_override', 'wt_override_value')


# ------------------------------------------------------------------ helpers

def _hidden(html, name):
    """The value a browser would submit for the hidden input called ``name``."""
    tag = re.search(r'<input[^>]*\bname="%s"[^>]*>' % re.escape(name), html)
    assert tag, f'no input named {name} on the page'
    value = re.search(r'\bvalue="([^"]*)"', tag.group(0))
    return value.group(1) if value else ''


def _overrides_on_page(client, cdv_id):
    resp = client.get(f'/cash-disbursements/{cdv_id}/edit')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    return {f: _hidden(html, f) for f in OVERRIDE_FIELDS}, html


def _setup(db_session):
    ap, wt, cash, exp = setup_accounts(db_session)
    ewt_acct = Account(code='21301', name='EWT Payable', account_type='Liability',
                       normal_balance='credit', is_active=True)
    vat_acct = Account(code='11305', name='Input VAT', account_type='Asset',
                       normal_balance='debit', is_active=True)
    db_session.add_all([ewt_acct, vat_acct])
    db_session.commit()
    ewt = WithholdingTax(code='WC160', name='EWT 2%', rate=Decimal('2.00'), is_active=True,
                         payable_account_id=ewt_acct.id)
    vat = VATCategory(code='VAT12', name='VAT 12%', rate=Decimal('12'), is_active=True,
                      input_vat_account_id=vat_acct.id)
    db_session.add_all([ewt, vat])
    db_session.commit()
    vendor = make_vendor(db_session)
    return {'cash': cash, 'exp': exp, 'ewt': ewt, 'ewt_acct': ewt_acct, 'vat_acct': vat_acct,
            'vendor': vendor}


def _lines(s, kind):
    if kind == 'vat':      # 1,120.00 VAT-inclusive: auto VAT 120.00
        return [{'description': 'Service fee', 'amount': 1120.00, 'vat_category': 'VAT12',
                 'account_id': s['exp'].id, 'wt_id': None}]
    if kind == 'both':     # 1,120.00 VAT-inclusive at 2%: auto VAT 120.00, auto EWT 20.00
        return [{'description': 'Service fee', 'amount': 1120.00, 'vat_category': 'VAT12',
                 'account_id': s['exp'].id, 'wt_id': s['ewt'].id}]
    return [{'description': 'Service fee', 'amount': 5000.00, 'vat_category': '',   # 'wt' and 'none'
             'account_id': s['exp'].id, 'wt_id': s['ewt'].id}]


OVERRIDES = {
    'wt':   {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '1', 'wt_override_value': '900.00'},
    'vat':  {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '0', 'wt_override_value': '0'},
    'both': {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '1', 'wt_override_value': '25.00'},
    'none': {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '0', 'wt_override_value': '0'},
}


def _form(cdv, s, expense_lines, overrides, notes):
    data = {
        'cdv_number': cdv.cdv_number if cdv else 'CD-OVR-0001',
        'cdv_date': ph_now().date().isoformat(),
        'vendor_id': s['vendor'].id,
        'payment_method': 'cash',
        'cash_account_id': s['cash'].id,
        'notes': notes,
        'ap_lines': json.dumps([]),
        'expense_lines': json.dumps(expense_lines),
    }
    if cdv is not None:
        data['row_version'] = cdv.row_version
    data.update(overrides)
    return data


def _create(client, s, kind):
    resp = client.post('/cash-disbursements/create',
                       data=_form(None, s, _lines(s, kind), OVERRIDES[kind], 'Service fee'),
                       follow_redirects=True)
    assert resp.status_code == 200
    cdv = CashDisbursementVoucher.query.order_by(CashDisbursementVoucher.id.desc()).first()
    assert cdv is not None, 'the CDV was not saved'
    return cdv


def _save_as_loaded(client, db_session, cdv, s, kind, notes='Service fee, per OR 1234', extra=None):
    """Save the edit page as the browser would: the override fields as the page rendered them."""
    on_page, _ = _overrides_on_page(client, cdv.id)
    data = _form(cdv, s, _lines(s, kind), on_page, notes)
    data.update(extra or {})
    resp = client.post(f'/cash-disbursements/{cdv.id}/edit', data=data, follow_redirects=True)
    assert resp.status_code == 200
    db_session.expire_all()
    return db_session.get(CashDisbursementVoucher, cdv.id)


def _entry_amounts(cdv, s):
    je = db_get_je(cdv)
    cash_cr = sum((l.credit_amount for l in je.lines if l.account_id == s['cash'].id), Decimal('0'))
    ewt_cr = sum((l.credit_amount for l in je.lines if l.account_id == s['ewt_acct'].id), Decimal('0'))
    vat_dr = sum((l.debit_amount for l in je.lines if l.account_id == s['vat_acct'].id), Decimal('0'))
    return cash_cr, ewt_cr, vat_dr


def db_get_je(cdv):
    from app import db
    return db.session.get(JournalEntry, cdv.journal_entry_id)


# ------------------------------------------------------------------ the edit page carries the saved override

class TestEditPageLoadsTheSavedOverride:

    @pytest.mark.parametrize('kind,expected', [
        ('wt',   {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '1', 'wt_override_value': '900.00'}),
        ('vat',  {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '0', 'wt_override_value': '0'}),
        ('both', {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '1', 'wt_override_value': '25.00'}),
        ('none', {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '0', 'wt_override_value': '0'}),
    ])
    def test_hidden_fields_carry_the_saved_override(self, client, db_session, admin_user, main_branch,
                                                    kind, expected):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, kind)
        on_page, html = _overrides_on_page(client, cdv.id)
        assert on_page == expected

    def test_summary_opens_in_override_mode_with_the_saved_amount(self, client, db_session, admin_user,
                                                                  main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'wt')
        _, html = _overrides_on_page(client, cdv.id)
        # the typed box shows the saved amount, and the script starts with the override on
        assert re.search(r'id="wtOverrideInput"[^>]*value="900.00"', html)
        assert 'wtOverrideActive = true' in html.replace('  ', ' ')
        assert re.search(r'id="wtDisplayMode"[^>]*style="display:none"', html)


# ------------------------------------------------------------------ saving the page as loaded keeps it

class TestSaveKeepsTheOverride:

    def test_wt_override_survives_a_particulars_only_save(self, client, db_session, admin_user, main_branch):
        """Dr 5,000.00 / Cr EWT 900.00 / Cr cash 4,100.00, before and after."""
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'wt')
        assert (cdv.total_wt, cdv.total_amount) == (Decimal('900.00'), Decimal('4100.00'))

        cdv = _save_as_loaded(client, db_session, cdv, s, 'wt')

        assert cdv.notes == 'Service fee, per OR 1234'
        assert cdv.wt_override is True
        assert cdv.total_wt == Decimal('900.00')
        assert cdv.total_amount == Decimal('4100.00')
        assert _entry_amounts(cdv, s)[:2] == (Decimal('4100.00'), Decimal('900.00'))

    def test_vat_and_wt_overrides_survive_together(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'both')
        cdv = _save_as_loaded(client, db_session, cdv, s, 'both')
        assert (cdv.vat_override, cdv.wt_override) == (True, True)
        assert (cdv.total_vat, cdv.total_wt) == (Decimal('119.50'), Decimal('25.00'))
        assert cdv.total_amount == Decimal('1095.00')          # 1,120.00 - 25.00
        assert _entry_amounts(cdv, s) == (Decimal('1095.00'), Decimal('25.00'), Decimal('119.50'))

    def test_a_second_save_keeps_it_too(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'wt')
        cdv = _save_as_loaded(client, db_session, cdv, s, 'wt')
        cdv = _save_as_loaded(client, db_session, cdv, s, 'wt', notes='Second save')
        assert (cdv.total_wt, cdv.total_amount) == (Decimal('900.00'), Decimal('4100.00'))

    def test_no_override_saves_as_before(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'none')
        assert (cdv.wt_override, cdv.total_wt, cdv.total_amount) == (False, Decimal('100.00'), Decimal('4900.00'))
        cdv = _save_as_loaded(client, db_session, cdv, s, 'none')
        assert (cdv.wt_override, cdv.total_wt, cdv.total_amount) == (False, Decimal('100.00'), Decimal('4900.00'))
        assert _entry_amounts(cdv, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))


# ------------------------------------------------------------------ switching it off recomputes in one save

class TestSwitchingTheOverrideOff:

    def test_header_matches_the_entry_after_one_save(self, client, db_session, admin_user, main_branch):
        """The second symptom: entry rebuilt from the lines, header still 900.00 / 4,100.00."""
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'wt')
        data = _form(cdv, s, _lines(s, 'wt'), OVERRIDES['none'], 'Override taken off')
        client.post(f'/cash-disbursements/{cdv.id}/edit', data=data, follow_redirects=True)
        db_session.expire_all()
        cdv = db_session.get(CashDisbursementVoucher, cdv.id)

        assert cdv.wt_override is False
        assert cdv.total_wt == Decimal('100.00')
        assert cdv.total_amount == Decimal('4900.00')
        assert _entry_amounts(cdv, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))

    def test_vat_override_off_recomputes_the_vat(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'vat')
        data = _form(cdv, s, _lines(s, 'vat'), OVERRIDES['none'], 'VAT override taken off')
        client.post(f'/cash-disbursements/{cdv.id}/edit', data=data, follow_redirects=True)
        db_session.expire_all()
        cdv = db_session.get(CashDisbursementVoucher, cdv.id)
        assert cdv.vat_override is False
        assert cdv.total_vat == Decimal('120.00')
        assert _entry_amounts(cdv, s)[2] == Decimal('120.00')


# ------------------------------------------------------------------ the administrator's edit of a posted CDV

class TestAdminEditOfAPostedCdv:

    def test_posted_cdv_keeps_its_override(self, client, db_session, admin_user, main_branch):
        login(client)
        s = _setup(db_session)
        cdv = _create(client, s, 'wt')
        client.post(f'/cash-disbursements/{cdv.id}/post', follow_redirects=True)
        db_session.expire_all()
        cdv = db_session.get(CashDisbursementVoucher, cdv.id)
        assert cdv.status == 'posted'

        cdv = _save_as_loaded(client, db_session, cdv, s, 'wt', extra={'admin_reason': REASON})

        assert cdv.status == 'posted'
        assert cdv.notes == 'Service fee, per OR 1234', 'the admin edit did not save'
        assert (cdv.wt_override, cdv.total_wt, cdv.total_amount) == (True, Decimal('900.00'), Decimal('4100.00'))
        assert _entry_amounts(cdv, s)[:2] == (Decimal('4100.00'), Decimal('900.00'))
