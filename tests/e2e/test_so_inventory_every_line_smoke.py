"""
Playwright e2e smoke for SO-INV-SAME on the Sales Order form (owner, 3 Dec 2026: "all line items should have inventory
unit"; "SO-INV-1 A"; "SO-INV-2 A"). The screen's inventoryRule() mirrors the server's:
  - a line in the product's inventory unit shows the same figures in the COMPANY INVENTORY columns;
  - a product without an inventory unit blocks Save, with the server's message;
  - a line in a third unit blocks Save, with the server's message;
  - the SO's "Add product" box refuses a product without the inventory unit.

Runs against the Sales-cycle seed server: P001 Widget Standard (PC, kept in PC x1), P002 Gadget Deluxe (PC, no
inventory unit), customer Acme.
Run: pytest -m e2e tests/e2e/test_so_inventory_every_line_smoke.py --browser-channel msedge
"""
import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.sales_orders]

NO_UNIT = ('Line 2: Gadget Deluxe has no Inventory Unit and Inventory Qty per Unit. Set both on the product before '
           'using it on a Sales Order.')


def _widget(page, css):
    return page.locator(css).locator(
        'xpath=ancestor::div[contains(concat(" ", normalize-space(@class), " "), " choices ")][1]')


def _pick(page, css, text):
    box = _widget(page, css)
    page.wait_for_timeout(250)
    if 'is-open' not in (box.get_attribute('class') or '').split():
        box.locator('.choices__inner').click()
        page.wait_for_timeout(250)
    box.locator('.choices__list--dropdown .choices__item--selectable', has_text=text).first.click()
    page.wait_for_timeout(250)


def _inventory(page, n):
    return [page.locator(f'#inv{c}-{n}').inner_text().strip() for c in 'qup']


def _qty(page, n, value):
    page.fill(f'#qty-{n}', value)
    page.locator(f'#qty-{n}').blur()
    page.wait_for_timeout(300)


def _new_unit(page, server, code, name):
    page.goto(server + '/units-of-measure/create')
    page.fill('#code', code)
    page.fill('#name', name)
    page.click('form button[type="submit"]')
    page.wait_for_load_state('networkidle')


def _open_so(page, server):
    """Opens a new SO for Acme. Picking the customer already gives the grid its line 1 (an extra "Add line" click
    would leave a blank line 2, which rightly blocks Save with "Line 2: select a product.")."""
    page.goto(server + '/sales-orders/create')
    page.wait_for_load_state('networkidle')
    _pick(page, '#customer_id_display', 'Acme Customer Inc')
    page.wait_for_selector('#lineItemsSection', state='visible')
    page.wait_for_selector('#prod-sel-1', state='attached')


def test_the_form_shows_the_same_unit_line_and_blocks_the_two_refusals(logged_in_sales_page, sales_e2e_server):
    page = logged_in_sales_page
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    _open_so(page, sales_e2e_server)
    _pick(page, '#prod-sel-1', 'Widget Standard')
    _qty(page, 1, '10')
    assert _inventory(page, 1) == ['10', 'PC', '100.00']               # in PC, kept in PC: the same figures
    assert page.locator('#saveHint').inner_text().strip() == ''
    assert page.locator('#submitBtn').is_enabled()

    page.click('#addLineBtn')
    page.wait_for_selector('#prod-sel-2', state='attached')
    _pick(page, '#prod-sel-2', 'Gadget Deluxe')
    _qty(page, 2, '2')
    assert _inventory(page, 2) == ['', '', '']
    assert page.locator('#submitBtn').is_disabled()
    assert page.locator('#saveHint').inner_text().strip() == NO_UNIT
    assert errors == [], errors


def test_a_line_in_a_third_unit_blocks_save(logged_in_sales_page, sales_e2e_server):
    page = logged_in_sales_page
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    _new_unit(page, sales_e2e_server, 'CANS', 'Cans')
    _new_unit(page, sales_e2e_server, 'CASE', 'Case')
    _open_so(page, sales_e2e_server)
    _pick(page, '#prod-sel-1', '+ Add Product')                      # sold in PC, kept in CANS, 24 per PC
    page.wait_for_selector('#productQuickAddOverlay', state='visible')
    page.fill('#pqa-name', 'JUICE BOX OF 24')
    page.select_option('#pqa-default_unit_of_measure_id', label='PC — Piece')
    page.fill('#pqa-default_unit_price', '1200')
    page.select_option('#pqa-inventory_unit_id', label='CANS — Cans')
    page.fill('#pqa-inventory_qty_per_unit', '24')
    page.click('#productQuickAddSubmit')
    page.wait_for_selector('#productQuickAddOverlay', state='hidden', timeout=15000)
    _qty(page, 1, '10')
    assert _inventory(page, 1) == ['240', 'CANS', '50.00']
    assert page.locator('#saveHint').inner_text().strip() == ''
    assert page.locator('#submitBtn').is_enabled()

    _pick(page, '#uom-sel-1', 'Case')                                 # the unit picker shows unit names
    page.wait_for_timeout(300)
    case = page.evaluate("() => String(units.find(u => u.code === 'CASE').id)")
    assert page.locator('#uom-sel-1').input_value() == case
    assert _inventory(page, 1) == ['', '', '']
    assert page.locator('#submitBtn').is_disabled()
    assert page.locator('#saveHint').inner_text().strip() == (
        'Line 1: JUICE BOX OF 24 is sold in PC and kept in CANS; a line in CASE cannot be shown in the inventory '
        'unit. Use PC or CANS.')
    assert errors == [], errors


def test_the_sales_order_box_asks_for_the_inventory_unit(logged_in_sales_page, sales_e2e_server):
    page = logged_in_sales_page
    _open_so(page, sales_e2e_server)
    _pick(page, '#prod-sel-1', '+ Add Product')
    page.wait_for_selector('#productQuickAddOverlay', state='visible')
    assert 'A product used on a Sales Order needs its Inventory Unit and Inventory Qty per Unit.' in (
        page.locator('#productQuickAddForm').inner_text())
    page.fill('#pqa-name', 'NO INVENTORY UNIT PRODUCT')
    page.select_option('#pqa-default_unit_of_measure_id', label='PC — Piece')
    page.click('#productQuickAddSubmit')
    page.wait_for_selector('#productQuickAddError', state='visible')
    assert page.locator('#productQuickAddError').inner_text().strip() == (
        'A product used on a Sales Order needs its Inventory Unit and Inventory Qty per Unit.')
    assert page.locator('#productQuickAddOverlay').is_visible()
