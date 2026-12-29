"""CDV-OVR in the browser: a saved VAT override survives opening the edit page and saving it unchanged.

The integration tests (tests/integration/test_cdv_edit_keeps_override.py) read the hidden fields as the server
renders them. This one runs the page's own script, which used to switch a saved VAT override off while it built the
lines (addExpenseLine -> updateDerivedAmount -> revertVatOverride), so the override was gone before the user touched
anything. Found in headless Edge on a copy of a live book, 24 Dec 2026.

Run: pytest -m e2e tests/e2e/test_cdv_override_survives_edit.py
"""
import re

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.cash_disbursements]

CDV_CREATE = '/cash-disbursements/create'
VENDOR_SCOPE = '.choices:has(#payee)'
CASH_SCOPE = '.choices:has(#cash_account_id)'
ACCT_SCOPE = '.choices:has(select.acct-sel)'
VAT_SCOPE = '.choices:has(select.vat-sel)'

STATE = """() => ({
    flag: document.getElementById('vatOverrideFlag').value,
    value: document.getElementById('vatOverrideValue').value,
    box: document.getElementById('vatOverrideInput').value,
    active: vatOverrideActive,
    editShown: getComputedStyle(document.getElementById('vatEditMode')).display !== 'none',
    net: document.getElementById('totalDisplay').textContent.trim(),
})"""


def _pick_in_choices(page, scope_selector, text):
    scope = page.locator(scope_selector).first
    scope.locator('.choices__inner').click()
    scope.locator('.choices__list--dropdown .choices__item', has_text=text).first.click()


def _create_with_vat_override(page, base):
    page.goto(base + CDV_CREATE)
    page.wait_for_selector('#payee', state='attached')
    _pick_in_choices(page, VENDOR_SCOPE, 'V001')
    page.wait_for_selector('#cdvSections', state='visible')
    _pick_in_choices(page, CASH_SCOPE, 'Cash on Hand')
    page.click("button:has-text('Add Expense Line')")
    page.wait_for_selector('#expenseLinesBody tr')
    row = page.locator('#expenseLinesBody tr').first
    row.locator('input[id^="exp-desc-"]').first.fill('Service fee')
    amt = row.locator('input.exp-amt').first
    amt.click()
    amt.fill('1120')
    page.keyboard.press('Tab')
    _pick_in_choices(page, ACCT_SCOPE, '50226')
    # a 12% input-VAT category from the seed (its code differs between seeds): auto VAT 120.00
    vat_code = page.evaluate("() => (vatCategories.find(v => Number(v.rate) === 12 && v.input_vat_account_id)"
                             " || vatCategories.find(v => Number(v.rate) === 12) || {}).code")
    assert vat_code, page.evaluate('() => JSON.stringify(vatCategories)')
    _pick_in_choices(page, VAT_SCOPE, vat_code)
    page.fill('textarea[name="notes"]', 'Service fee, VAT per the supplier invoice')
    page.click('button[title="Override VAT"]')
    box = page.locator('#vatOverrideInput')
    box.fill('119.50')
    box.dispatch_event('input')
    page.keyboard.press('Tab')
    page.wait_for_function("() => !document.getElementById('submitBtn').disabled", timeout=5000)
    page.click('#submitBtn')
    page.wait_for_load_state('networkidle')
    m = re.search(r'/cash-disbursements/(\d+)(?:/edit)?$', page.url)    # a new CDV opens on its edit page
    assert m, (page.url, page.locator('.alert, .flash, .form-error').all_inner_texts(),
               page.locator('#saveHint').inner_text())
    return m.group(1)


def test_saved_vat_override_survives_opening_and_saving_the_edit_page(logged_in_page, e2e_server):
    page = logged_in_page
    cdv_id = _create_with_vat_override(page, e2e_server)

    page.goto(f'{e2e_server}/cash-disbursements/{cdv_id}/edit')
    page.wait_for_selector('#expenseLinesBody tr')
    state = page.evaluate(STATE)
    assert state['flag'] == '1' and state['value'] == '119.50', f'override lost on opening the page: {state}'
    assert state['active'] is True and state['editShown'] is True
    assert state['box'] == '119.50'
    assert state['net'] == '1,120.00'

    # leave the amount box without changing it: not a change, the override stays
    amt = page.locator('#expenseLinesBody tr').first.locator('input.exp-amt').first
    amt.click()
    page.keyboard.press('Tab')
    assert page.evaluate(STATE)['flag'] == '1'

    page.fill('textarea[name="notes"]', 'Service fee, VAT per the supplier invoice (particulars edited)')
    page.click('#submitBtn')
    page.wait_for_load_state('networkidle')
    assert re.search(rf'/cash-disbursements/{cdv_id}(?:/edit)?$', page.url), page.url
    assert page.locator('.alert').all_inner_texts(), 'no message after the update'

    page.goto(f'{e2e_server}/cash-disbursements/{cdv_id}/edit')
    page.wait_for_selector('#expenseLinesBody tr')
    state = page.evaluate(STATE)
    assert (state['flag'], state['value']) == ('1', '119.50'), f'override lost after a save: {state}'


def test_changing_the_amount_still_takes_the_vat_override_off(logged_in_page, e2e_server):
    """Unchanged behaviour: a real change of the line's amount drops the VAT override (OVR-1 is his to change)."""
    page = logged_in_page
    cdv_id = _create_with_vat_override(page, e2e_server)
    page.goto(f'{e2e_server}/cash-disbursements/{cdv_id}/edit')
    page.wait_for_selector('#expenseLinesBody tr')
    amt = page.locator('#expenseLinesBody tr').first.locator('input.exp-amt').first
    amt.click()
    amt.fill('2240')
    page.keyboard.press('Tab')
    state = page.evaluate(STATE)
    assert state['flag'] == '0' and state['active'] is False
