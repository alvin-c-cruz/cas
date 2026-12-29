"""The packing line printed under an item on the SO, Job Order Slip, DR and SI (PK-1).

Work order 2026-12-20-product-packing-line. Owner, 20 Dec 2026: "PK-1 A" (a packing field on the
product), "PK-2: fix the packing line when the document is saved", "PK-3: drafts get the packing
line when next saved", "PK-4 A".

The product says what one case holds: its case unit (CASE, BOX), the content per case (50 PACKS,
16 KG, 24 CANS) and an optional pack text ("X 100 G"). A document line in the content unit is
counted in whole cases, with any part case added in the content unit; a line already in the case
unit is its own case count. A line in any other unit, or of less than one case, gets no packing
line rather than a wrong one. The line never changes the quantity, unit, price or amount
(INV-1 A, 3 Dec 2026).

PK-2 A: the text is worked out when the document line is SAVED and stored on the line
(`packing_line` on SO, DR and SI items), so a document reprints exactly as it was issued even if the
product's packing changes later. `line_packing(item)` is what the save paths call.
"""
from decimal import Decimal, InvalidOperation


def _num(value):
    """1250 -> '1,250'; 2.5 -> '2.5'; 100.0000 -> '100'."""
    d = Decimal(str(value)).normalize()
    if d == d.to_integral_value():
        return f'{int(d):,}'
    return format(d, ',f')


def _plural(code, count):
    """The case word: CASE -> CASES, BOX -> BOXES when more than one. A code already plural stays."""
    word = code.strip().upper()
    if count == 1 or word.endswith('S'):
        return word
    if word.endswith(('X', 'CH', 'SH', 'Z')):
        return word + 'ES'
    return word + 'S'


def _code(unit):
    code = getattr(unit, 'code', None)
    return code.strip().upper() if code and code.strip() else None


def _same_unit(a, b_unit, b_text):
    """Is unit record *a* the line's unit (record b_unit, or typed text b_text)?"""
    if a is None:
        return False
    if b_unit is not None:
        if getattr(a, 'id', None) is not None and getattr(a, 'id', None) == getattr(b_unit, 'id', None):
            return True
        return _code(a) is not None and _code(a) == _code(b_unit)
    return bool(b_text and b_text.strip()) and _code(a) == b_text.strip().upper()


def packing_line(product, quantity, unit, uom_text=None):
    """The packing line for *quantity* of *product* in *unit* (or typed *uom_text*), or None."""
    if product is None:
        return None
    case_unit = getattr(product, 'case_unit', None)
    content = getattr(product, 'case_content_qty', None)
    content_unit = getattr(product, 'case_content_unit', None)
    if case_unit is None or content_unit is None or content is None:
        return None
    try:
        qty = Decimal(str(quantity)) if quantity is not None else None
        content = Decimal(str(content))
    except (InvalidOperation, ValueError):
        return None
    if qty is None or qty <= 0 or content <= 0:
        return None
    if unit is None and not (uom_text and uom_text.strip()):
        return None

    if _same_unit(case_unit, unit, uom_text):
        cases, rest = qty, Decimal('0')
    elif _same_unit(content_unit, unit, uom_text):
        cases, rest = divmod(qty, content)
    else:
        return None
    if cases < 1 or cases != cases.to_integral_value():
        return None

    text = f'{_num(cases)} {_plural(_code(case_unit), cases)} X {_num(content)} {_code(content_unit)}'
    pack = (getattr(product, 'pack_text', None) or '').strip()
    if pack:
        text += f' {pack.upper()}'
    if rest:
        text += f' + {_num(rest)} {_code(content_unit)}'
    return text


def _resolve(item, rel, fk):
    """item.<rel>, or the row its <fk> names when the relationship is not loaded yet.

    The row is looked up by its id first: a line just built from the form carries ids only (its
    relationships stay None until a flush), and on the SO amend path a loaded relationship can hold
    an instance no longer bound to the session, whose own relationships then cannot load.
    session.get returns the session's bound copy from the identity map. The lookup runs with
    autoflush off, so working it out never INSERTs the pending document early (see the autoflush
    note in sales_orders.views._apply_amended_so_lines).
    """
    from app import db
    ident = getattr(item, fk, None)
    if not ident:
        return getattr(item, rel, None)
    from app.products.models import Product
    from app.units_of_measure.models import UnitOfMeasure
    model = Product if rel == 'product' else UnitOfMeasure
    with db.session.no_autoflush:
        return db.session.get(model, ident)


def line_packing(item):
    """The packing line for a SO, DR or SI line being saved (duck-typed), or None.

    A DR line delivering against an SO line takes its product, unit and typed unit from that SO
    line, as its print does; a DR line without one (DR-NOSO) uses its own unit, else the product's.
    """
    from app import db
    soi = getattr(item, 'sales_order_item', None)
    if soi is None and getattr(item, 'sales_order_item_id', None):
        from app.sales_orders.models import SalesOrderItem
        with db.session.no_autoflush:
            soi = db.session.get(SalesOrderItem, item.sales_order_item_id)
    source = soi if soi is not None else item
    product = _resolve(source, 'product', 'product_id')
    if hasattr(item, 'own_unit_of_measure_id') and soi is None:
        unit = (_resolve(item, 'own_unit_of_measure', 'own_unit_of_measure_id')
                or (product.default_unit_of_measure if product is not None else None))
        uom_text = None
    else:
        unit = _resolve(source, 'unit_of_measure', 'unit_of_measure_id')
        uom_text = getattr(source, 'uom_text', None)
    return packing_line(product, getattr(item, 'quantity', None), unit, uom_text)
