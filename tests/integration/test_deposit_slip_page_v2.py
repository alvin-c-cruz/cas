"""SLIP-NEW task 3: the slip page draws the form at its size, in mm, with its boxes, and turns the print.

Design approved 8 Dec 2026 ("SN-OK A"), app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md:
section 4 (the slip's outline at its size; Rotate about the slip's top-left, on paper only), section 6 (SN-BOX A),
HS-7 (no Date field: write the date by hand), HS-8 (not yet test-printed), HS-9 (feed note).
"""
import re

import pytest

from app import db
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import DepositSlipForm
from tests.integration.test_cd_check_print import _check_cdv, _open

pytestmark = [pytest.mark.integration, pytest.mark.cash_disbursements]

MB = 'metrobank_mb_i_dep_i'


def _metrobank(**kw):
    f = DepositSlipForm(key=MB, name='Metrobank Deposit Slip (MB-I-DEP-I)', bank_names='METROBANK',
                        width_mm=215.2, height_mm=104.8, digit_boxes=kw.pop('boxes', 13),
                        fields='account_name,account_boxes,check_bank,check_number,check_amount,total_amount,'
                               'total_deposit', **kw)
    db.session.add(f)
    db.session.commit()
    return f


def _page(client, db_session, main_branch, account_number='1234-5678-9012-3', form=MB):
    cdv = _check_cdv(db_session, main_branch)
    cdv.vendor.bank_name = 'Metrobank'
    cdv.vendor.bank_account_number = account_number
    db.session.commit()
    _open(client, main_branch)
    return client.get(f'/cash-disbursements/{cdv.id}/deposit-slip?form={form}').get_data(as_text=True)


def _el(html, attr):
    m = re.search(r'<div class="pp-el[^"]*"[^>]*%s[^>]*>([^<]*)</div>' % attr, html)
    return m


def test_the_slip_is_drawn_at_its_size_with_the_nudge_and_turn_for_paper(
        client, db_session, admin_user, main_branch):
    _metrobank()
    ds.save_layout(MB, {'page': {'nudge': {'x_mm': -4.58, 'y_mm': 3.05, 'rotate_deg': -0.93}}}, 'admin')
    html = _page(client, db_session, main_branch)
    m = re.search(r'<div class="ds-slip"[^>]*style="([^"]*)"', html)
    assert m, 'no slip outline'
    style = m.group(1)
    assert 'width:215.2mm;height:104.8mm;' in style
    assert '--ds-dx:-4.58mm;--ds-dy:3.05mm;--ds-rot:-0.93deg;' in style
    assert re.search(r'@media print\s*\{\s*\.ds-slip\s*\{[^}]*transform:\s*translate\(var\(--ds-dx\),\s*var\(--ds-dy\)\)'
                     r'\s*rotate\(var\(--ds-rot\)\)', html)
    assert 'transform-origin: 0 0' in html


def test_fields_sit_in_mm_with_points_and_centre(client, db_session, admin_user, main_branch):
    _metrobank()
    ds.save_layout(MB, {'fields': {'check_bank': {'x_mm': 118, 'top_mm': 60.68, 'width_mm': 31.9, 'align': 'center',
                                                  'font_pt': 10, 'bold': True}}}, 'admin')
    html = _page(client, db_session, main_branch)
    m = re.search(r'<div class="pp-el[^"]*" data-el="check_bank"[^>]*style="([^"]*)"', html)
    assert m
    assert 'left:118.0mm;top:60.68mm;width:31.9mm;font-size:10.0pt;font-weight:bold;text-align:center;' in m.group(1)


def test_total_deposit_prints_the_amount(client, db_session, admin_user, main_branch):
    _metrobank()
    html = _page(client, db_session, main_branch)
    assert _el(html, 'data-el="total_deposit"').group(1) == '5,550.00'
    assert _el(html, 'data-el="total_amount"').group(1) == '5,550.00'


def test_a_field_the_form_does_not_carry_is_not_on_the_page(client, db_session, admin_user, main_branch):
    _metrobank()
    html = _page(client, db_session, main_branch)
    assert 'data-el="deposit_date"' not in html and 'data-el="account_number"' not in html


def test_the_digits_fill_the_boxes(client, db_session, admin_user, main_branch):
    _metrobank()
    html = _page(client, db_session, main_branch)
    boxes = re.findall(r'<div class="pp-el ds-box[^"]*" data-box="(\d+)"[^>]*>([^<]*)</div>', html)
    assert [int(n) for n, _ in boxes] == list(range(1, 14))
    assert ''.join(d for _, d in boxes) == '1234567890123'
    assert 'this form has 13 boxes' not in html


def test_a_count_that_differs_leaves_the_boxes_blank_with_the_notice(client, db_session, admin_user, main_branch):
    _metrobank()
    html = _page(client, db_session, main_branch, account_number='123456789012')
    boxes = re.findall(r'<div class="pp-el ds-box[^"]*" data-box="\d+"[^>]*>([^<]*)</div>', html)
    assert len(boxes) == 13 and all(d == '' for d in boxes)
    assert 'The account number has 12 digits; this form has 13 boxes.' in html


def test_no_date_field_tells_to_write_it_by_hand(client, db_session, admin_user, main_branch):
    _metrobank()
    html = _page(client, db_session, main_branch)
    assert 'id="dsNoDate"' in html and 'This form has no Date box: write the date by hand.' in html


def test_a_form_with_a_date_has_no_such_line(client, db_session, admin_user, main_branch):
    html = _page(client, db_session, main_branch, form='chinabank_bnk108')
    assert 'id="dsNoDate"' not in html


def test_not_yet_test_printed_and_the_feed_note_show(client, db_session, admin_user, main_branch):
    _metrobank(feed_note='Face up, Metrobank logo first, against the left guide.')
    html = _page(client, db_session, main_branch)
    assert 'This form has not been test-printed yet.' in html
    assert 'Face up, Metrobank logo first, against the left guide.' in html


def test_a_test_printed_form_has_no_warning(client, db_session, admin_user, main_branch):
    _metrobank(test_printed=True)
    html = _page(client, db_session, main_branch)
    assert 'This form has not been test-printed yet.' not in html


def test_the_old_forms_open_as_before(client, db_session, admin_user, main_branch):
    """Chinabank keeps its place, and no HS-8 warning: it was printed for weeks before SLIP-NEW."""
    html = _page(client, db_session, main_branch, form='chinabank_bnk108')
    m = re.search(r'<div class="pp-el[^"]*" data-el="account_name"[^>]*style="([^"]*)"', html)
    assert m and m.group(1).startswith('left:71.97mm;top:41.8mm;')
    assert 'This form has not been test-printed yet.' not in html
