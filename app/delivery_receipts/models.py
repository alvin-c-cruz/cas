"""Delivery Receipt -- records deliveries against a confirmed Sales Order.
Operational, NOT accounting: posts no journal entry. Middle link of SO -> DR -> SI.
"""
from decimal import Decimal
from app import db
from app.utils import ph_now
from app.utils.concurrency import RowVersioned

# DR statuses that CONSUME the SO's open quantity (draft & cancelled do not).
COMMITTED_STATUSES = ('approved', 'delivered', 'billed')


class DeliveryReceipt(RowVersioned, db.Model):
    __tablename__ = 'delivery_receipts'

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id'), nullable=True, index=True)
    branch = db.relationship('Branch', foreign_keys=[branch_id])

    dr_number = db.Column(db.String(50), unique=True, nullable=False, index=True)
    delivery_date = db.Column(db.Date, nullable=False, index=True)

    # Optional since DR-NOSO (owner, 17 Nov 2026: "some DR need no SO"; migration drnoso_0001): a DR
    # made with "No sales order" names its customer and products directly.
    sales_order_id = db.Column(db.Integer, db.ForeignKey('sales_orders.id'), nullable=True, index=True)
    sales_order = db.relationship('SalesOrder', foreign_keys=[sales_order_id])

    # Customer snapshot (from the SO at create; no picker).
    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=False, index=True)
    customer_name = db.Column(db.String(200), nullable=False)

    # The customer's PO this delivery is for (B2 A, owner 23 Nov 2026; migration drpo_0001). Against an order it starts
    # as the order's PO and can be changed; without one it is typed. The DR page, both DR prints and the invoice's DR
    # billing read this, not the order's.
    customer_po_number = db.Column(db.String(100), nullable=True)

    status = db.Column(db.String(20), default='draft', nullable=False, index=True)
    remarks = db.Column(db.Text)
    # Legacy-mirroring free-text blocks (RIC's "Stacking" / "Production Date" textareas):
    # feed the two multiline fields in the DR pre-printed layout designer. Blank for most
    # orders; populated per-order by staff when the physical stock needs a packing/lot
    # breakdown or a BO/CO delivery-window note printed alongside the fixed fields.
    packing_notes = db.Column(db.Text, nullable=True)
    schedule_notes = db.Column(db.Text, nullable=True)
    # Legacy-mirroring per-DR data: the trucking/delivery company, and the names of
    # who checked/approved this specific delivery -- all printed as plain text on
    # the pre-printed slip (not signature lines; legacy has no blank-signature
    # concept here, it prints the actual names/carrier that were on file).
    carrier = db.Column(db.String(200), nullable=True)
    checked_by = db.Column(db.String(200), nullable=True)
    approved_by = db.Column(db.String(200), nullable=True)

    salesperson_id = db.Column(db.Integer, db.ForeignKey('employees.id'), nullable=True, index=True)
    salesperson = db.relationship('Employee', foreign_keys=[salesperson_id])

    # Billing seam (sub-project #2 fills this); null until billed.
    sales_invoice_id = db.Column(db.Integer, db.ForeignKey('sales_invoices.id'), nullable=True, index=True)

    # R-03 slice 2a-iii: the COGS-relief JE posted by mark_delivered() for tracked
    # lines. NULL for an all-untracked DR, or one cancelled before ever being
    # delivered.
    journal_entry_id = db.Column(db.Integer, db.ForeignKey('journal_entries.id'), nullable=True)
    journal_entry = db.relationship('JournalEntry', foreign_keys=[journal_entry_id])

    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=ph_now, nullable=False)
    updated_at = db.Column(db.DateTime, default=ph_now, onupdate=ph_now, nullable=False)
    approved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    approved_at = db.Column(db.DateTime)
    delivered_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    delivered_at = db.Column(db.DateTime)
    cancelled_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    cancelled_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.String(500))

    line_items = db.relationship('DeliveryReceiptItem', backref='delivery_receipt',
                                 lazy='select', cascade='all, delete-orphan',
                                 order_by='DeliveryReceiptItem.line_number')

    def __repr__(self):
        return f'<DeliveryReceipt {self.dr_number} - {self.status}>'

    def to_dict(self):
        return {
            'id': self.id, 'dr_number': self.dr_number, 'status': self.status,
            'delivery_date': self.delivery_date.isoformat() if self.delivery_date else None,
            'sales_order_id': self.sales_order_id,
            'sales_order_number': self.sales_order.so_number if self.sales_order else None,
            'customer_name': self.customer_name,
            'salesperson_id': self.salesperson_id,
            'salesperson_name': self.salesperson.full_name if self.salesperson else None,
        }


class DeliveryReceiptItem(db.Model):
    __tablename__ = 'delivery_receipt_items'

    id = db.Column(db.Integer, primary_key=True)
    delivery_receipt_id = db.Column(db.Integer, db.ForeignKey('delivery_receipts.id'),
                                    nullable=False, index=True)
    line_number = db.Column(db.Integer, nullable=False)
    # NULL on a line of a DR made without a sales order (DR-NOSO); such a line keeps its
    # own unit in own_unit_of_measure_id, since there is no SO line to take it from.
    sales_order_item_id = db.Column(db.Integer, db.ForeignKey('sales_order_items.id'),
                                    nullable=True, index=True)
    own_unit_of_measure_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    own_unit_of_measure = db.relationship('UnitOfMeasure', foreign_keys=[own_unit_of_measure_id])
    sales_order_item = db.relationship('SalesOrderItem', foreign_keys=[sales_order_item_id])
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)  # snapshot for print
    product = db.relationship('Product', foreign_keys=[product_id])
    delivered_quantity = db.Column(db.Numeric(15, 4), nullable=False)
    # PK-1/PK-2 A: the packing line, worked out from the product's packing when the line is
    # SAVED (app.products.packing.line_packing) and kept, so a reprint matches the issued paper.
    packing_line = db.Column(db.String(200), nullable=True)

    # The `qty_fmt` filter (app.utils.format_line_qty) duck-types a line item on
    # `quantity` / `unit_of_measure` / `uom_text`. A DR line's quantity is the
    # DELIVERED quantity, and its UoM belongs to the SO line it delivers against.
    @property
    def quantity(self):
        return self.delivered_quantity

    @property
    def unit_of_measure(self):
        soi = self.sales_order_item
        if soi:
            return soi.unit_of_measure
        return self.own_unit_of_measure or (self.product.default_unit_of_measure if self.product else None)

    @property
    def uom_text(self):
        soi = self.sales_order_item
        return soi.uom_text if soi else None

    def to_dict(self):
        soi = self.sales_order_item
        return {
            'id': self.id, 'line_number': self.line_number,
            'sales_order_item_id': self.sales_order_item_id,
            'delivered_quantity': float(self.delivered_quantity) if self.delivered_quantity is not None else 0.0,
            'ordered_quantity': float(soi.quantity) if (soi and soi.quantity is not None) else None,
            'product_code': soi.product.code if (soi and soi.product) else (self.product.code if self.product else None),
            'product_name': soi.product.name if (soi and soi.product) else (self.product.name if self.product else None),
            # Without an order line (DR-NOSO) the unit is the line's own, else its product's: the unit it was
            # delivered in. It showed blank on the DR page and print (Philgen trial, D12a, 22 Nov 2026).
            'uom': ((soi.unit_of_measure.code if soi.unit_of_measure else soi.uom_text) if soi
                    else (self.unit_of_measure.code if self.unit_of_measure else None)),
            'unit_price': float(soi.unit_price) if (soi and soi.unit_price is not None) else None,
        }


def so_line_open_qty(so_item, exclude_dr_id=None):
    """Ordered qty of an SO line minus the qty already committed by non-cancelled,
    non-draft DR lines (statuses in COMMITTED_STATUSES). Pass exclude_dr_id to leave
    a specific DR out of the sum (used when re-checking the DR being approved).

    Returns 0 immediately, skipping the ordered-minus-delivered computation, when
    the line itself has been individually closed OR its parent SO has been
    cancelled/closed -- neither case should ever show as still-open in Order
    Monitoring or block a DR-quantity check, regardless of what was actually
    delivered before that status change.
    """
    if so_item.line_status == 'closed':
        return Decimal('0')
    if so_item.order is not None and so_item.order.status in ('cancelled', 'closed'):
        return Decimal('0')
    ordered = Decimal(str(so_item.quantity or 0))
    return ordered - so_line_committed_qty(so_item, exclude_dr_id=exclude_dr_id)


def so_line_committed_qty(so_item, exclude_dr_id=None):
    """Quantity of an SO line already committed by DR lines in COMMITTED_STATUSES -- the real
    figure, with none of so_line_open_qty's header/line-status short-circuits. The SO
    auto-close (app/sales_orders/closing.py) reads this, because it must judge a CLOSED order's
    lines too, where so_line_open_qty would answer 0 by its own rule."""
    q = (db.session.query(db.func.coalesce(db.func.sum(DeliveryReceiptItem.delivered_quantity), 0))
         .join(DeliveryReceipt, DeliveryReceiptItem.delivery_receipt_id == DeliveryReceipt.id)
         .filter(DeliveryReceiptItem.sales_order_item_id == so_item.id)
         .filter(DeliveryReceipt.status.in_(COMMITTED_STATUSES)))
    if exclude_dr_id is not None:
        q = q.filter(DeliveryReceipt.id != exclude_dr_id)
    return Decimal(str(q.scalar() or 0))


def so_is_billed(so):
    """True when ANY Delivery Receipt raised against this Sales Order is invoiced.

    Billed-ness is DERIVED, never stored -- the same choice so_line_open_qty makes
    just above for delivered quantity, and for the same reason: the fact lives on
    the child rows, not the header.

    `SalesOrder.sales_invoice_id` exists as a column and used to be what the guards
    read, but NOTHING in the app has ever written it -- invoicing sets the flag on
    the Delivery Receipt (`app/sales_invoices/views.py`, `dr.sales_invoice_id =
    invoice.id`). So every billed-check was permanently False; most seriously,
    cancel() would let an invoiced order be cancelled. It is not merely unwired
    either: one order is routinely billed by MANY invoices (RIC's real data has
    orders spanning 14 of them), so a single nullable FK on the header could not
    express the answer even if something did populate it. Hence a derivation.

    NO DR-status filter, deliberately. Voiding an invoice already clears
    `dr.sales_invoice_id` (same module, the void path), so that column is itself
    the authority on "currently invoiced". Adding `status.in_(COMMITTED_STATUSES)`
    could only ever un-bill an order that still points at a live invoice -- the
    fail-OPEN direction, which is the wrong way for a guard to be wrong.
    """
    q = (db.session.query(DeliveryReceipt.id)
         .filter(DeliveryReceipt.sales_order_id == so.id,
                 DeliveryReceipt.sales_invoice_id.isnot(None)))
    return bool(db.session.query(q.exists()).scalar())


def generate_dr_number(branch_id=None):
    """Plain continuous 5-digit sequence: 00001, 00002, ... No prefix, no reset.

    Mirrors generate_invoice_number's contract exactly. dr_number is a globally
    unique column (not per-branch); branch_id is accepted for call-site symmetry.
    Each DR gets the next number after the highest existing purely-numeric
    dr_number -- this deliberately includes legacy-migrated literal numbers (e.g.
    RIC's "25012"), not just CAS-generated ones. Legacy prefixed numbers (e.g. the
    old 'DR-2026-07-0030' format) are ignored, so a client transitioning off that
    format starts cleanly at 00001 and never collides with old rows.
    """
    from app.utils.doc_numbering import next_document_number
    return next_document_number(DeliveryReceipt, DeliveryReceipt.dr_number, branch_id)


def last_dr_number(branch_id=None):
    """The highest plain-digit DR number in the series a new DR on this branch continues, as written ('0275'), or
    None. The same numbers generate_dr_number counts: company-wide, or this branch's own when the series is per branch
    (app/utils/doc_numbering.py). The DR form hints when a lower number is typed (B5-W A, owner 23 Nov 2026)."""
    from app.utils.doc_numbering import BRANCH, _resolve_scope
    per_branch = _resolve_scope() == BRANCH and branch_id is not None
    best = None
    for value, row_branch_id in db.session.query(DeliveryReceipt.dr_number, DeliveryReceipt.branch_id).all():
        if not value or not value.isdigit() or (per_branch and row_branch_id != branch_id):
            continue
        if best is None or int(value) > int(best):
            best = value
    return best
