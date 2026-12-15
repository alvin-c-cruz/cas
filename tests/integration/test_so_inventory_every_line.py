"""SO-INV-SAME: every Sales Order line shows its COMPANY INVENTORY figures.

Owner, 3 Dec 2026 (typed in the root, relayed word for word), on Philgen SO 0007 (Memer PO 3146), line 3,
MEMER MANGO NECTAR 250ML, 250 CAN @ 39.20, product 867 (selling unit CAN, inventory unit CAN, qty per unit 1):
  - ~15:17, rewriting the root's "250 CAN nectar @ 39.20 | blank, already in cans" as
    "250 CAN nectar @ 39.20 | 250 CAN nectar @ 39.20";
  - ~15:25: "all line items should have inventory unit, regardless if the are the same with customer PO";
  - 18:00: "in SO0007 this line item should also have nventory Qty    Inventory Unit    Inventory Price".
His answers to the proposal (work order app-docs/bug-reports/2026-12-03-so-inventory-columns-same-unit.md):
  - 18:14 "SO-INV-1 A": CAS won't save an SO line until its product has an inventory unit and qty per unit; adding a
    product from the SO asks for both;
  - 18:22 "SO-INV-2 A": CAS refuses, on an SO line, a unit that is neither the product's selling unit nor its
    inventory unit; a product sold in its own stock unit keeps today's rule (616: KG master, PACKS orders).
So:
  1. a line already in the inventory unit shows the same figures (factor 1), whatever the product's factor;
  2. saving refuses a line whose product has no inventory unit or no qty per unit, naming the product -- on create,
     on edit, on amend and when a quotation becomes an SO; a header-only save of an older order is still allowed;
  3. saving refuses a line in a third unit, naming the units;
  4. the SO's "Add product" box asks for both fields; the other seven forms' boxes are unchanged.
"""
import datetime
import json
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app import db
from app.sales_orders.models import SalesOrder, SalesOrderItem

from tests.integration._so_helpers import (
    sales_orders_module_enabled, _login, _select_branch, _customer,
)

pytestmark = [pytest.mark.integration, pytest.mark.sales_orders]

NO_INVENTORY_UNIT = ('has no Inventory Unit and Inventory Qty per Unit. Set both on the product '
                     'before using it on a Sales Order.')


def _uom(code):
    from app.units_of_measure.models import UnitOfMeasure
    u = UnitOfMeasure.query.filter_by(code=code).first()
    if u is None:
        u = UnitOfMeasure(code=code, name=code, is_active=True)
        db.session.add(u); db.session.commit()
    return u


def _product(name, factor, inventory_unit='KG', selling_unit='PACKS', no_unit=False):
    """factor None = no inventory unit at all; no_unit=True = a factor but no unit (only possible outside the form)."""
    from app.products.models import Product
    p = Product(name=name,
                default_unit_of_measure_id=_uom(selling_unit).id if selling_unit else None,
                inventory_unit_id=(_uom(inventory_unit).id if factor is not None and not no_unit else None),
                inventory_qty_per_unit=factor, is_active=True)
    db.session.add(p); db.session.commit()
    return p


def _nectar():
    """Philgen product 867 as the root set it on 3 Dec: sold in CAN, kept in CAN, 1 per unit."""
    return _product('MEMER MANGO NECTAR 250ML', Decimal('1'), inventory_unit='CAN', selling_unit='CAN')


def _juice_box():
    return _product('MANGO JUICE BOX (24 CANS)', Decimal('24'), inventory_unit='CANS', selling_unit='BOX')


def _line(so, n, product, qty, price, unit='PACKS', uom_text=None):
    item = SalesOrderItem(sales_order_id=so.id, line_number=n, product_id=product.id,
                          quantity=Decimal(qty), unit_price=Decimal(price),
                          unit_of_measure_id=_uom(unit).id if unit else None, uom_text=uom_text,
                          vat_category='V12', vat_rate=Decimal('12'))
    item.calculate_amounts()
    db.session.add(item)
    return item


def _so(db_session, branch, number='SO-INV-0007', status='draft'):
    c = _customer(db_session)
    so = SalesOrder(so_number=number, order_date=datetime.date(2026, 12, 3),
                    customer_id=c.id, customer_name='MEMER FOOD DEALER', customer_po_number='3146',
                    branch_id=branch.id, payment_terms='Net 30', status=status)
    db.session.add(so); db.session.flush()
    return so


def _finish(so):
    db.session.flush()
    so.calculate_totals()
    db.session.commit()
    return so


# ---- 1. the line already in the inventory unit -------------------------------------------------------------------

def test_so_0007_line_3_shows_250_can_at_39_20(db_session, main_branch):
    so = _so(db_session, main_branch)
    _line(so, 1, _nectar(), '250', '39.20', unit='CAN')
    line = _finish(so).line_items[0]
    assert line.amount == Decimal('9800.00')
    assert (line.inventory_quantity, line.inventory_unit_code, line.inventory_unit_price) == (
        Decimal('250'), 'CAN', Decimal('39.20'))


def test_a_kg_line_of_a_product_kept_in_kg_shows_the_same_figures(db_session, main_branch):
    """SO 0005's shape: sold in KG, kept in KG -- shown, no longer left blank."""
    so = _so(db_session, main_branch)
    _line(so, 1, _product('DRIED MANGO REGULAR', Decimal('1'), selling_unit=None), '50', '800.00', unit='KG')
    line = _finish(so).line_items[0]
    assert (line.inventory_quantity, line.inventory_unit_code, line.inventory_unit_price) == (
        Decimal('50'), 'KG', Decimal('800.00'))


def test_a_line_in_the_inventory_unit_is_not_multiplied_by_the_factor(db_session, main_branch):
    """The factor counts per selling unit (5 KG per CASE); 100 KG ordered is 100 KG, not 500."""
    so = _so(db_session, main_branch)
    gianna = _product("GIANNA'S PREMIUM DRIED MANGO 100G X 50 POUCHES", Decimal('5'), selling_unit='CASE')
    _line(so, 1, gianna, '100', '950.00', unit='KG')
    _line(so, 2, gianna, '100', '4750.00', unit='CASE')
    in_kg, in_case = _finish(so).line_items
    assert (in_kg.inventory_quantity, in_kg.inventory_unit_price) == (Decimal('100'), Decimal('950.00'))
    assert (in_case.inventory_quantity, in_case.inventory_unit_price) == (Decimal('500'), Decimal('950.00'))


def test_a_product_sold_in_its_own_stock_unit_shows_both_kinds_of_line(db_session, main_branch):
    """Philgen 616: KG in the master, ordered in PACKS (x 0.1) or in KG (as is)."""
    so = _so(db_session, main_branch)
    papaya = _product('A ONE DRIED PAPAYA CHUNKS 100g', Decimal('0.1'), selling_unit='KG')
    _line(so, 1, papaya, '300', '67.20', unit='PACKS')
    _line(so, 2, papaya, '30', '672.00', unit='KG')
    in_packs, in_kg = _finish(so).line_items
    assert (in_packs.inventory_quantity, in_packs.inventory_unit_price) == (Decimal('30'), Decimal('672.00'))
    assert (in_kg.inventory_quantity, in_kg.inventory_unit_price) == (Decimal('30'), Decimal('672.00'))


def test_a_typed_unit_equal_to_the_inventory_unit_shows_the_same_figures(db_session, main_branch):
    so = _so(db_session, main_branch)
    _line(so, 1, _product('TYPED KG PAPAYA', Decimal('0.1')), '20', '1000.00', unit=None, uom_text='kg')
    line = _finish(so).line_items[0]
    assert (line.inventory_quantity, line.inventory_unit_code) == (Decimal('20'), 'KG')


# ---- the total -----------------------------------------------------------------------------------------------------

def test_an_order_all_in_one_inventory_unit_now_gets_its_total(db_session, main_branch):
    """SO 0005's shape: two lines sold in KG -- before, both were blank and the order had no total."""
    so = _so(db_session, main_branch)
    _line(so, 1, _product('MANGO REGULAR', Decimal('1'), selling_unit='KG'), '400', '800.00', unit='KG')
    _line(so, 2, _product('PAPAYA CHUNKS', Decimal('1'), selling_unit='KG'), '6100', '500.00', unit='KG')
    so = _finish(so)
    assert (so.inventory_total, so.inventory_total_unit) == (Decimal('6500'), 'KG')


def test_so_0007_mixing_kg_and_can_still_has_no_total(db_session, main_branch):
    so = _so(db_session, main_branch)
    _line(so, 1, _product("GIANNA'S 100G X 50", Decimal('5'), selling_unit='CASE'), '100', '4750.00', unit='CASE')
    _line(so, 2, _nectar(), '250', '39.20', unit='CAN')
    so = _finish(so)
    assert [li.inventory_unit_code for li in so.line_items] == ['KG', 'CAN']
    assert so.inventory_total is None and so.inventory_total_unit is None


# ---- the printout, the detail page and the Job Order Slip ----------------------------------------------------------

def _cells(row_html):
    import html as html_mod
    return [html_mod.unescape(re.sub(r'<[^>]+>', '', c)).strip()
            for c in re.findall(r'<td[^>]*>(.*?)</td>', row_html, re.S)]


@pytest.fixture
def signed_in(client, db_session, admin_user, main_branch, sales_orders_module_enabled):
    _login(client, admin_user); _select_branch(client, main_branch.id)
    return client


def test_the_print_shows_the_same_unit_line(signed_in, db_session, main_branch):
    so = _so(db_session, main_branch)
    _line(so, 1, _nectar(), '250', '39.20', unit='CAN')
    so = _finish(so)
    page = signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True)
    table = re.search(r'<table class="particulars".*?</table>', page, re.S).group(0)
    body = re.search(r'<tbody.*?</tbody>', table, re.S).group(0)
    first = re.findall(r'<tr[^>]*>.*?</tr>', body, re.S)[0]
    assert _cells(first) == ['1', 'MEMER MANGO NECTAR 250ML', '250', 'CAN', '39.20', '250', 'CAN', '39.20',
                             '9,800.00']
    foot = re.search(r'<tfoot.*?</tfoot>', table, re.S).group(0)
    assert _cells(foot) == ['Total', '250', 'CAN', '', '9,800.00']


def test_the_detail_page_and_the_job_order_slip_show_the_same_unit_line(signed_in, db_session, main_branch):
    so = _so(db_session, main_branch)
    _line(so, 1, _nectar(), '250', '39.20', unit='CAN')
    so = _finish(so)
    detail = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', signed_in.get(f'/sales-orders/{so.id}').get_data(as_text=True)))
    assert re.search(r'\b250 CAN 39\.20 250 CAN 39\.20\b', detail), 'the detail page does not show the line twice'
    slip = signed_in.get(f'/sales-orders/{so.so_number}/print-job-order').get_data(as_text=True)
    row = re.findall(r'<tr>\s*<td class="qty">.*?</tr>', slip, re.S)[0]
    assert _cells(row)[:4] == ['250', 'CAN', '250', 'CAN']


# ---- 2 and 3. saving -----------------------------------------------------------------------------------------------

def _payload(customer, lines, number='SO-INV-SAVE-1', **extra):
    data = {'so_number': number, 'order_date': '2026-12-03', 'customer_id': str(customer.id),
            'customer_name': customer.name, 'payment_terms': 'Net 30', 'notes': '',
            'line_items': json.dumps(lines)}
    data.update(extra)
    return data


def _ln(product, qty='10', price='100.00', unit=None, uom_text=None, so_item_id=None):
    d = {'product_id': str(product.id), 'quantity': qty, 'unit_price': price,
         'uom_id': str(_uom(unit).id) if unit else None, 'uom_text': uom_text,
         'vat_category': 'V12', 'vat_rate': '12'}
    if so_item_id is not None:
        d['so_item_id'] = so_item_id
    return d


def _flashes(resp):
    import html as html_mod
    return html_mod.unescape(resp.get_data(as_text=True))


@pytest.mark.parametrize('no_unit', [False, True], ids=['neither', 'factor-without-unit'])
def test_create_refuses_a_product_without_an_inventory_unit(signed_in, db_session, no_unit):
    c = _customer(db_session)
    bare = _product('A ONE DRIED MANGO SLICES 100g', Decimal('0.1') if no_unit else None, no_unit=no_unit)
    resp = signed_in.post('/sales-orders/create', data=_payload(c, [_ln(bare, unit='PACKS')]),
                          follow_redirects=True)
    assert SalesOrder.query.filter_by(so_number='SO-INV-SAVE-1').first() is None
    assert f'Line 1: A ONE DRIED MANGO SLICES 100g {NO_INVENTORY_UNIT}' in _flashes(resp)


def test_create_names_the_line_that_is_refused(signed_in, db_session):
    c = _customer(db_session)
    lines = [_ln(_nectar(), qty='250', price='39.20', unit='CAN'),
             _ln(_product('SARANGANI FARMS MANGO NECTAR 250ML', None, selling_unit='CAN'), unit='CAN')]
    resp = signed_in.post('/sales-orders/create', data=_payload(c, lines), follow_redirects=True)
    assert SalesOrder.query.filter_by(so_number='SO-INV-SAVE-1').first() is None
    assert f'Line 2: SARANGANI FARMS MANGO NECTAR 250ML {NO_INVENTORY_UNIT}' in _flashes(resp)


def test_create_saves_lines_in_the_selling_unit_or_the_inventory_unit(signed_in, db_session):
    c = _customer(db_session)
    box = _juice_box()
    papaya = _product('A ONE DRIED PAPAYA CHUNKS 100g', Decimal('0.1'), selling_unit='KG')
    lines = [_ln(box, qty='10', price='1200.00', unit='BOX'), _ln(box, qty='24', price='50.00', unit='CANS'),
             _ln(papaya, qty='300', price='67.20', unit='PACKS'), _ln(_nectar(), qty='250', price='39.20'),
             _ln(box, qty='5', price='1200.00', unit=None, uom_text='box')]
    resp = signed_in.post('/sales-orders/create', data=_payload(c, lines))
    assert resp.status_code == 302, _flashes(resp)
    so = SalesOrder.query.filter_by(so_number='SO-INV-SAVE-1').one()
    assert [li.inventory_quantity for li in so.line_items] == [
        Decimal('240'), Decimal('24'), Decimal('30'), Decimal('250'), Decimal('120')]


@pytest.mark.parametrize('unit, uom_text', [('CASE', None), (None, 'case')], ids=['master-unit', 'typed-unit'])
def test_create_refuses_a_line_in_a_third_unit(signed_in, db_session, unit, uom_text):
    c = _customer(db_session)
    resp = signed_in.post('/sales-orders/create',
                          data=_payload(c, [_ln(_juice_box(), qty='10', price='1200.00', unit=unit, uom_text=uom_text)]),
                          follow_redirects=True)
    assert SalesOrder.query.filter_by(so_number='SO-INV-SAVE-1').first() is None
    assert ('Line 1: MANGO JUICE BOX (24 CANS) is sold in BOX and kept in CANS; a line in CASE cannot be '
            'shown in the inventory unit. Use BOX or CANS.') in _flashes(resp)


def test_a_refused_create_keeps_the_typed_lines(signed_in, db_session):
    c = _customer(db_session)
    bare = _product('KEEP MY LINES MANGO', None)
    resp = signed_in.post('/sales-orders/create', data=_payload(c, [_ln(bare, qty='7', unit='PACKS')]),
                          follow_redirects=True)
    assert re.search(r'"product_id":\s*"?%d"?' % bare.id, resp.get_data(as_text=True))


def _stored_so(db_session, branch, product, status, unit='PACKS'):
    so = _so(db_session, branch, number=f'SO-INV-OLD-{status}', status=status)
    _line(so, 1, product, '2000', '100.80', unit=unit)
    return _finish(so)


def test_edit_refuses_a_product_without_an_inventory_unit(signed_in, db_session, main_branch):
    bare = _product('OLD MANGO SLICES 100g', None)
    so = _stored_so(db_session, main_branch, bare, 'draft')
    data = _payload(so.customer, [_ln(bare, qty='2500', unit='PACKS')], number=so.so_number,
                    row_version=str(so.row_version))
    resp = signed_in.post(f'/sales-orders/{so.id}/edit', data=data, follow_redirects=True)
    db_session.refresh(so)
    assert so.line_items[0].quantity == Decimal('2000')
    assert f'Line 1: OLD MANGO SLICES 100g {NO_INVENTORY_UNIT}' in _flashes(resp)


def test_a_header_only_edit_of_an_older_order_still_saves(signed_in, db_session, main_branch):
    """The lines are not written, so there is nothing for the rule to guard: the notes can still be corrected."""
    bare = _product('OLD MANGO SLICES 100g', None)
    so = _stored_so(db_session, main_branch, bare, 'draft')
    data = _payload(so.customer, [_ln(bare, qty='2000', unit='PACKS')], number=so.so_number,
                    row_version=str(so.row_version), lines_unchanged='1', notes='CORRECTED NOTE')
    signed_in.post(f'/sales-orders/{so.id}/edit', data=data, follow_redirects=True)
    db_session.refresh(so)
    assert so.notes == 'CORRECTED NOTE'


def test_amend_refuses_a_product_without_an_inventory_unit(signed_in, db_session, main_branch):
    bare = _product('OLD MANGO SLICES 100g', None)
    so = _stored_so(db_session, main_branch, bare, 'confirmed')
    item = so.line_items[0]
    data = _payload(so.customer, [_ln(bare, qty='2500', unit='PACKS', so_item_id=item.id)], number=so.so_number,
                    row_version=str(so.row_version), amend_reason='Customer raised the order quantity')
    resp = signed_in.post(f'/sales-orders/{so.id}/amend', data=data, follow_redirects=True)
    db_session.refresh(item)
    assert item.quantity == Decimal('2000')
    assert f'Line 1: OLD MANGO SLICES 100g {NO_INVENTORY_UNIT}' in _flashes(resp)


def test_amend_refuses_a_line_in_a_third_unit(signed_in, db_session, main_branch):
    box = _juice_box()
    so = _stored_so(db_session, main_branch, box, 'confirmed', unit='BOX')
    item = so.line_items[0]
    data = _payload(so.customer, [_ln(box, qty='10', price='1200.00', unit='CASE', so_item_id=item.id)],
                    number=so.so_number, row_version=str(so.row_version),
                    amend_reason='Customer changed the unit ordered')
    resp = signed_in.post(f'/sales-orders/{so.id}/amend', data=data, follow_redirects=True)
    db_session.refresh(item)
    assert item.unit_of_measure.code == 'BOX'
    assert 'a line in CASE cannot be shown in the inventory unit. Use BOX or CANS.' in _flashes(resp)


# ---- a quotation becoming a Sales Order ----------------------------------------------------------------------------

@pytest.fixture
def quotations_on(db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for k in ('quotations', 'sales_orders', 'products', 'units_of_measure'):
        AppSettings.set_setting(f'module_enabled:{k}', '1')
    db_session.commit(); clear_module_config_cache()
    yield
    clear_module_config_cache()


def _sent_quote(client, db_session, product):
    from app.quotations.models import Quotation
    c = _customer(db_session)
    lines = json.dumps([{'product_id': str(product.id), 'quantity': '2', 'unit_price': '100.00',
                         'vat_category': 'V12', 'vat_rate': '12'}])
    client.post('/quotations/create', data={
        'customer_id': str(c.id), 'quotation_date': date.today().isoformat(),
        'valid_until': (date.today() + timedelta(days=31)).isoformat(), 'vat_treatment': 'inclusive',
        'payment_terms': 'Net 30', 'lines': lines}, follow_redirects=True)
    q = Quotation.query.order_by(Quotation.id.desc()).first()
    client.post(f'/quotations/{q.id}/send', follow_redirects=True)
    db_session.refresh(q)
    assert q.status == 'sent'
    return q


def test_accepting_a_quotation_refuses_a_product_without_an_inventory_unit(signed_in, db_session, quotations_on):
    q = _sent_quote(signed_in, db_session, _product('QUOTED MANGO', None))
    resp = signed_in.post(f'/quotations/{q.id}/accept', follow_redirects=True)
    db_session.refresh(q)
    assert q.status == 'sent' and q.sales_order_id is None
    assert SalesOrder.query.count() == 0
    assert f'Line 1: QUOTED MANGO {NO_INVENTORY_UNIT}' in _flashes(resp)


def test_accepting_a_quotation_with_inventory_units_still_makes_the_order(signed_in, db_session, quotations_on):
    q = _sent_quote(signed_in, db_session, _product('QUOTED NECTAR', Decimal('1'), inventory_unit='CAN',
                                                    selling_unit='CAN'))
    signed_in.post(f'/quotations/{q.id}/accept', follow_redirects=True)
    db_session.refresh(q)
    assert q.status == 'accepted' and q.sales_order_id is not None


# ---- 4. the SO's "Add product" box ---------------------------------------------------------------------------------

def _quick_add(client, flag, **fields):
    data = {'name': 'QUICK NECTAR', 'is_active': '1', 'inventory_unit_id': '', 'inventory_qty_per_unit': ''}
    data.update(fields)
    if flag:
        data['inventory_unit_required'] = '1'
    return client.post('/products/create', data=data, headers={'X-Requested-With': 'XMLHttpRequest'})


@pytest.fixture
def products_on(db_session):
    from app import cache
    from app.settings import AppSettings
    AppSettings.set_setting('module_enabled:products', '1')
    db_session.commit(); cache.clear()
    yield
    cache.clear()


def test_the_so_box_refuses_a_product_without_an_inventory_unit(signed_in, db_session, products_on):
    from app.products.models import Product
    resp = _quick_add(signed_in, flag=True)
    assert resp.status_code == 400
    assert resp.get_json()['errors'] == {
        'inventory_unit_id': 'A product used on a Sales Order needs its Inventory Unit and Inventory Qty per Unit.'}
    assert Product.query.filter_by(name='QUICK NECTAR').first() is None


def test_the_so_box_saves_a_product_with_both(signed_in, db_session, products_on):
    from app.products.models import Product
    can = _uom('CAN')
    resp = _quick_add(signed_in, flag=True, inventory_unit_id=str(can.id), inventory_qty_per_unit='1')
    assert resp.status_code == 200 and resp.get_json()['ok'] is True
    assert Product.query.filter_by(name='QUICK NECTAR').one().inventory_unit_id == can.id


def test_the_other_boxes_still_save_a_product_without_an_inventory_unit(signed_in, db_session, products_on):
    from app.products.models import Product
    resp = _quick_add(signed_in, flag=False)
    assert resp.status_code == 200 and resp.get_json()['ok'] is True
    assert Product.query.filter_by(name='QUICK NECTAR').one().inventory_unit_id is None


def _box_tag(html):
    return re.search(r'<form[^>]*id="productQuickAddForm"[^>]*>', html).group(0)


def test_only_the_sales_order_box_asks_for_the_inventory_unit(signed_in, db_session, products_on):
    from app import cache
    from app.settings import AppSettings
    AppSettings.set_setting('module_enabled:sales_orders', '1'); db_session.commit(); cache.clear()
    so_page = signed_in.get('/sales-orders/create').get_data(as_text=True)
    si_page = signed_in.get('/sales-invoices/create').get_data(as_text=True)
    assert 'data-inventory-required="1"' in _box_tag(so_page)
    assert 'data-inventory-required' not in _box_tag(si_page)
    assert 'A product used on a Sales Order needs its Inventory Unit and Inventory Qty per Unit.' in so_page


def test_the_box_script_sends_the_requirement(app):
    from pathlib import Path
    js = (Path(app.root_path) / 'static/product-quick-add.js').read_text(encoding='utf-8')
    assert "form.dataset.inventoryRequired === '1'" in js
    assert "fd.append('inventory_unit_required', '1')" in js


# ---- the form's own check, before the save -------------------------------------------------------------------------

def test_the_so_form_checks_the_two_rules_before_saving(signed_in, db_session):
    """The screen mirrors the server: the same two messages block the Save button (validateForm)."""
    page = signed_in.get('/sales-orders/create').get_data(as_text=True)
    assert 'function inventoryRule(item)' in page
    assert NO_INVENTORY_UNIT in page
    assert 'cannot be shown in the inventory unit. Use ' in page
