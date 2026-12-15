"""SLIP-NEW task 5 in a real browser: the slip designer (deposit_slip_designer.js) and the page's shrink to fit.

Design approved 8 Dec 2026 ("SN-OK A"), app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md,
Revision 1: HS-1 arrow keys (0.5 mm, Shift 5, Ctrl 0.1), HS-2 several fields at once, HS-3 font in 0.5 pt steps,
HS-4 shrink to fit down to 7 pt, HS-5 the position in mm, HS-6 the boxes move as one group; Rotate; the off-page
warning measured against the slip.

The page is rendered by the Flask test client and served with the app's real static files; Save goes through the
test client to the real route.
"""
import functools
import http.server
import json
import os
import socket
import threading
from urllib.parse import urlsplit

import pytest

from app import db
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import DepositSlipForm

pytestmark = [pytest.mark.e2e, pytest.mark.cash_disbursements]

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
MB = 'metrobank_mb_i_dep_i'


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope='module')
def static_server():
    handler = functools.partial(_QuietHandler, directory=os.path.join(PROJECT_ROOT, 'app'))
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _login(client, user, branch):
    from flask import g
    g.pop('_login_user', None)
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


@pytest.fixture
def slip_page(page, client, static_server, db_session, admin_user, main_branch):
    from tests.integration.test_cd_check_print import _check_cdv
    db.session.add(DepositSlipForm(
        key=MB, name='Metrobank Deposit Slip (MB-I-DEP-I)', bank_names='METROBANK', width_mm=215.2, height_mm=104.8,
        digit_boxes=13, fields='account_name,account_boxes,check_bank,check_number,check_amount,total_amount'))
    db.session.commit()
    cdv = _check_cdv(db_session, main_branch)
    cdv.vendor.bank_name = 'Metrobank'
    cdv.vendor.bank_account_number = '1234-5678-9012-3'
    db.session.commit()
    _login(client, admin_user, main_branch)
    url = f'/cash-disbursements/{cdv.id}/deposit-slip?form={MB}'

    def save(route):
        path = urlsplit(route.request.url).path
        resp = client.post(path, json=json.loads(route.request.post_data))
        route.fulfill(status=resp.status_code, content_type='application/json', body=resp.get_data(as_text=True))

    def load():
        html = client.get(url).get_data(as_text=True)
        page.route(static_server + '/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
        page.goto(static_server + '/')
        page.wait_for_function('window.dsDesigner !== undefined')

    page.route(static_server + '/cash-disbursements/deposit-slip-layout/**', save)
    load()
    page.load = load
    return page


def _layout(page):
    return page.evaluate('window.dsDesigner.layout()')


def _field(page, key):
    return page.locator(f'#dsSlip .pp-el[data-el="{key}"]')


def _edit(page):
    page.click('#editLayoutBtn')


def test_arrow_keys_move_half_a_mm_shift_five_ctrl_a_tenth(slip_page):
    page = slip_page
    _edit(page)
    x0 = _layout(page)['fields']['account_name']['x_mm']
    _field(page, 'account_name').click()
    page.keyboard.press('ArrowRight')
    assert _layout(page)['fields']['account_name']['x_mm'] == round(x0 + 0.5, 2)
    page.keyboard.press('Shift+ArrowRight')
    page.keyboard.press('Control+ArrowRight')
    assert _layout(page)['fields']['account_name']['x_mm'] == round(x0 + 5.6, 2)
    assert float(page.input_value('#dsSelX')) == round(x0 + 5.6, 2)


def test_ctrl_click_selects_two_and_moves_both(slip_page):
    page = slip_page
    _edit(page)
    before = _layout(page)['fields']
    _field(page, 'check_bank').click()
    _field(page, 'check_number').click(modifiers=['Control'])
    page.keyboard.press('ArrowDown')
    after = _layout(page)['fields']
    for key in ('check_bank', 'check_number'):
        assert after[key]['top_mm'] == round(before[key]['top_mm'] + 0.5, 2)
    assert after['account_name']['top_mm'] == before['account_name']['top_mm']


def test_a_box_dragged_round_fields_selects_them(slip_page):
    page = slip_page
    _edit(page)
    a = _field(page, 'check_bank').bounding_box()
    b = _field(page, 'check_number').bounding_box()
    page.mouse.move(min(a['x'], b['x']) - 3, min(a['y'], b['y']) - 3)
    page.mouse.down()
    page.mouse.move(max(a['x'] + a['width'], b['x'] + b['width']) + 3, max(a['y'], b['y']) + a['height'] + 3, steps=4)
    page.mouse.up()
    assert sorted(page.evaluate('window.dsDesigner.selection()')) == ['Bank/Branch', 'Check No.']


def test_the_boxes_move_as_one_group_and_alt_takes_one_box(slip_page):
    page = slip_page
    _edit(page)
    xs = _layout(page)['account_boxes']['xs_mm']
    page.locator('#dsSlip .ds-box[data-box="1"]').click()
    assert page.text_content('#dsSelectionLabel') == 'Account-number boxes'
    page.keyboard.press('ArrowRight')
    moved = _layout(page)['account_boxes']['xs_mm']
    assert moved == [round(x + 0.5, 2) for x in xs]
    page.locator('#dsSlip .ds-box[data-box="13"]').click(modifiers=['Alt'])
    page.keyboard.press('ArrowRight')
    last = _layout(page)['account_boxes']['xs_mm']
    assert last[:12] == moved[:12] and last[12] == round(moved[12] + 0.5, 2)


def test_font_steps_are_half_a_point(slip_page):
    page = slip_page
    _edit(page)
    _field(page, 'check_amount').click()
    page.click('#dsFontUp')
    assert _layout(page)['fields']['check_amount']['font_pt'] == 10.5
    assert page.text_content('#dsFontPt') == '10.5 pt'


def test_a_field_outside_the_slip_is_outlined_and_named(slip_page):
    page = slip_page
    _edit(page)
    _field(page, 'account_name').click()
    page.fill('#dsSelX', '200')
    page.press('#dsSelX', 'Enter')
    assert _field(page, 'account_name').get_attribute('data-pp-off') is not None
    assert 'Account Name' in page.text_content('.pp-off-page')
    assert page.locator('.pp-off-page.pp-show').count() == 1


def test_a_long_value_shrinks_and_one_too_long_is_flagged(slip_page):
    page = slip_page
    amount = page.locator('.ds-value[data-for="check_amount"]')
    size = "parseFloat(document.querySelector('#dsSlip [data-el=\"check_amount\"]').style.fontSize)"
    amount.fill('5,550.00')
    assert page.evaluate(size) == 10                       # fits its 60 mm box at its own 10 pt
    amount.fill('1' * 50)                 # about 73 mm at 10 pt in Arial Narrow, about 51 mm at 7 pt
    shrunk = page.evaluate(size)
    assert 7 <= shrunk <= 9.5 and _field(page, 'check_amount').get_attribute('data-too-long') is None
    amount.fill('1' * 80)                 # about 81 mm even at 7 pt
    assert page.evaluate(size) == 7
    assert _field(page, 'check_amount').get_attribute('data-too-long') is not None
    assert 'Amount' in page.text_content('#dsFitNotice')
    amount.fill('5,550.00')                                # back to its own size, notice gone
    assert page.evaluate(size) == 10 and not page.is_visible('#dsFitNotice')


def test_rotate_and_positions_survive_save_and_reload(slip_page):
    page = slip_page
    _edit(page)
    _field(page, 'account_name').click()
    page.keyboard.press('Shift+ArrowDown')
    top = _layout(page)['fields']['account_name']['top_mm']
    page.fill('#dsNudgeR', '-0.93')
    page.press('#dsNudgeR', 'Enter')
    assert '-0.93deg' in page.get_attribute('#dsSlip', 'style')
    page.click('#editLayoutBtn')                    # Save Layout
    page.wait_for_function("document.getElementById('dsLayoutStatus').textContent === 'Layout saved.'")
    saved = ds.get_layout(MB)
    assert saved['fields']['account_name']['top_mm'] == top
    assert saved['page']['nudge']['rotate_deg'] == -0.93
    page.load()
    assert _layout(page)['fields']['account_name']['top_mm'] == top


def test_the_amount_in_words_shows_on_screen_only(slip_page):
    page = slip_page
    assert page.text_content('#dsWords') == 'Amount in words: FIVE THOUSAND FIVE HUNDRED FIFTY PESOS AND 00/100 ONLY'
    assert 'screen-only' in page.get_attribute('#dsWords', 'class')
