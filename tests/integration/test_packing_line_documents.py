"""PK-1: the packing line, saved on the SO, DR and SI lines and printed under the item.

Work order app-docs/bug-reports/2026-12-20-product-packing-line.md. Owner, 20 Dec 2026 (in the root,
relayed): "PK-1 A", "PK-2: fix the packing line when the document is saved", "PK-3: drafts get the
packing line when next saved", "PK-4 A".

Figures are made up: 1,200 PACKS of a 250 g pack in cases of 40, and 5,000 KG of a bulk product in
12 kg cases.
"""
import datetime
import json
import re
from decimal import Decimal

import pytest

from app import db
from app.delivery_receipts.models import DeliveryReceipt
from app.products.models import Product
from app.sales_invoices.models import SalesInvoice
from app.sales_orders.models import SalesOrder

from tests.integration._so_helpers import (  # noqa: F401 (autouse fixture)
    sales_orders_module_enabled, _login, _select_branch, _customer,
)

pytestmark = [pytest.mark.integration, pytest.mark.sales_orders]

PACK_LINE = '30 CASES X 40 PACKS X 250 G'


def _uom(code):
    from app.units_of_measure.models import UnitOfMeasure
    u = UnitOfMeasure.query.filter_by(code=code).first()
    if u is None:
        u = UnitOfMeasure(code=code, name=code, is_active=True)
        db.session.add(u); db.session.commit()
    return u


def _packed(packed=True):
    """Sold in PACKS, kept in KG (0.25 per pack); a CASE holds 40 PACKS of 250 G."""
    p = Product(name='SAMPLE SNACK 250G', default_unit_of_measure_id=_uom('PACKS').id,
                inventory_unit_id=_uom('KG').id, inventory_qty_per_unit=Decimal('0.25'), is_active=True)
    if packed:
        _pack(p)
    db.session.add(p); db.session.commit()
    return p


def _pack(p, content='40', unit='PACKS', text='X 250 G'):
    p.case_unit_id = _uom('CASE').id
    p.case_content_qty = Decimal(content)
    p.case_content_unit_id = _uom(unit).id
    p.pack_text = text


def _bulk():
    """Sold and kept in KG; 12 KG to a case."""
    p = Product(name='SAMPLE BULK PRODUCT', default_unit_of_measure_id=_uom('KG').id,
                inventory_unit_id=_uom('KG').id, inventory_qty_per_unit=Decimal('1'), is_active=True)
    _pack(p, content='12', unit='KG', text=None)
    db.session.add(p); db.session.commit()
    return p


def _plain():
    p = Product(name='SAMPLE JUICE 250ML', default_unit_of_measure_id=_uom('CAN').id,
                inventory_unit_id=_uom('CAN').id, inventory_qty_per_unit=Decimal('1'), is_active=True)
    db.session.add(p); db.session.commit()
    return p


def _ln(product, qty, unit, price='100.00', so_item_id=None):
    d = {'product_id': str(product.id), 'quantity': qty, 'unit_price': price,
         'uom_id': str(_uom(unit).id), 'uom_text': None, 'vat_category': 'V12', 'vat_rate': '12'}
    if so_item_id is not None:
        d['so_item_id'] = so_item_id
    return d


def _so_payload(customer, lines, number='SO-PK-0001'):
    return {'so_number': number, 'order_date': '2026-12-20', 'customer_id': str(customer.id),
            'customer_name': customer.name, 'payment_terms': 'Net 30', 'notes': '',
            'line_items': json.dumps(lines)}


@pytest.fixture
def signed_in(client, db_session, admin_user, main_branch, sales_orders_module_enabled):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for key in ('products', 'units_of_measure', 'delivery_receipts'):
        AppSettings.set_setting(f'module_enabled:{key}', '1')
    AppSettings.set_setting('sv_print_access', 'draft_and_posted')
    db_session.commit(); clear_module_config_cache()
    _login(client, admin_user); _select_branch(client, main_branch.id)
    return client


def _create_so(client, db_session, lines, number='SO-PK-0001'):
    c = _customer(db_session)
    resp = client.post('/sales-orders/create', data=_so_payload(c, lines, number))
    assert resp.status_code == 302, resp.get_data(as_text=True)[:2000]
    return SalesOrder.query.filter_by(so_number=number).one(), c


def _text(html):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html))


def _setting(db_session, key, value):
    from app.settings import AppSettings
    AppSettings.set_setting(key, value); db_session.commit()


# ---- the Sales Order --------------------------------------------------------------------------------------------

def test_saving_an_so_line_saves_its_packing_line(signed_in, db_session):
    so, _ = _create_so(signed_in, db_session, [_ln(_packed(), '1200', 'PACKS'), _ln(_plain(), '250', 'CAN')])
    assert [li.packing_line for li in so.line_items] == [PACK_LINE, None]


def test_the_so_page_print_and_job_order_slip_show_the_packing_line(signed_in, db_session):
    so, _ = _create_so(signed_in, db_session, [_ln(_packed(), '1200', 'PACKS')])
    assert PACK_LINE in _text(signed_in.get(f'/sales-orders/{so.id}').get_data(as_text=True))
    assert PACK_LINE in _text(signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True))
    slip = signed_in.get(f'/sales-orders/{so.so_number}/print-job-order').get_data(as_text=True)
    assert PACK_LINE in _text(slip)


def test_the_so_print_keeps_a_ten_row_grid_counting_the_packing_rows(signed_in, db_session):
    so, _ = _create_so(signed_in, db_session, [_ln(_packed(), '1200', 'PACKS'), _ln(_plain(), '250', 'CAN')])
    page = signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True)
    body = re.search(r'<table class="particulars".*?<tbody>(.*?)</tbody>', page, re.S).group(1)
    rows = re.findall(r'<tr[^>]*>', body)
    assert len(rows) == 10
    assert sum('so-packing' in r for r in rows) == 1
    assert sum('so-filler' in r for r in rows) == 7


def test_an_so_without_packing_prints_no_packing_row(signed_in, db_session):
    so, _ = _create_so(signed_in, db_session, [_ln(_plain(), '250', 'CAN')])
    page = signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True)
    assert 'so-packing' not in page and 'packing-line' not in page
    body = re.search(r'<table class="particulars".*?<tbody>(.*?)</tbody>', page, re.S).group(1)
    assert sum('so-filler' in r for r in re.findall(r'<tr[^>]*>', body)) == 9


def test_the_so_pre_printed_band_gives_the_packing_line_its_own_row(signed_in, db_session):
    _setting(db_session, 'so_print_form', 'preprinted')
    so, _ = _create_so(signed_in, db_session, [_ln(_packed(), '1200', 'PACKS'), _ln(_plain(), '250', 'CAN')])
    page = signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True)
    product_col = re.search(r'data-col="product".*?</div>\s*</div>', page, re.S).group(0)
    assert PACK_LINE in product_col
    # every visible column carries the extra row, so the next item stays level across the band
    for col in re.findall(r'<div class="pp-col[^"]*" data-col="(\w+)"', page):
        block = re.search(r'data-col="%s".*?(?=<div class="pp-col|</div>\s*</div>\s*</div>)' % col, page, re.S).group(0)
        assert block.count('pp-packing') == 1, col


def test_a_saved_packing_line_does_not_change_when_the_product_does(signed_in, db_session):
    """PK-2 A: the line reprints as issued."""
    packed = _packed()
    so, _ = _create_so(signed_in, db_session, [_ln(packed, '1200', 'PACKS')])
    so.status = 'confirmed'; db.session.commit()
    _pack(packed, content='20'); db.session.commit()
    db.session.expire_all()
    assert SalesOrder.query.get(so.id).line_items[0].packing_line == PACK_LINE
    assert PACK_LINE in _text(signed_in.get(f'/sales-orders/{so.id}/print').get_data(as_text=True))


def test_a_draft_saved_before_packing_gets_the_line_when_next_saved(signed_in, db_session):
    """PK-3 A."""
    packed = _packed(packed=False)
    so, c = _create_so(signed_in, db_session, [_ln(packed, '1200', 'PACKS')])
    assert so.line_items[0].packing_line is None
    _pack(packed); db.session.commit()
    data = _so_payload(c, [_ln(packed, '1200', 'PACKS')])
    data['row_version'] = str(so.row_version)
    resp = signed_in.post(f'/sales-orders/{so.id}/edit', data=data)
    assert resp.status_code == 302
    db.session.expire_all()
    assert SalesOrder.query.get(so.id).line_items[0].packing_line == PACK_LINE


# ---- the Delivery Receipt ---------------------------------------------------------------------------------------

def test_a_dr_counts_the_cases_it_delivers(signed_in, db_session, main_branch):
    so, _ = _create_so(signed_in, db_session, [_ln(_packed(), '1200', 'PACKS')])
    so.status = 'confirmed'; db.session.commit()
    lines = json.dumps([{'sales_order_item_id': so.line_items[0].id, 'delivered_quantity': '600'}])
    signed_in.post('/delivery-receipts/create', data={
        'sales_order_id': so.id, 'delivery_date': '2026-12-21', 'lines': lines}, follow_redirects=True)
    dr = DeliveryReceipt.query.filter_by(sales_order_id=so.id).one()
    assert dr.line_items[0].packing_line == '15 CASES X 40 PACKS X 250 G'
    assert '15 CASES X 40 PACKS X 250 G' in _text(signed_in.get(f'/delivery-receipts/{dr.id}').get_data(as_text=True))
    assert '15 CASES X 40 PACKS X 250 G' in _text(signed_in.get(f'/delivery-receipts/{dr.id}/print').get_data(as_text=True))
    _setting(db_session, 'dr_print_form', 'preprinted')
    assert '15 CASES X 40 PACKS X 250 G' in signed_in.get(f'/delivery-receipts/{dr.id}/print').get_data(as_text=True)


def test_a_dr_without_an_order_adds_the_part_case(signed_in, db_session):
    bulk = _bulk()
    c = _customer(db_session)
    signed_in.post('/delivery-receipts/create', data={
        'sales_order_id': '0', 'dr_source': 'none', 'customer_id': str(c.id), 'delivery_date': '2026-12-21',
        'direct_lines': json.dumps([{'product_id': bulk.id, 'uom_id': None, 'delivered_quantity': '5000'}])},
        follow_redirects=True)
    dr = DeliveryReceipt.query.order_by(DeliveryReceipt.id.desc()).first()
    assert dr.line_items[0].packing_line == '416 CASES X 12 KG + 8 KG'


# ---- the Sales Invoice ------------------------------------------------------------------------------------------

def _si(signed_in, db_session, product, qty, unit):
    from tests.conftest import assign_control_accounts
    from app.accounts.models import Account
    for code, name, atype, nb in (('10201', 'Accounts Receivable - Trade', 'Asset', 'debit'),
                                  ('20201', 'Output VAT', 'Liability', 'credit'),
                                  ('10212', 'Creditable WHT Receivable', 'Asset', 'debit')):
        if Account.query.filter_by(code=code).first() is None:
            db.session.add(Account(code=code, name=name, account_type=atype, normal_balance=nb, is_active=True))
    db.session.commit()
    assign_control_accounts(db_session)
    rev = Account.query.filter_by(code='40100').first()
    if rev is None:
        rev = Account(code='40100', name='Sales', account_type='Income', normal_balance='credit', is_active=True)
        db.session.add(rev); db.session.commit()
    c = _customer(db_session)
    line = {'description': product.name, 'amount': '120000.00', 'quantity': qty, 'unit_price': '100.00',
            'uom_id': str(_uom(unit).id), 'uom_text': None, 'product_id': str(product.id),
            'vat_category': 'V12', 'account_id': rev.id, 'wt_id': None}
    resp = signed_in.post('/sales-invoices/create', data={
        'invoice_number': 'SI-PK-0001', 'invoice_date': datetime.date.today().isoformat(),
        'due_date': datetime.date.today().isoformat(),
        'customer_id': str(c.id), 'payment_terms': 'Net 30', 'notes': 'Sample order',
        'line_items': json.dumps([line])})
    assert resp.status_code == 302
    return SalesInvoice.query.filter_by(invoice_number='SI-PK-0001').one()


def test_an_si_line_saves_and_prints_its_packing_line(signed_in, db_session):
    si = _si(signed_in, db_session, _packed(), '1200', 'PACKS')
    assert si.line_items[0].packing_line == PACK_LINE
    assert PACK_LINE in _text(signed_in.get(f'/sales-invoices/{si.id}').get_data(as_text=True))
    assert PACK_LINE in _text(signed_in.get(f'/sales-invoices/{si.id}/print').get_data(as_text=True))


def test_the_si_pre_printed_end_marker_sits_below_the_packing_row(signed_in, db_session):
    _setting(db_session, 'sv_print_form', 'preprinted')
    si = _si(signed_in, db_session, _packed(), '1200', 'PACKS')
    page = signed_in.get(f'/sales-invoices/{si.id}/print').get_data(as_text=True)
    assert PACK_LINE in page
    assert re.search(r'data-endmark="1"[^>]*data-rows="2"', page)


# ---- the product ------------------------------------------------------------------------------------------------

def _product_form(**packing):
    data = {'name': 'SAMPLE PRODUCT 250G', 'is_active': '1', 'default_unit_of_measure_id': '',
            'inventory_unit_id': '', 'inventory_qty_per_unit': '', 'default_account_id': '', 'category_id': '',
            'costing_method': '', 'case_unit_id': '', 'case_content_qty': '', 'case_content_unit_id': '',
            'pack_text': ''}
    data.update(packing)
    return data


def test_the_product_form_saves_the_packing(signed_in, db_session):
    case, pcs = _uom('CASE'), _uom('PCS')
    signed_in.post('/products/create', data=_product_form(
        case_unit_id=str(case.id), case_content_qty='40', case_content_unit_id=str(pcs.id), pack_text='x 250 g'))
    p = Product.query.filter_by(name='SAMPLE PRODUCT 250G').one()
    assert (p.case_unit_id, p.case_content_qty, p.case_content_unit_id, p.pack_text) == (
        case.id, Decimal('40'), pcs.id, 'X 250 G')
    from app.audit.models import AuditLog
    assert AuditLog.query.filter_by(module='products', record_id=p.id, action='create').count() == 1


@pytest.mark.parametrize('partial', [
    {'case_unit_id': 'CASE'},
    {'case_content_qty': '40'},
    {'pack_text': 'X 250 G'},
    {'case_unit_id': 'CASE', 'case_content_qty': '40'},
], ids=['unit-only', 'qty-only', 'text-only', 'no-content-unit'])
def test_the_product_form_refuses_half_a_packing(signed_in, db_session, partial):
    data = {k: (str(_uom(v).id) if k.endswith('unit_id') else v) for k, v in partial.items()}
    resp = signed_in.post('/products/create', data=_product_form(**data))
    assert Product.query.filter_by(name='SAMPLE PRODUCT 250G').first() is None
    assert 'fill the Case Unit, the Content per Case and its Content Unit together' in resp.get_data(as_text=True)
