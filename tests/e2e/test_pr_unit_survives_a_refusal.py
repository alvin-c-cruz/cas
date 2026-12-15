"""PO-AMEND-UOM, the requisition side: a refused save must not blank a line's unit on the page it re-renders.

Found 8 Dec 2026 while fixing Philgen PO 01342 Rev 2 (test_po_unit_survives_a_refusal.py has the story). The Purchase
Requisition form has the same two halves: its submit handler posts a line's unit as `uom_id`, its rows pick the unit
from `unit_of_measure_id`. Its edit, amend and request-amendment screens re-rendered the RAW submitted rows after a
refusal, so the unit picker opened on "--" and the next save stored the line without its unit. (Its create screen
already went through restore_posted_lines, which gives the rows the key the page reads.)

Real page from the Flask test client, real JS in a browser, as in the PO test.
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
from app.purchase_requests.models import PurchaseRequest, PurchaseRequestItem

pytestmark = [pytest.mark.e2e, pytest.mark.purchase_requests]

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
MODULES = ('products', 'purchase_orders', 'purchase_requests', 'units_of_measure')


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
def pr_modules(db_session, staff_user):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for k in MODULES:
        AppSettings.set_setting(f'module_enabled:{k}', '1')
    perms = staff_user.get_book_permissions()                 # staff files the amendment request
    perms.update({k: True for k in MODULES})
    staff_user.set_book_permissions(perms)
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


def _pr(db_session, branch, sacks, status):
    pr = PurchaseRequest(branch_id=branch.id, pr_number='01021', request_date=date(2026, 11, 20), status=status,
                         reason='For production')
    pr.line_items.append(PurchaseRequestItem(line_number=1, description='WHITE SUGAR (BUSCO) 50KGS',
                                             quantity=Decimal('300'), unit_of_measure_id=sacks.id))
    db_session.add(pr)
    db_session.commit()
    return pr


def _login(client, user, branch, db_session):
    from flask import g
    user.set_branches([branch])
    db_session.commit()
    g.pop('_login_user', None)
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


def _lines(pr, sacks):
    """The rows as the form's submit handler posts them: the unit as uom_id."""
    return json.dumps([{'pr_item_id': li.id, 'product_id': None, 'description': li.description, 'quantity': '300',
                        'uom_id': str(sacks.id)} for li in pr.line_items])


def _show(page, static_server, html):
    page.route(static_server + '/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.set_viewport_size({'width': 1280, 'height': 1000})
    page.goto(static_server + '/')
    page.wait_for_selector('#lineItemsBody tr .pr-uom', state='attached')


def _posted(page):
    return json.loads(page.evaluate(
        "() => { document.getElementById('prForm').dispatchEvent(new Event('submit', {cancelable: true}));"
        " return document.getElementById('prLinesJson').value; }"))


@pytest.mark.parametrize('kind', ['edit', 'amend', 'request-amendment'])
def test_the_unit_is_still_picked_after_a_refused_save(page, client, db_session, admin_user, staff_user, main_branch,
                                                       static_server, sacks, kind):
    header = {'pr_number': '01021', 'request_date': '2026-11-20', 'reason': 'For production'}
    if kind == 'edit':
        pr = _pr(db_session, main_branch, sacks, 'draft')
        _login(client, admin_user, main_branch, db_session)
        data = dict(header, row_version=str(pr.row_version + 7), line_items=_lines(pr, sacks))   # stale: a conflict
        witness = 'This document was changed by another user.'
    elif kind == 'amend':
        pr = _pr(db_session, main_branch, sacks, 'approved')
        _login(client, admin_user, main_branch, db_session)
        data = dict(header, amend_reason='Fix qty', row_version=str(pr.row_version),       # 7 characters: refused
                    line_items=_lines(pr, sacks))
        witness = 'Please provide a reason (at least 10 characters).'
    else:
        pr = _pr(db_session, main_branch, sacks, 'approved')
        _login(client, staff_user, main_branch, db_session)
        data = dict(header, request_reason='Fix qty', line_items=_lines(pr, sacks))         # 7 characters: refused
        witness = 'Please give a reason (at least 10 characters).'
    resp = client.post(f'/purchase-requests/{pr.id}/{kind}', data=data)
    assert resp.status_code == 200, resp.status_code
    html = resp.get_data(as_text=True)
    assert witness in html, f'the {kind} save was not refused the expected way'

    _show(page, static_server, html)
    assert page.locator('#lineItemsBody tr .pr-uom').first.input_value() == str(sacks.id)
    assert [(r['description'], r['uom_id']) for r in _posted(page)] == [('WHITE SUGAR (BUSCO) 50KGS', str(sacks.id))]
    db.session.expire_all()
    assert db.session.get(PurchaseRequest, pr.id).line_items[0].unit_of_measure_id == sacks.id   # nothing written


def test_a_first_load_still_picks_the_stored_unit(page, client, db_session, admin_user, main_branch, static_server,
                                                  sacks):
    """Control: the shape a first load gives (to_dict(), unit_of_measure_id)."""
    pr = _pr(db_session, main_branch, sacks, 'approved')
    _login(client, admin_user, main_branch, db_session)
    _show(page, static_server, client.get(f'/purchase-requests/{pr.id}/amend').get_data(as_text=True))
    assert page.locator('#lineItemsBody tr .pr-uom').first.input_value() == str(sacks.id)
