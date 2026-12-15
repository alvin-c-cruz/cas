"""PO-AMEND-UOM: a refused save must not blank a line's unit on the page it re-renders.

Seen on Philgen, 25 Nov 2026 (work order 2026-11-25-po-amend-blanks-line-unit.md): PO 01342 was amended twice; Rev 1
(exclusive -> inclusive) kept the line's unit SACKS, Rev 2 ("Changed to Non VAT", inclusive -> non_vat) saved it with
no unit. The owner set SACKS back with a third amendment.

The cause (8 Dec 2026). When a save is refused (amend: a reason under 10 characters, a conflict, a line check; create
and draft edit: their own refusals), the page re-renders the lines AS SUBMITTED so nothing typed is lost. The submitted
rows carry the unit as `uom_id` (the key the submit handler posts and _assign_po_line_fields reads), but the form's
addRow() picked the unit from `unit_of_measure_id` only (the key PurchaseOrderItem.to_dict() gives on a first load).
So after any refusal the unit picker opened on "--", and the next submit posted no unit and the server stored none.
Quantity, price and product survived because their keys are the same in both shapes.

These tests render the real page with the Flask test client and load it into a browser with the real JS (as in
test_designer_warns_fields_off_page.py), then read the unit picker and what the submit handler would post.
"""
import functools
import http.server
import json
import os
import socket
import threading
from datetime import date
from decimal import Decimal

import pytest

from app import db
from app.purchase_orders.models import PurchaseOrder, PurchaseOrderItem

pytestmark = [pytest.mark.e2e, pytest.mark.purchase_orders]

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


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


@pytest.fixture(autouse=True)
def po_modules(db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for k in ('products', 'purchase_orders', 'units_of_measure'):
        AppSettings.set_setting(f'module_enabled:{k}', '1')
    db_session.commit()
    clear_module_config_cache()
    yield
    clear_module_config_cache()


@pytest.fixture
def sacks(db_session):
    from app.units_of_measure.models import UnitOfMeasure
    u = UnitOfMeasure(code='SACKS', name='Sacks', is_active=True)
    db_session.add(u)
    db_session.commit()
    return u


@pytest.fixture
def vendor(db_session):
    from app.vendors.models import Vendor
    v = Vendor(code='V342', name='GOODSCO 168 CORPORATION', is_active=True)
    db_session.add(v)
    db_session.commit()
    return v


def _po(db_session, admin_user, branch, vendor, sacks, status):
    po = PurchaseOrder(po_number='01342', order_date=date(2026, 11, 23), branch_id=branch.id, status=status,
                       vendor_id=vendor.id, vendor_name=vendor.name, vat_treatment='inclusive',
                       payment_terms='Net 30', notes='', created_by_id=admin_user.id)
    po.line_items.append(PurchaseOrderItem(
        line_number=1, description='WHITE SUGAR (BUSCO) 50KGS', quantity=Decimal('300'),
        unit_price=Decimal('3250.00'), amount=Decimal('975000.00'), line_total=Decimal('975000.00'),
        vat_rate=Decimal('0'), vat_amount=Decimal('0'), unit_of_measure_id=sacks.id))
    po.calculate_totals()
    db_session.add(po)
    db_session.commit()
    return po


def _login(client, user, branch):
    from flask import g
    g.pop('_login_user', None)
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


def _line(sacks, po_item_id=None):
    """One row exactly as the form's submit handler posts it (uom_id, not unit_of_measure_id)."""
    return {'po_item_id': po_item_id, 'source_pr_item_id': None, 'product_id': None,
            'description': 'WHITE SUGAR (BUSCO) 50KGS', 'quantity': '300', 'unit_price': '3250.00',
            'amount': '975000.00', 'uom_id': str(sacks.id), 'uom_text': None, 'vat_category': None,
            'vat_rate': 0}


def _header(vendor, **extra):
    data = {'order_date': '2026-11-23', 'vendor_id': vendor.id, 'currency': 'PHP', 'vat_treatment': 'non_vat',
            'payment_terms': 'Net 30'}
    data.update(extra)
    return data


def _show(page, static_server, html):
    page.route(static_server + '/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.set_viewport_size({'width': 1280, 'height': 1000})
    page.goto(static_server + '/')
    page.wait_for_selector('#lineItemsBody tr .po-uom', state='attached')


def _posted(page):
    """What the form's own submit handler writes into the hidden line_items input. The event is dispatched, not the
    form submitted, so nothing leaves the page."""
    return json.loads(page.evaluate(
        "() => { document.getElementById('poForm').dispatchEvent(new Event('submit', {cancelable: true}));"
        " return document.getElementById('lineItemsJson').value; }"))


def _refused(client, db_session, admin_user, main_branch, vendor, sacks, kind):
    """POSTs a save that is refused and returns the re-rendered page, with the message that proves the refusal."""
    if kind == 'amend':
        po = _po(db_session, admin_user, main_branch, vendor, sacks, 'approved')
        data = _header(vendor, amend_reason='Non VAT', row_version=po.row_version,       # 7 characters: refused
                       line_items=json.dumps([_line(sacks, po.line_items[0].id)]))
        resp = client.post(f'/purchase-orders/{po.id}/amend', data=data)
        witness = 'Please provide a reason (at least 10 characters).'
    elif kind == 'edit':
        po = _po(db_session, admin_user, main_branch, vendor, sacks, 'draft')
        data = _header(vendor, po_number=po.po_number, row_version=po.row_version + 7,  # stale: a conflict
                       line_items=json.dumps([_line(sacks, po.line_items[0].id)]))
        resp = client.post(f'/purchase-orders/{po.id}/edit', data=data)
        witness = 'This document was changed by another user.'
    else:
        _po(db_session, admin_user, main_branch, vendor, sacks, 'draft')             # 01342 is taken
        data = _header(vendor, po_number='01342', line_items=json.dumps([_line(sacks)]))
        resp = client.post('/purchase-orders/create', data=data)                    # the same number: refused
        witness = 'Purchase Order number already exists.'
    assert resp.status_code == 200, resp.status_code
    html = resp.get_data(as_text=True)
    assert witness in html, f'the {kind} save was not refused the expected way'
    return html


@pytest.mark.parametrize('kind', ['amend', 'edit', 'create'])
def test_the_unit_is_still_picked_after_a_refused_save(page, client, db_session, admin_user, main_branch,
                                                       static_server, vendor, sacks, kind):
    _login(client, admin_user, main_branch)
    _show(page, static_server, _refused(client, db_session, admin_user, main_branch, vendor, sacks, kind))
    assert page.locator('#lineItemsBody tr .po-uom').first.input_value() == str(sacks.id)
    posted = _posted(page)
    assert [(r['description'], r['uom_id'], r['quantity']) for r in posted] == [
        ('WHITE SUGAR (BUSCO) 50KGS', str(sacks.id), '300.00')]


def test_po_01342_rev_2_keeps_its_unit(page, client, db_session, admin_user, main_branch, static_server, vendor,
                                       sacks):
    """The 25 Nov sequence end to end: the Non-VAT amendment is refused once (a short reason), the user fixes the
    reason and saves again with what the page now posts. The order is Non-VAT and still in SACKS."""
    po = _po(db_session, admin_user, main_branch, vendor, sacks, 'approved')
    _login(client, admin_user, main_branch)
    refused = client.post(f'/purchase-orders/{po.id}/amend', data=_header(
        vendor, amend_reason='Non VAT', row_version=po.row_version,
        line_items=json.dumps([_line(sacks, po.line_items[0].id)])))
    assert 'Please provide a reason (at least 10 characters).' in refused.get_data(as_text=True)
    _show(page, static_server, refused.get_data(as_text=True))
    posted = _posted(page)

    resp = client.post(f'/purchase-orders/{po.id}/amend', data=_header(
        vendor, amend_reason='Changed to Non VAT', row_version=po.row_version, line_items=json.dumps(posted)))
    assert resp.status_code == 302, resp.get_data(as_text=True)[:400]
    db.session.expire_all()
    po = db.session.get(PurchaseOrder, po.id)
    assert (po.vat_treatment, po.line_items[0].unit_of_measure_id, po.line_items[0].quantity) == (
        'non_vat', sacks.id, Decimal('300'))


def test_a_first_load_still_picks_the_stored_unit(page, client, db_session, admin_user, main_branch, static_server,
                                                  vendor, sacks):
    """Control: the shape a first load gives (PurchaseOrderItem.to_dict(), unit_of_measure_id) still works."""
    po = _po(db_session, admin_user, main_branch, vendor, sacks, 'approved')
    _login(client, admin_user, main_branch)
    _show(page, static_server, client.get(f'/purchase-orders/{po.id}/amend').get_data(as_text=True))
    assert page.locator('#lineItemsBody tr .po-uom').first.input_value() == str(sacks.id)
    assert [r['uom_id'] for r in _posted(page)] == [str(sacks.id)]


def test_a_unit_cleared_on_purpose_posts_no_unit(page, client, db_session, admin_user, main_branch, static_server,
                                                 vendor, sacks):
    """The fix keeps the unit the page was given; it does not put back a unit the user clears."""
    po = _po(db_session, admin_user, main_branch, vendor, sacks, 'approved')
    _login(client, admin_user, main_branch)
    _show(page, static_server, client.get(f'/purchase-orders/{po.id}/amend').get_data(as_text=True))
    page.evaluate("() => { const s = document.querySelector('#lineItemsBody tr .po-uom'); s.value = '';"
                  " s.dispatchEvent(new Event('change', {bubbles: true})); }")
    assert [(r['uom_id'], r['uom_text']) for r in _posted(page)] == [(None, None)]
