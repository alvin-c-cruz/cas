"""VENDOR-PRINT in a real browser: the vendor page's Print button opens the Vendor Information Sheet in a pop-up window,
whose own tick unmasks the account number and whose Close button closes it.

Owner, 2 Dec 2026: "issue work order that Vendor page information should be printable. design a popup webpage that user
can print." Work order app-docs/bug-reports/2026-12-02-vendor-page-printable.md ("a small separate browser window, not
a new full tab and not a modal inside the page").

The pages are rendered by the Flask test client and served to the browser with the app's real static files (as in
test_po_unit_survives_a_refusal.py); the pop-up's address is answered by the test client too, so the tick's round trip
runs the real route.
"""
import functools
import http.server
import os
import socket
import threading
from urllib.parse import urlsplit

import pytest

from app import db
from app.vendors.models import Vendor

pytestmark = [pytest.mark.e2e, pytest.mark.vendors]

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


@pytest.fixture
def vendor(db_session):
    v = Vendor(code='V226', name='WORKSFINE MARKETING CONSULTANCY', is_active=True, bank_name='BDO',
               bank_account_name='WORKSFINE MARKETING CONSULTANCY', bank_account_number='002610098582')
    db_session.add(v); db_session.commit()
    return v


def _login(client, user, branch):
    from flask import g
    g.pop('_login_user', None)
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


def _open_vendor_page(page, client, static_server, vendor):
    """The vendor page in the browser; any /vendors/<id>/print address (the pop-up, the tick's reload) is answered by
    the real route through the test client."""
    def sheet(route):
        parts = urlsplit(route.request.url)
        resp = client.get(parts.path + ('?' + parts.query if parts.query else ''))
        route.fulfill(status=resp.status_code, content_type='text/html', body=resp.get_data(as_text=True))

    html = client.get(f'/vendors/{vendor.id}').get_data(as_text=True)
    page.context.route(f'{static_server}/vendors/{vendor.id}/print**', sheet)
    page.route(static_server + '/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.goto(static_server + '/')
    # Record what the button asks of window.open, to tell a scripted pop-up from a plain link.
    page.evaluate("""() => { const open = window.open; window.__opened = [];
        window.open = function (url, name, features) { window.__opened.push([url, name, features]);
                                                       return open.apply(window, arguments); }; }""")


def _account_number(sheet):
    return sheet.evaluate("""() => { for (const th of document.querySelectorAll('table.fields th'))
        if (th.textContent.trim() === 'Account Number') return th.nextElementSibling.textContent.trim(); }""")


def test_print_opens_the_sheet_in_a_pop_up_window(page, client, db_session, admin_user, main_branch, static_server,
                                                  vendor):
    _login(client, admin_user, main_branch)
    _open_vendor_page(page, client, static_server, vendor)
    with page.expect_popup() as popup_info:
        page.click('[data-vendor-sheet]')
    sheet = popup_info.value
    sheet.wait_for_load_state()
    assert sheet.url == f'{static_server}/vendors/{vendor.id}/print'
    assert 'Vendor Information Sheet' in sheet.content()
    opened = page.evaluate('() => window.__opened')
    assert len(opened) == 1 and opened[0][1] == 'vendorSheet' and 'popup=yes' in opened[0][2]
    assert page.url == static_server + '/'                    # the vendor page stays where it was
    # Print and Close sit on the screen; neither prints (the print stylesheet hides their bar)
    assert sheet.is_visible('.no-print button:has-text("Print")') and sheet.is_visible('.no-print button:has-text("Close")')
    sheet.emulate_media(media='print')
    assert not sheet.is_visible('.no-print button:has-text("Print")')


def test_the_tick_unmasks_the_account_number_and_close_closes_the_window(page, client, db_session, admin_user,
                                                                          main_branch, static_server, vendor):
    _login(client, admin_user, main_branch)
    _open_vendor_page(page, client, static_server, vendor)
    with page.expect_popup() as popup_info:
        page.click('[data-vendor-sheet]')
    sheet = popup_info.value
    sheet.wait_for_load_state()
    assert _account_number(sheet) == '•' * 8 + '8582'
    with sheet.expect_navigation():
        sheet.check('input[name="full_account"]')
    assert _account_number(sheet) == '002610098582'
    with sheet.expect_navigation():
        sheet.uncheck('input[name="full_account"]')
    assert _account_number(sheet) == '•' * 8 + '8582'
    with sheet.expect_event('close', timeout=5000):       # waited around the click: the window closes at once
        sheet.click('.no-print button:has-text("Close")')
    assert sheet.is_closed()


def test_close_closes_the_window_straight_away(page, client, db_session, admin_user, main_branch, static_server,
                                               vendor):
    _login(client, admin_user, main_branch)
    _open_vendor_page(page, client, static_server, vendor)
    with page.expect_popup() as popup_info:
        page.click('[data-vendor-sheet]')
    sheet = popup_info.value
    sheet.wait_for_load_state()
    assert sheet.evaluate('() => history.length') == 1
    with sheet.expect_event('close', timeout=5000):       # waited around the click: the window closes at once
        sheet.click('.no-print button:has-text("Close")')
    assert sheet.is_closed()
