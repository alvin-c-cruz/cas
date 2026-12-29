"""CDV-OVR widened to the CRV (OVR-2 A, 24 Dec 2026), in the browser: a saved VAT override survives opening the CRV
edit page, leaving the amount box unchanged, and saving. Before, the page started with the override off (hidden fields
"0"), and leaving an amount box took it off even when the amount was the same.

Run: pytest -m e2e tests/e2e/test_crv_override_survives_edit.py
"""
import re

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.cash_receipts]

CRV_CREATE = '/cash-receipts/create'
CUSTOMER_SCOPE = '.choices:has(#customer_id)'
CASH_SCOPE = '.choices:has(#cash_account_id)'
ACCT_SCOPE = '.choices:has(select.acct-sel)'
VAT_SCOPE = '.choices:has(select.vat-sel)'

STATE = """() => ({
    flag: document.getElementById('vatOverrideFlag').value,
    value: document.getElementById('vatOverrideValue').value,
    box: document.getElementById('vatOverrideInput').value,
    active: vatOverrideActive,
    editShown: getComputedStyle(document.getElementById('vatEditMode')).display !== 'none',
})"""


def _pick_in_choices(page, scope_selector, text):
    scope = page.locator(scope_selector).first
    scope.locator('.choices__inner').click()
    scope.locator('.choices__list--dropdown .choices__item', has_text=text).first.click()


def _create_with_vat_override(page, base):
    page.goto(base + CRV_CREATE)
    page.wait_for_selector('#customer_id', state='attached')
    _pick_in_choices(page, CUSTOMER_SCOPE, 'C001')
    page.wait_for_selector('#crvSections', state='visible')
    _pick_in_choices(page, CASH_SCOPE, 'Cash on Hand')
    page.click("button:has-text('+ Add Revenue Line')")
    page.wait_for_selector('#revenueLinesBody tr')
    row = page.locator('#revenueLinesBody tr').first
    amt = row.locator('input.rev-amt').first
    amt.click()
    amt.fill('1120')
    page.keyboard.press('Tab')
    rev_code = page.evaluate("() => (allAccounts.find(a => !a.is_group && /income|revenue/i.test(a.account_type || ''))"
                             " || {}).code")
    assert rev_code, 'no revenue account in the seed'
    _pick_in_choices(page, ACCT_SCOPE, rev_code)
    vat_code = page.evaluate("() => (vatCategories.find(v => Number(v.rate) === 12) || {}).code")
    assert vat_code, page.evaluate('() => JSON.stringify(vatCategories)')
    _pick_in_choices(page, VAT_SCOPE, vat_code)                     # auto VAT 120.00
    page.fill('textarea[name="notes"]', 'Service fee, VAT per the official receipt')
    page.click('button[title="Override VAT"]')
    box = page.locator('#vatOverrideInput')
    box.fill('119.50')
    box.dispatch_event('input')
    page.keyboard.press('Tab')
    page.wait_for_function("() => !document.getElementById('submitBtn').disabled", timeout=5000)
    page.click('#submitBtn')
    page.wait_for_load_state('networkidle')
    m = re.search(r'/cash-receipts/(\d+)(?:/edit)?$', page.url)
    assert m, (page.url, page.locator('.alert').all_inner_texts(), page.locator('#saveHint').inner_text())
    return m.group(1)


def test_saved_vat_override_survives_opening_and_saving_the_crv_edit_page(logged_in_page, e2e_server):
    page = logged_in_page
    crv_id = _create_with_vat_override(page, e2e_server)

    page.goto(f'{e2e_server}/cash-receipts/{crv_id}/edit')
    page.wait_for_selector('#revenueLinesBody tr')
    state = page.evaluate(STATE)
    assert (state['flag'], state['value'], state['box']) == ('1', '119.50', '119.50'), state
    assert state['active'] is True and state['editShown'] is True

    amt = page.locator('#revenueLinesBody tr').first.locator('input.rev-amt').first
    amt.click()
    page.keyboard.press('Tab')                       # left unchanged: not a change
    assert page.evaluate(STATE)['flag'] == '1'

    page.fill('textarea[name="notes"]', 'Service fee, VAT per the official receipt (edited)')
    page.click('#submitBtn')
    page.wait_for_load_state('networkidle')
    assert re.search(rf'/cash-receipts/{crv_id}(?:/edit)?$', page.url), page.url

    page.goto(f'{e2e_server}/cash-receipts/{crv_id}/edit')
    page.wait_for_selector('#revenueLinesBody tr')
    state = page.evaluate(STATE)
    assert (state['flag'], state['value']) == ('1', '119.50'), f'override lost after a save: {state}'
