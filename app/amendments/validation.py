"""Shared amendment validation.

Generalised from app/sales_orders/revisions.py::validate_amendment, which remains
the working reference for Sales Orders. Every rule here exists because it failed
in production once; see the invariant comments before simplifying anything.

Nothing in this module raises or mutates -- the route flashes what it returns and
re-renders, so a crafted POST must produce messages, not a 500.
"""
from decimal import Decimal, InvalidOperation

# SQLite does NOT enforce Numeric precision, so an out-of-range value is stored
# verbatim: Decimal('1E+9999') lands in the row as `inf`, and every later
# open-quantity computation on that line is then infinite. The column bound is
# not a bound at all unless this guard applies it.
MAX_LINE_QUANTITY = Decimal('99999999999.9999')


class _OutOfRange:
    """Distinct from None. None means 'could not be parsed at all'; this means
    'parsed fine, but refused as out of range'. Overloading None for both made
    the per-item loop report a value it had already rejected as unreadable --
    a user-facing lie: it read fine, it was simply too large."""

    def __repr__(self):
        return '<OUT_OF_RANGE>'


OUT_OF_RANGE = _OutOfRange()


class _Unreadable:
    """Distinct from None for the same reason OUT_OF_RANGE is.

    None now means the quantity was **legitimately absent** -- the key was
    missing, or empty, or the JSON null. This means the caller sent something
    that could not be parsed as a number at all.

    Collapsing the two refused an ordinary Purchase Request line: the column is
    nullable and its create parser keeps a line carrying a product OR a
    description, so a requisition legitimately recording "Cement, quantity to
    follow" could not be amended -- not even re-saved unchanged, which the spec
    requires to be a no-op -- and the refusal claimed the value "could not be
    read" when it had read perfectly and simply was not there.
    """

    def __repr__(self):
        return '<UNREADABLE>'


UNREADABLE = _Unreadable()


def parse_submission(new_lines, id_key):
    """(submitted, errors) from raw POSTed line JSON.

    `submitted` maps existing line id -> Decimal | None | OUT_OF_RANGE.
    Lines with no id are new rows and are omitted: they have no existing row to guard.

    Keyed PER ROW on `id_key`, never aggregated per product. An order may
    legitimately carry several lines of one product; an earlier Sales Order version
    aggregated per product and compared that total against every line sharing it, so
    [row A -> 0, row B -> 5000] passed -- a fully-consumed row could be zeroed while a
    sibling absorbed the number. Verified exploitable. Per-row keying makes that shape
    unrepresentable. VALIDATION MUST MIRROR APPLICATION: the applier must key on the
    same identity.
    """
    submitted = {}
    errors = []

    # `new_lines` is whatever json.loads() made of the POSTed field, so it can be
    # any JSON value -- not just an array. `for line in (new_lines or [])` raised
    # TypeError on 123 / true / 1.5, and the PO route calls validate_amendment
    # OUTSIDE its try block, so that was an unhandled 500 rather than a refusal:
    # the exact outcome this module's docstring says cannot happen. The two
    # non-raising shapes were no better -- a string iterated its CHARACTERS and an
    # object its KEYS, each producing one bogus per-element message. `null` was
    # worse still: `new_lines or []` swallowed it and every existing line then
    # fell into the removal branch, which is one of the two doors that emptied an
    # approved document (the other is an explicit `[]`, a legitimate submission
    # the DOCUMENT must judge -- see PurchaseOrder.has_approvable_line).
    if not isinstance(new_lines, list):
        return submitted, ['Malformed submission: expected a list of lines. '
                           'Reload the document and try again.']

    for line in new_lines:
        # new_lines comes straight from json.loads(request.form[...]), so it can be
        # any JSON shape at all. Anything that is not an object is malformed input.
        if not isinstance(line, dict):
            errors.append('Malformed submission: expected a line object. '
                          'Reload the document and try again.')
            continue

        raw_id = line.get(id_key)
        try:
            item_id = int(raw_id) if raw_id not in (None, '', 'null') else None
        except (ValueError, TypeError):
            # Unparseable id -- treat as a NEW line rather than raising.
            item_id = None

        raw_qty = line.get('quantity')
        try:
            qty = Decimal(str(raw_qty)) if raw_qty not in (None, '', 'null') else None
        except (InvalidOperation, TypeError, ValueError):
            # UNREADABLE, not None and NOT 0. Zero is the most destructive value
            # here; None now means "legitimately absent", which some documents
            # allow (see the sentinel's docstring).
            qty = UNREADABLE
        # Decimal accepts 'NaN'/'Infinity' happily; a later ordered comparison
        # against a quiet NaN signals InvalidOperation -- a 500, not a refusal.
        if qty is not None and qty is not UNREADABLE and not qty.is_finite():
            # NaN and Infinity parse cleanly and are neither absent nor merely
            # too large, so they get their own message rather than borrowing the
            # range one. They must still REFUSE rather than silently null: an
            # id-less row carrying 'Infinity' used to pass straight through to
            # the column, and a later ordered comparison against a quiet NaN
            # signals InvalidOperation -- a 500, not a flashed refusal.
            errors.append('Quantity %s is not a valid number.' % qty)
            qty = OUT_OF_RANGE
        # is_finite() does NOT catch this: Decimal('1E+9999') is perfectly finite,
        # merely far larger than the column can hold.
        elif (qty is not None and qty is not UNREADABLE
                and abs(qty) > MAX_LINE_QUANTITY):
            errors.append('Quantity %s is out of range (maximum %s).'
                          % (qty, MAX_LINE_QUANTITY))
            qty = OUT_OF_RANGE

        # The range check runs for EVERY row, new ones included, and only then do
        # id-less rows drop out. It used to `continue` before this point, so a new
        # line carried no bound at all: {"<id>": null, "quantity": "1E+9999"} was
        # accepted and stored as Decimal('Infinity'). Once a converted Purchase
        # Order copies that value, po_line_open_qty returns Infinity - received
        # forever and the over-receiving guard is permanently satisfied.
        if item_id is None:
            continue

        if item_id in submitted:
            errors.append('Malformed submission: two lines target the same original '
                          'row (id %s). Reload the document and try again.' % item_id)
            continue
        submitted[item_id] = qty

    return submitted, errors


def _line_label(line):
    # The product NAME, not the retired code (CODE-2, owner 20 Dec 2026).
    product = getattr(line, 'product', None)
    if product is not None and getattr(product, 'name', None):
        return product.name
    return 'line %s' % line.line_number


def _qty(value):
    """Display-format a quantity for a refusal message.

    consumed_qty() reads back through a Numeric(15,4) column, so SQLAlchemy's
    scale-preserving result processor hands back e.g. Decimal('4.0000') for a
    value of 4 -- correct arithmetically, but "below the 4.0000 already
    received" reads like a formatting bug to the user. Strip the DB scale
    padding to the value's natural precision, same convention as
    app/sales_orders/revisions.py::_s.

    Never raises. Decimal(str(x)) signals InvalidOperation for None, for the
    OUT_OF_RANGE sentinel and for any unparsed string -- and this is a MESSAGE
    formatter, called only to explain a refusal the caller has already decided on.
    Every call site guards its argument today, so the fallback is unreachable; a
    formatter that can 500 the request it exists to describe is still the wrong
    shape, in a module whose headline promise is that it does not raise.
    """
    try:
        value = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return '?'
    if not value.is_finite():
        return '?'
    if value == 0:
        value = abs(value)  # Decimal('-0') == Decimal('0') but renders '-0'
    return format(value.normalize(), 'f')


def validate_amendment(document, new_lines, id_key):
    """Refusal messages for a proposed amendment; [] if allowed.

    Pure: never raises, never mutates. The route flashes these and re-renders.

    The document supplies consumed_qty(line), has_any_child_reference(line) and
    child_document_label. Nothing here knows what kind of document it is.
    """
    submitted, errors = parse_submission(new_lines, id_key)

    for line in document.line_items:
        label = _line_label(line)
        consumed = document.consumed_qty(line)

        if line.id not in submitted:
            # ORDER IS LOAD-BEARING: consumed > 0 FIRST, then the reference check.
            # has_any_child_reference is a strict SUPERSET of consumed > 0, so
            # checking it first would make this branch dead code -- and its message
            # is the actionable one. The generic message tells the user to cancel
            # the child document, which for a committed receipt reverses real
            # postings.
            if consumed > 0:
                errors.append(
                    '%s: cannot remove a line with %s already received.'
                    % (label, _qty(consumed)))
            elif document.has_any_child_reference(line):
                errors.append(
                    '%s: cannot remove a line referenced by a %s (draft or '
                    'otherwise). Cancel or edit that %s first.'
                    % (label, document.child_document_label,
                       document.child_document_label))
            continue

        new_qty = submitted[line.id]
        if new_qty is OUT_OF_RANGE:
            continue  # already refused above, with its own message
        if new_qty is UNREADABLE:
            errors.append('%s: could not read the submitted quantity. Re-enter it '
                          'and try again.' % label)
            continue
        if new_qty is None:
            # LEGITIMATELY ABSENT. Whether that is allowed is the document's call,
            # not this module's: a Purchase Order line without a quantity is
            # meaningless, while a requisition recording "Cement, quantity to
            # follow" is an ordinary thing to write down. Defaults to required, so
            # every existing adopter keeps today's behaviour unchanged.
            if getattr(document, 'LINE_QUANTITY_REQUIRED', True):
                errors.append('%s: could not read the submitted quantity. Re-enter '
                              'it and try again.' % label)
            # Nothing to compare against the floor -- and a document that allows an
            # absent quantity cannot have consumed one either.
            continue
        if new_qty < consumed:
            errors.append('%s: new quantity %s is below the %s already received.'
                          % (label, _qty(new_qty), _qty(consumed)))

    return errors
