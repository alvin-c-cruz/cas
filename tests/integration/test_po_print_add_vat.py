"""PO-VAT: a VAT-exclusive PO prints an "Add : VAT" line before its total.

Owner, 16 Dec 2026 12:40 (root, about PO 01356 on the test server): "there should be a
line to add VAT before total... see how the ric legacy PO app is doing this". Decided
12:44, "go with CAS's picks for the PO VAT line":

  * PO-VAT-1 A -- VAT-EXCLUSIVE POs only. Every other treatment prints its total alone.
  * PO-VAT-2 A -- on the pre-printed overlay the rows go INSIDE the line band, straight
    after the lines, the way RIC's legacy pad flows: the lines' sum on the NOTHING
    FOLLOWS row, then one "Add : VAT" row. The total keeps its own positioned field.
    No designer field, no saved-layout change.
  * PO-VAT-3 A -- the wording "Add : VAT", verbatim from the legacy app.
  * The standard form gets Subtotal, Add : VAT and Total.

Before this, PO 01356 printed seventeen lines adding to 66,439.12 directly under a total
of 74,411.81, with nothing on the paper to say where the difference came from.

The amounts are the PO's own STORED header figures. On an exclusive PO each line's own
vat_amount still holds the inclusive extraction (PO 01356: lines sum to 7,118.51 while
the header says 7,972.69), so summing line VAT would print the wrong figure.
"""
import re
from datetime import date
from decimal import Decimal

import pytest

from app import db
from app.purchase_orders.models import PurchaseOrder, PurchaseOrderItem

pytestmark = [pytest.mark.integration, pytest.mark.purchase_orders]


@pytest.fixture
def po_modules(db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for k in ('products', 'purchase_orders'):
        AppSettings.set_setting(f'module_enabled:{k}', '1')
    db_session.commit(); clear_module_config_cache()
    yield
    clear_module_config_cache()


@pytest.fixture
def preprinted(po_modules, db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    AppSettings.set_setting('po_print_form', 'preprinted')
    db_session.commit(); clear_module_config_cache()


@pytest.fixture
def standard_form(po_modules, db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    AppSettings.set_setting('po_print_form', 'current')
    db_session.commit(); clear_module_config_cache()


def _login(client, user, branch):
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id); sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


# Two lines from PO 01356 itself. Each line's vat_amount is the INCLUSIVE extraction the
# app stores (1,342.00 -> 143.79; 813.12 -> 87.12), exactly as on the live order.
LINES = [(1, 'ANALYSIS', '1342.00', '143.79'), (2, 'ANALYSIS', '813.12', '87.12')]


def _po(vendor, branch, number, treatment, lines=LINES):
    po = PurchaseOrder(po_number=number, order_date=date(2026, 12, 4),
                       vendor_id=vendor.id, branch_id=branch.id,
                       status='approved', vat_treatment=treatment)
    db.session.add(po); db.session.flush()
    for n, desc, amount, line_vat in lines:
        amt = Decimal(amount)
        db.session.add(PurchaseOrderItem(
            purchase_order_id=po.id, line_number=n, description=desc,
            quantity=Decimal('1'), unit_price=amt, amount=amt, line_total=amt,
            vat_category='V12SV', vat_rate=Decimal('12'), vat_amount=Decimal(line_vat)))
    db.session.flush()
    db.session.refresh(po)
    po.calculate_totals()
    db.session.commit()
    return po


def _get(client, po):
    r = client.get(f'/purchase-orders/{po.id}/print')
    assert r.status_code == 200, f'print route returned {r.status_code}'
    return r.get_data(as_text=True)


def _columns(html):
    """{col_key: [cell text, ...]} -- same slicing as test_po_overlay_grouped_render.py."""
    assert 'ppCanvas' in html, 'this is not the overlay -- the standard form rendered'
    band = html[html.index('class="pp-lineitems"'):]
    marks = [(m.start(), m.group(1)) for m in re.finditer(r'data-col="([^"]+)"', band)]
    out = {}
    for n, (pos, key) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(band)
        cells = re.findall(r'<div class="pp-cell"[^>]*>(.*?)</div>', band[pos:end], re.S)
        out[key] = [' '.join(c.split()) for c in cells]
    return out


def _foot_rows(html):
    """The standard form's <tfoot> rows, each as its cell texts."""
    foot = html[html.index('<tfoot>'):html.index('</tfoot>')]
    rows = re.findall(r'<tr>(.*?)</tr>', foot, re.S)
    return [[' '.join(c.split()) for c in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', r, re.S)]
            for r in rows]


# --------------------------------------------------------------------------- #
# The pre-printed overlay (what Philgen prints)                               #
# --------------------------------------------------------------------------- #

def test_overlay_exclusive_po_adds_the_vat_row_after_the_lines(
        client, db_session, accountant_user, main_branch, vl_vendor, preprinted):
    """Legacy order: lines' sum on the NOTHING FOLLOWS row, then "Add : VAT" + VAT."""
    po = _po(vl_vendor, main_branch, 'PO-VAT-1', 'exclusive')
    assert (po.subtotal, po.vat_amount, po.total_amount) == (
        Decimal('2155.12'), Decimal('258.61'), Decimal('2413.73'))
    _login(client, accountant_user, main_branch)

    cols = _columns(_get(client, po))
    # heading, 2 lines, terminator, VAT row
    assert cols['description'][-2] == '- NOTHING FOLLOWS -'
    assert cols['amount'][-2] == '2,155.12'
    assert cols['unit_price'][-1] == 'Add : VAT'
    assert cols['amount'][-1] == '258.61'


def test_overlay_vat_row_keeps_every_column_stack_the_same_length(
        client, db_session, accountant_user, main_branch, vl_vendor, preprinted):
    """Registration guard: the added row must be a cell in EVERY stack."""
    po = _po(vl_vendor, main_branch, 'PO-VAT-2', 'exclusive')
    _login(client, accountant_user, main_branch)

    cols = _columns(_get(client, po))
    counts = {k: len(v) for k, v in cols.items()}
    assert len(set(counts.values())) == 1, f'column stacks disagree: {counts}'
    assert counts['amount'] == 5, counts  # 1 heading + 2 lines + terminator + VAT row
    assert cols['description'][-1] == ''
    assert cols['line_number'][-1] == ''


def test_overlay_total_field_still_prints_the_total(
        client, db_session, accountant_user, main_branch, vl_vendor, preprinted):
    po = _po(vl_vendor, main_branch, 'PO-VAT-3', 'exclusive')
    _login(client, accountant_user, main_branch)

    html = _get(client, po)
    assert re.search(r'data-el="total_amount"[^>]*>\s*2,413\.73\s*<', html), \
        'the positioned total field no longer carries the total'


def test_overlay_prints_the_stored_header_vat_not_the_sum_of_line_vat(
        client, db_session, accountant_user, main_branch, vl_vendor, preprinted):
    """Lines' own VAT sums to 230.91 (the inclusive extraction); the order's VAT is 258.61."""
    po = _po(vl_vendor, main_branch, 'PO-VAT-4', 'exclusive')
    _login(client, accountant_user, main_branch)

    html = _get(client, po)
    assert '258.61' in html
    assert '230.91' not in html


@pytest.mark.parametrize('treatment', ['inclusive', 'exempt', 'zero_rated', 'non_vat'])
def test_overlay_other_treatments_print_no_vat_row(
        client, db_session, accountant_user, main_branch, vl_vendor, preprinted, treatment):
    po = _po(vl_vendor, main_branch, f'PO-VAT-5-{treatment}', treatment)
    _login(client, accountant_user, main_branch)

    html = _get(client, po)
    assert 'Add : VAT' not in html
    cols = _columns(html)
    assert len(cols['amount']) == 4, cols['amount']  # heading + 2 lines + terminator
    assert cols['amount'][-1] == '', 'the terminator row must stay blank in the amount column'


# --------------------------------------------------------------------------- #
# The standard form                                                           #
# --------------------------------------------------------------------------- #

def test_standard_form_exclusive_po_foot_reads_subtotal_add_vat_total(
        client, db_session, accountant_user, main_branch, vl_vendor, standard_form):
    po = _po(vl_vendor, main_branch, 'PO-VAT-6', 'exclusive')
    _login(client, accountant_user, main_branch)

    html = _get(client, po)
    assert 'ppCanvas' not in html, 'the overlay rendered, not the standard form'
    assert _foot_rows(html) == [
        ['Subtotal', '', '2,155.12'],
        ['Add : VAT', '', '258.61'],
        ['Total', 'PHP', '2,413.73'],
    ]


@pytest.mark.parametrize('treatment', ['inclusive', 'exempt', 'zero_rated', 'non_vat'])
def test_standard_form_other_treatments_print_the_total_alone(
        client, db_session, accountant_user, main_branch, vl_vendor, standard_form, treatment):
    po = _po(vl_vendor, main_branch, f'PO-VAT-7-{treatment}', treatment)
    _login(client, accountant_user, main_branch)

    html = _get(client, po)
    assert 'Add : VAT' not in html
    assert _foot_rows(html) == [['Total', 'PHP', '2,155.12']]
