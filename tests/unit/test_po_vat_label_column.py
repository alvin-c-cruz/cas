"""PO-VAT: which overlay column carries the "Add : VAT" label.

The label goes in the VISIBLE column printed immediately left of the amount, so a
layout that hides Unit Price still labels the VAT figure instead of printing a bare
number. See vat_label_column() in app/purchase_orders/models.py.
"""
import pytest

from app.purchase_orders.models import vat_label_column

pytestmark = [pytest.mark.unit]


def _cols(**visible):
    # Philgen "Manila" x positions for the right-hand boxes.
    xs = {'description': 300, 'quantity': 468, 'uom': 524, 'unit_price': 578, 'amount': 647}
    return [{'key': k, 'x': x, 'visible': visible.get(k, True)} for k, x in xs.items()]


def test_unit_price_carries_the_label_when_visible():
    assert vat_label_column(_cols()) == 'unit_price'


def test_a_hidden_unit_price_hands_the_label_to_the_next_visible_column_left():
    assert vat_label_column(_cols(unit_price=False)) == 'uom'


def test_columns_right_of_the_amount_are_never_chosen():
    cols = _cols(unit_price=False, uom=False, quantity=False, description=False)
    cols.append({'key': 'pr_number', 'x': 700, 'visible': True})
    assert vat_label_column(cols) is None


def test_no_label_column_when_the_amount_itself_is_hidden():
    assert vat_label_column(_cols(amount=False)) is None
