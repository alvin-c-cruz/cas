"""PK-1 (work order 2026-12-20-product-packing-line): the packing line printed under an item.

Owner, 20 Dec 2026: "PK-1 A" (a packing field on the product), "PK-2: fix the packing line when the
document is saved", "PK-3: drafts get the packing line when next saved", "PK-4 A".
The line never changes the quantity, the unit, the price or the amount (INV-1 A, 3 Dec 2026).
"""
from decimal import Decimal
from types import SimpleNamespace as NS

from app.products.packing import packing_line

CASE = NS(id=6, code='CASE')
BOX = NS(id=20, code='BOX')
KG = NS(id=8, code='KG')
PACKS = NS(id=14, code='PACKS')
CANS = NS(id=18, code='CANS')
PCS = NS(id=1, code='PCS')


def _product(case_unit=CASE, qty='40', unit=PACKS, text='X 250 G'):
    return NS(case_unit=case_unit, case_content_qty=None if qty is None else Decimal(qty),
              case_content_unit=unit, pack_text=text)


def test_a_line_in_the_content_unit_is_counted_in_cases():
    """1,200 PACKS, 40 per case."""
    assert packing_line(_product(), Decimal('1200'), PACKS) == '30 CASES X 40 PACKS X 250 G'


def test_a_part_case_is_added_in_the_content_unit():
    """5,000 KG in 12 kg cases."""
    product = _product(qty='12', unit=KG, text=None)
    assert packing_line(product, Decimal('5000'), KG) == '416 CASES X 12 KG + 8 KG'


def test_a_line_sold_by_the_case_counts_its_own_quantity():
    """100 CASE, 40 pouches of 250 g each."""
    product = _product(unit=PCS)
    assert packing_line(product, Decimal('100.0000'), CASE) == '100 CASES X 40 PCS X 250 G'


def test_thousands_are_grouped():
    """48,000 CANS, 24 per case."""
    product = _product(qty='24', unit=CANS, text='X 250 ML')
    assert packing_line(product, Decimal('48000'), CANS) == '2,000 CASES X 24 CANS X 250 ML'


def test_one_case_reads_singular_and_box_pluralises_to_boxes():
    product = _product(case_unit=BOX, qty='12', unit=KG, text=None)
    assert packing_line(product, Decimal('12'), KG) == '1 BOX X 12 KG'
    assert packing_line(product, Decimal('24'), KG) == '2 BOXES X 12 KG'


def test_a_line_in_another_unit_gets_no_packing_line():
    assert packing_line(_product(), Decimal('5'), KG) is None


def test_less_than_one_case_gets_no_packing_line():
    assert packing_line(_product(qty='12', unit=KG, text=None), Decimal('4'), KG) is None


def test_a_product_without_packing_gets_no_packing_line():
    assert packing_line(_product(case_unit=None, qty=None, unit=None, text=None),
                        Decimal('100'), PACKS) is None
    assert packing_line(None, Decimal('100'), PACKS) is None


def test_no_quantity_or_no_unit_gets_no_packing_line():
    assert packing_line(_product(), None, PACKS) is None
    assert packing_line(_product(), Decimal('0'), PACKS) is None
    assert packing_line(_product(), Decimal('100'), None) is None


def test_a_typed_unit_is_matched_by_its_code():
    """A line may carry its unit as text (uom_text) rather than a unit record."""
    assert packing_line(_product(), Decimal('80'), None, uom_text='packs') == '2 CASES X 40 PACKS X 250 G'


def test_a_fractional_content_divides_exactly():
    product = _product(qty='2.5', unit=KG, text=None)
    assert packing_line(product, Decimal('10'), KG) == '4 CASES X 2.5 KG'
