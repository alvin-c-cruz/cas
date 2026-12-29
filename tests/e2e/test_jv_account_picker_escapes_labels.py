"""The Journal Voucher account picker builds each <option> from the account's code and
name inside a JS template literal and assigns the row with innerHTML
(`journal_entries/form.html`, `addLine()`). The labels went in UNESCAPED
(`${acc.code} : ${acc.name}`), so an account name holding markup became markup: tags
parsed into elements, and an <img onerror> in a name ran script on the JV form. Leftover
of the 2026-08-18 triage, fixed 24 Dec 2026: the labels go through the shared escHtml()
(static/transaction-utils.js), as the AP, CDV, CRV and SI account pickers already do.

Why a browser test: the defect is in what the BROWSER parses out of a JS-built string.
A rendered-HTML assertion cannot see it -- the server ships only the JSON array.

Choices.js rebuilds the native <select> down to its selected option, so the option
labels are read with choices.min.js blocked (the form guards `if (window.Choices)`
and leaves the native options in place). The script check runs on the normal page.

Out of scope and still open: BUG-JV-PICKER-CHOICES-DOUBLE-ESCAPE-AMPERSAND (Choices reads
each option's innerHTML, so "&" shows as "&amp;" in the dropdown, with or without this
fix; " and ' show the same before and after). These tests do not pin that display.
"""
import sqlite3

import pytest

from tests.e2e.conftest import _launch_seeded_server, _login_admin

pytestmark = [pytest.mark.e2e, pytest.mark.journal_entries]

JV_CREATE = '/journal-entries/create'

# A top-level account with no sub-accounts is postable (app/accounts/postable.py),
# so it is offered on every JV line. The name carries every char escHtml() handles
# plus an element that would run script if parsed.
HOSTILE_CODE = 'ZZ901'
HOSTILE_NAME = 'R&M <img src=x onerror="window.__jvPickerXss=1"> "Shop" \'B\''


@pytest.fixture(scope='module')
def jv_db(tmp_path_factory):
    return tmp_path_factory.mktemp('e2e_jv_db') / 'cas_e2e_jv.db'


@pytest.fixture(scope='module')
def jv_e2e_server(tmp_path_factory, jv_db):
    """The lean seed server on a DB path this module knows, plus one hostile account
    written straight into it once the server has seeded (the picker queries accounts
    per request, so no restart is needed)."""
    uri = 'sqlite:///' + str(jv_db).replace('\\', '/')
    server = _launch_seeded_server(tmp_path_factory, {'SQLALCHEMY_DATABASE_URI': uri})
    base = next(server)
    try:
        con = sqlite3.connect(str(jv_db))
        try:
            con.execute(
                "INSERT INTO accounts (code, name, account_type, normal_balance, is_active,"
                " created_at, updated_at) VALUES (?, ?, 'Expense', 'Debit', 1,"
                " datetime('now'), datetime('now'))", (HOSTILE_CODE, HOSTILE_NAME))
            con.commit()
            acct_id = con.execute('SELECT id FROM accounts WHERE code = ?',
                                  (HOSTILE_CODE,)).fetchone()[0]
        finally:
            con.close()
        yield base, acct_id
    finally:
        server.close()              # stops the server subprocess


def _open_form(page, jv_e2e_server, block_choices=False):
    base, acct_id = jv_e2e_server
    _login_admin(page, base)
    if block_choices:
        page.route('**/choices.min.js*', lambda route: route.abort())
    page.goto(base + JV_CREATE)
    page.wait_for_selector('.line-row .account-select', state='attached')
    return acct_id


def test_jv_picker_option_reads_the_account_name_literally(page, jv_e2e_server):
    acct_id = _open_form(page, jv_e2e_server, block_choices=True)
    assert page.evaluate('() => window.Choices === undefined')     # the native options stand
    options = page.eval_on_selector_all(
        f'.line-row .account-select option[value="{acct_id}"]',
        'opts => opts.map(o => ({text: o.textContent, children: o.children.length}))')
    assert len(options) == 2, 'the account must be offered on both blank JV lines'
    for opt in options:
        assert opt['text'] == f'{HOSTILE_CODE} : {HOSTILE_NAME}'
        assert opt['children'] == 0, 'markup in the account name became elements'


def test_jv_picker_runs_no_script_from_an_account_name(page, jv_e2e_server):
    acct_id = _open_form(page, jv_e2e_server)
    # Positive control: Choices is on and offers the account on both lines.
    page.wait_for_selector('.line-row .choices', state='attached')
    offered = page.locator(f'.line-row .choices__list--dropdown .choices__item[data-value="{acct_id}"]')
    assert offered.count() == 2
    page.wait_for_timeout(300)      # let an injected <img src=x> fail and fire onerror
    assert page.locator('img[src="x"]').count() == 0
    assert page.evaluate('() => window.__jvPickerXss === undefined'), \
        'script in an account name ran on the JV form'
