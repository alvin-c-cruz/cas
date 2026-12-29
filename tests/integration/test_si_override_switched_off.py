"""CDV-OVR widened to the SI (OVR-2 A, owner 24 Dec 2026): the server part only.

The SI edit page restores a saved override itself (initOverrides() after the lines are built), so a save of the page as
loaded keeps it. But on the save that switches an override OFF, calculate_totals() ran under the stored flag (kept the
old VAT / WHT) and _apply_overrides() recomputed the total only when an override stayed on, so the header kept the old
VAT, WHT, total and balance.

Figures: one line of 5,000.00 at 2% CWT (auto 100.00), WHT overridden to 900.00, total 4,100.00. Switched off:
WHT 100.00, total 4,900.00. VAT: 1,120.00 VAT-inclusive, auto 120.00, overridden to 119.50.
"""
import json
from datetime import date
from decimal import Decimal

import pytest
from flask import g

from app import db
from app.accounts.models import Account
from app.customers.models import Customer
from app.journal_entries.models import JournalEntry
from app.sales_invoices.models import SalesInvoice
from app.sales_vat_categories.models import SalesVATCategory
from app.withholding_tax.models import WithholdingTax

pytestmark = [pytest.mark.integration, pytest.mark.sales_invoices]

TODAY = date.today()
REASON = 'Particulars corrected per the signed invoice'
OVERRIDES = {
    'wt':   {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '1', 'wt_override_value': '900.00'},
    'vat':  {'vat_override': '1', 'vat_override_value': '119.50', 'wt_override': '0', 'wt_override_value': '0'},
    'none': {'vat_override': '0', 'vat_override_value': '0', 'wt_override': '0', 'wt_override_value': '0'},
}


def _login(client, user, branch):
    g.pop('_login_user', None)
    with client.session_transaction() as s:
        s['_user_id'] = str(user.id)
        s['_fresh'] = True
        s['selected_branch_id'] = branch.id


def _setup(db_session):
    ar = Account(code='10201', name='Accounts Receivable - Trade', account_type='Asset', normal_balance='debit',
                 is_active=True)
    cwt = Account(code='10212', name='Creditable WHT Receivable', account_type='Asset', normal_balance='debit',
                  is_active=True)
    rev = Account(code='40101', name='Sales', account_type='Income', normal_balance='credit', is_active=True)
    out_vat = Account(code='21305', name='Output VAT', account_type='Liability', normal_balance='credit',
                      is_active=True)
    db_session.add_all([ar, cwt, rev, out_vat])
    db_session.commit()
    from tests.conftest import assign_control_accounts
    assign_control_accounts(db_session)
    wt = WithholdingTax(code='WC160', name='CWT 2%', rate=Decimal('2.00'), is_active=True)
    vat = SalesVATCategory(code='V12', name='VATABLE', rate=Decimal('12'), is_active=True,
                           transaction_nature='regular', output_vat_account_id=out_vat.id)
    customer = Customer(code='SIOVR', name='Override Customer', is_active=True)
    db_session.add_all([wt, vat, customer])
    db_session.commit()
    return {'ar': ar, 'cwt': cwt, 'rev': rev, 'out_vat': out_vat, 'wt': wt, 'customer': customer}


def _lines(s, kind):
    if kind == 'vat':
        return [{'description': 'Service fee', 'amount': 1120.00, 'vat_category': 'V12',
                 'account_id': s['rev'].id, 'wt_id': None, 'wt_rate': None}]
    return [{'description': 'Service fee', 'amount': 5000.00, 'vat_category': '',
             'account_id': s['rev'].id, 'wt_id': s['wt'].id, 'wt_rate': 2.0}]


def _form(s, kind, overrides, number='SI-OVR-1', row_version=None, notes='particulars', reason=None):
    d = TODAY.isoformat()
    data = {'invoice_number': number, 'invoice_date': d, 'due_date': d, 'customer_id': s['customer'].id,
            'payment_terms': 'Net 30', 'reference': '', 'notes': notes,
            'line_items': json.dumps(_lines(s, kind))}
    data.update(overrides)
    if row_version is not None:
        data['row_version'] = row_version
    if reason is not None:
        data['admin_reason'] = reason
    return data


def _create(client, s, kind):
    client.post('/sales-invoices/create', data=_form(s, kind, OVERRIDES[kind]), follow_redirects=True)
    si = SalesInvoice.query.filter_by(invoice_number='SI-OVR-1').first()
    assert si is not None, 'SI was not created'
    return si


def _edit(client, db_session, si, s, kind, overrides, notes='particulars, edited', reason=None):
    client.post(f'/sales-invoices/{si.id}/edit',
                data=_form(s, kind, overrides, row_version=si.row_version, notes=notes, reason=reason),
                follow_redirects=True)
    db_session.expire_all()
    return db_session.get(SalesInvoice, si.id)


def _entry(si, s):
    je = db.session.get(JournalEntry, si.journal_entry_id)
    ar = sum((l.debit_amount for l in je.lines if l.account_id == s['ar'].id), Decimal('0'))
    cwt = sum((l.debit_amount for l in je.lines if l.account_id == s['cwt'].id), Decimal('0'))
    vat = sum((l.credit_amount for l in je.lines if l.account_id == s['out_vat'].id), Decimal('0'))
    return ar, cwt, vat


class TestSwitchingTheOverrideOff:

    def test_wt_off_recomputes_wht_total_and_balance_in_one_save(self, client, db_session, admin_user,
                                                                 main_branch):
        _login(client, admin_user, main_branch)
        s = _setup(db_session)
        si = _create(client, s, 'wt')
        assert (si.withholding_tax_amount, si.total_amount) == (Decimal('900.00'), Decimal('4100.00'))

        si = _edit(client, db_session, si, s, 'wt', OVERRIDES['none'])

        assert si.notes == 'particulars, edited', 'the edit did not save'
        assert si.wt_override is False
        assert si.withholding_tax_amount == Decimal('100.00')
        assert si.total_amount == Decimal('4900.00')
        assert si.balance == Decimal('4900.00')
        assert _entry(si, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))

    def test_vat_off_recomputes_the_vat(self, client, db_session, admin_user, main_branch):
        _login(client, admin_user, main_branch)
        s = _setup(db_session)
        si = _create(client, s, 'vat')
        assert si.vat_amount == Decimal('119.50')
        si = _edit(client, db_session, si, s, 'vat', OVERRIDES['none'])
        assert (si.vat_override, si.vat_amount) == (False, Decimal('120.00'))
        assert _entry(si, s)[2] == Decimal('120.00')


    def test_admin_edit_of_a_posted_si_switching_off_recomputes(self, client, db_session, admin_user, main_branch):
        _login(client, admin_user, main_branch)
        s = _setup(db_session)
        si = _create(client, s, 'wt')
        client.post(f'/sales-invoices/{si.id}/post', follow_redirects=True)
        db_session.expire_all()
        si = db_session.get(SalesInvoice, si.id)
        assert si.status == 'posted'
        si = _edit(client, db_session, si, s, 'wt', OVERRIDES['none'], reason=REASON)
        assert si.status == 'posted'
        assert si.notes == 'particulars, edited', 'the admin edit did not save'
        assert (si.wt_override, si.withholding_tax_amount, si.total_amount) == (
            False, Decimal('100.00'), Decimal('4900.00'))
        assert _entry(si, s)[:2] == (Decimal('4900.00'), Decimal('100.00'))


class TestUnchangedBehaviour:

    def test_a_kept_override_stays_to_the_centavo(self, client, db_session, admin_user, main_branch):
        _login(client, admin_user, main_branch)
        s = _setup(db_session)
        si = _create(client, s, 'wt')
        si = _edit(client, db_session, si, s, 'wt', OVERRIDES['wt'])
        assert (si.wt_override, si.withholding_tax_amount, si.total_amount) == (
            True, Decimal('900.00'), Decimal('4100.00'))
        assert _entry(si, s)[:2] == (Decimal('4100.00'), Decimal('900.00'))

    def test_no_override_saves_as_before(self, client, db_session, admin_user, main_branch):
        _login(client, admin_user, main_branch)
        s = _setup(db_session)
        si = _create(client, s, 'none')
        assert (si.withholding_tax_amount, si.total_amount) == (Decimal('100.00'), Decimal('4900.00'))
        si = _edit(client, db_session, si, s, 'none', OVERRIDES['none'])
        assert (si.wt_override, si.withholding_tax_amount, si.total_amount) == (
            False, Decimal('100.00'), Decimal('4900.00'))
