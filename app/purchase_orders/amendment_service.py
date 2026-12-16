"""Staff change-request flow for approved Purchase Orders (PO-CR, owner 16 Dec 2026:
"use the change request like the PR for PO").

A mirror of app/purchase_requests/amendment_service.py, and bound by the same rule:
**staff write only to the request row; the order is changed exclusively by
`apply_request`, which runs the SAME validator and the SAME applier the approver's
Amend runs** (`validate_amendment` and `purchase_orders.views._apply_po_amendment`).
Two appliers would eventually disagree.

The one deliberate difference from the requisition: a PO request carries the HEADER
as well as the lines (PO-CR-1 A), because Amend can change both and the case that
started this -- PO 01356 -- was a header change (its VAT type).
"""
from datetime import date

from app import db
from app.amendments.service import write_revision
from app.amendments.validation import validate_amendment
from app.purchase_orders.amendment_models import PurchaseOrderAmendmentRequest
from app.purchase_orders.models import PurchaseOrder, VAT_TREATMENT_LABELS
from app.utils import ph_now

PENDING = PurchaseOrderAmendmentRequest.STATUS_PENDING

#: The header fields a request proposes -- exactly the ones amend() writes, in the
#: order the review page lists them. (label, key)
HEADER_FIELDS = (
    ('Order Date', 'order_date'),
    ('Expected Date', 'expected_date'),
    ('Vendor', 'vendor_id'),
    ('Currency', 'currency'),
    ('VAT Treatment', 'vat_treatment'),
    ('Payment Terms', 'payment_terms'),
    ('Reference', 'reference'),
    ('Purpose', 'purpose'),
    ('Notes', 'notes'),
    ('Requested by', 'requested_by'),
    ('Prepared by', 'prepared_by'),
    ('Checked by', 'checked_by'),
    ('Approved by', 'approved_by'),
)
HEADER_KEYS = tuple(k for _label, k in HEADER_FIELDS)
_DATE_KEYS = ('order_date', 'expected_date')


# ----------------------------------------------------------------- queries
def pending_request_for(po_id):
    """The one pending request for this order, or None."""
    return (PurchaseOrderAmendmentRequest.query
            .filter_by(purchase_order_id=po_id, status=PENDING)
            .first())


def pending_requests_for_branches(branch_ids):
    """Every pending request in the given branches, newest first (a SET of ids)."""
    if not branch_ids:
        return []
    return (PurchaseOrderAmendmentRequest.query
            .filter(PurchaseOrderAmendmentRequest.status == PENDING,
                    PurchaseOrderAmendmentRequest.branch_id.in_(branch_ids))
            .order_by(PurchaseOrderAmendmentRequest.created_at.desc())
            .all())


# ----------------------------------------------------------------- header
def header_from_form(form):
    """The proposed header as plain JSON values (dates as ISO strings).

    Values are kept AS SUBMITTED -- no stripping, no blank-to-None. amend() reads
    its header through this too, and _apply_po_amendment applies exactly the
    normalisation amend() always did; normalising here as well would quietly
    change what an ordinary Amend stores.
    """
    out = {}
    for key in HEADER_KEYS:
        value = getattr(form, key).data
        if key in _DATE_KEYS:
            value = value.isoformat() if value else None
        elif key == 'vendor_id':
            value = int(value) if value else None
        out[key] = value
    return out


def header_of(po):
    """The order's CURRENT header in the same shape as header_from_form()."""
    out = {}
    for key in HEADER_KEYS:
        value = getattr(po, key, None)
        if key in _DATE_KEYS:
            value = value.isoformat() if value else None
        out[key] = value
    return out


def header_values(header):
    """header_from_form()'s JSON shape back to the Python values amend() assigns."""
    out = dict(header)
    for key in _DATE_KEYS:
        out[key] = date.fromisoformat(out[key]) if out.get(key) else None
    return out


def _display(key, value):
    # Compared as displayed text, so None, '' and '  ' are one "blank" and a
    # trailing space is not a change.
    if isinstance(value, str):
        value = value.strip()
    if value in (None, ''):
        return ''
    if key == 'vendor_id':
        from app.vendors.models import Vendor
        v = db.session.get(Vendor, int(value))
        return v.name if v else '#%s' % value
    if key == 'vat_treatment':
        return VAT_TREATMENT_LABELS.get(value, value)
    if key in _DATE_KEYS:
        try:
            return date.fromisoformat(value).strftime('%b %d, %Y')
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def diff_header(current, proposed):
    """[{'label', 'before', 'after'}] for every header field the request changes.

    A key the proposal does not carry is NOT a change -- an unreadable or partial
    proposal must never read as "clear this field".
    """
    rows = []
    for label, key in HEADER_FIELDS:
        if key not in proposed:
            continue
        before, after = _display(key, current.get(key)), _display(key, proposed.get(key))
        if before != after:
            rows.append({'label': label, 'before': before, 'after': after})
    return rows


# ----------------------------------------------------------------- lines
def current_lines(po):
    """The order's lines as the request form's starting point."""
    return [li.to_dict() for li in po.line_items]


LINE_FIELDS = ('product_name', 'description', 'quantity', 'uom_label', 'unit_price', 'amount')


def diff_lines(current, proposed):
    """Rows for the approver's before/after table, matched by the line's own id
    (`po_item_id`), never by position. Same rules as the requisition's diff_lines.
    """
    def _product_name(row):
        if row.get('product_name'):
            return row['product_name']
        pid = row.get('product_id')
        if pid in (None, '', 'null'):
            return ''
        from app.products.models import Product
        p = db.session.get(Product, int(pid))
        return p.name if p else ''

    def _uom_label(row):
        for key in ('uom_label', 'uom_display'):
            if row.get(key):
                return row[key]
        uid = row.get('unit_of_measure_id') or row.get('uom_id')
        if uid not in (None, '', 'null'):
            from app.units_of_measure.models import UnitOfMeasure
            u = db.session.get(UnitOfMeasure, int(uid))
            if u:
                return u.code
        return row.get('uom_text') or ''

    def _num(v, places=None):
        if v in (None, '', 'null'):
            return ''
        try:
            f = float(v)
        except (TypeError, ValueError):
            return str(v).strip()
        # 1 and 1.00 are the same number; comparing strings is how an untouched
        # line reads as MODIFIED.
        return ('{:,.%df}' % places).format(f) if places is not None else '%g' % f

    def norm(row):
        return {
            'product_name': _product_name(row),
            'description': (row.get('description') or '').strip(),
            'quantity': _num(row.get('quantity')),
            'uom_label': _uom_label(row),
            'unit_price': _num(row.get('unit_price'), 2),
            'amount': _num(row.get('amount'), 2),
        }

    by_id = {str(r['id']): r for r in current if r.get('id') is not None}
    rows, seen = [], set()
    for row in proposed:
        raw_id = row.get('po_item_id') or row.get('id')
        key = str(raw_id) if raw_id not in (None, '') else None
        if key is not None and key in by_id:
            seen.add(key)
            before, after = norm(by_id[key]), norm(row)
            changed = [f for f in LINE_FIELDS if before[f] != after[f]]
            rows.append({'kind': 'modified' if changed else 'unchanged',
                         'changed': changed, 'before': before, 'after': after})
        else:
            rows.append({'kind': 'added', 'changed': list(LINE_FIELDS),
                         'before': None, 'after': norm(row)})
    for key, row in by_id.items():
        if key not in seen:
            rows.append({'kind': 'removed', 'changed': list(LINE_FIELDS),
                         'before': norm(row), 'after': None})
    return rows


def change_count(header_rows, line_rows):
    """Header fields changed + lines that differ -- the Action Items subtitle reads this."""
    return len(header_rows) + sum(1 for r in line_rows if r['kind'] != 'unchanged')


# ----------------------------------------------------------------- mutations
class AmendmentRequestError(ValueError):
    """Refusal a route should flash verbatim."""


def create_request(po, user, reason, header, proposed_lines):
    """File a request. Adds to the session; the caller commits."""
    reason = (reason or '').strip()
    if len(reason) < PurchaseOrderAmendmentRequest.MIN_REASON_LEN:
        raise AmendmentRequestError(
            'Give a reason of at least %d characters -- it becomes the permanent '
            'record of why this approved order changed.'
            % PurchaseOrderAmendmentRequest.MIN_REASON_LEN)
    if po.status == 'draft':
        raise AmendmentRequestError('A draft Purchase Order is edited, not amended.')
    if po.status not in PurchaseOrder.AMEND_STATUSES:
        raise AmendmentRequestError(
            'A Purchase Order with status "%s" cannot be amended.' % po.status)
    if pending_request_for(po.id) is not None:
        raise AmendmentRequestError(
            'This Purchase Order already has a change request awaiting review.')

    # Validate the PROPOSAL now, not only at approval, so the requester hears at
    # once and an unapprovable request never sits in an approver's queue.
    errors = validate_amendment(po, proposed_lines, 'po_item_id')
    if errors:
        raise AmendmentRequestError(errors[0])

    req = PurchaseOrderAmendmentRequest(
        purchase_order_id=po.id,
        branch_id=po.branch_id,
        requested_by_id=user.id,
        request_reason=reason,
    )
    # Keep only the header fields this request CHANGES. The proposal is applied
    # on top of the order as it stands at approval, so an approver's own Amend in
    # the meantime survives every field the requester never touched.
    current = header_of(po)
    changed = {k: v for k, v in header.items()
               if k in HEADER_KEYS and _display(k, v) != _display(k, current.get(k))}
    req.set_proposed({'header': changed, 'lines': proposed_lines})
    db.session.add(req)
    return req


def apply_request(req, approver):
    """Approve: apply the proposal through Amend's own applier and append a revision.

    Re-validates at APPLY time: receiving is not blocked while a request waits
    (PO-CR-2 A), so the order may have moved since it was filed.
    Adds to the session; the caller commits. Returns the DocumentRevision.
    """
    from app.purchase_orders.views import _apply_po_amendment

    if not req.is_pending:
        raise AmendmentRequestError('This request has already been %s.' % req.status)

    po = db.session.get(PurchaseOrder, req.purchase_order_id)
    if po is None:
        raise AmendmentRequestError('The Purchase Order no longer exists.')
    if po.status not in PurchaseOrder.AMEND_STATUSES:
        raise AmendmentRequestError(
            'Purchase Order "%s" is now "%s" and can no longer be amended. '
            'Reject this request instead.' % (po.po_number, po.status))

    proposed = req.proposed_lines()
    errors = validate_amendment(po, proposed, 'po_item_id')
    if errors:
        raise AmendmentRequestError(errors[0])

    header = dict(header_of(po))
    header.update(req.proposed_header())
    try:
        _apply_po_amendment(po, header_values(header), proposed)
    except ValueError as e:
        raise AmendmentRequestError(str(e)) from e

    rev = write_revision(po, approver.id, reason=req.request_reason)

    req.status = PurchaseOrderAmendmentRequest.STATUS_APPROVED
    req.reviewed_by_id = approver.id
    req.reviewed_at = ph_now()
    req.applied_revision_number = rev.revision_number
    return rev


def reject_request(req, approver, notes=None):
    """Reject: the order is left completely untouched."""
    if not req.is_pending:
        raise AmendmentRequestError('This request has already been %s.' % req.status)
    req.status = PurchaseOrderAmendmentRequest.STATUS_REJECTED
    req.reviewed_by_id = approver.id
    req.reviewed_at = ph_now()
    req.review_notes = (notes or '').strip() or None
    return req
