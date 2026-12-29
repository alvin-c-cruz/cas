"""Sales Order — a customer's committed order. Operational, NOT accounting:
posts no journal entry, has no GL account/WHT/payment. Mirrors SalesInvoice minus accounting."""
from decimal import Decimal, ROUND_HALF_UP
from app import db
from app.utils import ph_now
from app.utils.concurrency import RowVersioned


# ── COMPANY INVENTORY: the one rule for every SO line ────────────────────────────────────
# Owner, 4-5 Nov 2026: each line is shown again in the unit the company keeps its stock in.
# Owner, 3 Dec 2026 (SO-INV-SAME, Philgen SO 0007): "all line items should have inventory unit,
# regardless if the are the same with customer PO"; then "SO-INV-1 A" (no SO line is saved
# for a product without an inventory unit and qty per unit) and "SO-INV-2 A" (no SO line is
# saved in a unit that is neither the product's selling unit nor its inventory unit).
# SalesOrderItem's figures, the saves (sales_orders.views, quotations accept) and the form's
# inventoryRule() in sales_orders/form.html all follow this one function.

#: inventory_rule() problems: what refuses the line on save.
NO_INVENTORY_UNIT = 'no_inventory_unit'
THIRD_UNIT = 'third_unit'


def unit_code(uom, uom_text):
    """A line's unit as an upper-case code: the UOM master's code, else the typed text; None when
    the line names no unit."""
    code = uom.code if uom is not None else uom_text
    code = (code or '').strip().upper()
    return code or None


def inventory_rule(product, line_unit):
    """(factor, problem) for a line of *product* in *line_unit* (an upper-case code or None).

    - no product -> (None, None): nothing to show, and "select a product" is its own check;
    - the product has no inventory unit or no qty per unit -> (None, NO_INVENTORY_UNIT);
    - the line is in the inventory unit -> (1, None): the same figures again (SO 0007 line 3,
      250 CAN -> 250 CAN). The product's factor counts per SELLING unit, not per this one;
    - the line is in a unit other than the selling unit, when the product's selling unit is not its
      inventory unit -> (None, THIRD_UNIT): the factor counts per the selling unit, so it would be
      multiplied by the wrong number (24 CANS per BOX, but the line is in CASE). CAS has no unit
      conversions. A product whose selling unit IS its inventory unit (Philgen 616: KG in the
      master, ordered in PACKS) has no such guard: KG is not what its factor counts per;
    - otherwise (the selling unit, no unit, or a product with no selling unit) -> (factor, None).
    """
    if product is None:
        return None, None
    if product.inventory_unit is None or product.inventory_qty_per_unit is None:
        return None, NO_INVENTORY_UNIT
    inv_unit = (product.inventory_unit.code or '').strip().upper()
    if line_unit is not None and line_unit == inv_unit:
        return Decimal('1'), None
    selling = product.default_unit_of_measure
    selling_unit = (selling.code or '').strip().upper() if selling is not None else ''
    if (line_unit is not None and selling_unit and selling_unit != inv_unit
            and line_unit != selling_unit):
        return None, THIRD_UNIT
    return Decimal(str(product.inventory_qty_per_unit)), None


def inventory_rule_message(product, line_unit):
    """Why a line of *product* in *line_unit* cannot be saved on a Sales Order, or None. The SO form
    shows the same two sentences (inventoryRule() in sales_orders/form.html)."""
    _factor, problem = inventory_rule(product, line_unit)
    if problem == NO_INVENTORY_UNIT:
        return (f'{product.name} has no Inventory Unit and Inventory Qty per Unit. Set both on the '
                f'product before using it on a Sales Order.')
    if problem == THIRD_UNIT:
        selling = product.default_unit_of_measure.code.strip().upper()
        inv = product.inventory_unit.code.strip().upper()
        return (f'{product.name} is sold in {selling} and kept in {inv}; a line in {line_unit} '
                f'cannot be shown in the inventory unit. Use {selling} or {inv}.')
    return None


class SalesOrder(RowVersioned, db.Model):
    __tablename__ = 'sales_orders'

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id'), nullable=True, index=True)
    branch = db.relationship('Branch', foreign_keys=[branch_id])

    so_number = db.Column(db.String(50), unique=True, nullable=False, index=True)
    order_date = db.Column(db.Date, nullable=False, index=True)
    expected_delivery_date = db.Column(db.Date, nullable=True)

    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=False, index=True)
    customer = db.relationship('Customer')
    customer_name = db.Column(db.String(200), nullable=False)
    customer_tin = db.Column(db.String(20))
    customer_address = db.Column(db.Text)
    customer_po_number = db.Column(db.String(100))
    customer_po_date = db.Column(db.Date)

    payment_terms = db.Column(db.String(50), default='Net 30')
    reference = db.Column(db.String(100))
    notes = db.Column(db.Text, nullable=False, default='')

    subtotal = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)
    vat_amount = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)
    vat_override = db.Column(db.Boolean, default=False, nullable=False)
    total_amount = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)

    status = db.Column(db.String(20), default='draft', nullable=False, index=True)

    # Forward-compat hook for P-60 (billing); null until billed.
    sales_invoice_id = db.Column(db.Integer, db.ForeignKey('sales_invoices.id'), nullable=True)

    # Chain link: the Quotation this SO was created from on accept (null for directly-entered SOs).
    # Plain Integer (no ORM FK) on purpose: the reverse edge Quotation.sales_order_id -> sales_orders
    # already forms the pair, and declaring an FK here too creates a metadata cycle SQLAlchemy can't
    # sort for create_all/drop_all (SAWarning). The DB column is likewise a plain integer (batch mode
    # can't name the FK; SQLite FK enforcement is off app-wide). No relationship uses this column.
    quotation_id = db.Column(db.Integer, nullable=True, index=True)

    salesperson_id = db.Column(db.Integer, db.ForeignKey('employees.id'), nullable=True, index=True)
    salesperson = db.relationship('Employee', foreign_keys=[salesperson_id])
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=ph_now, nullable=False)
    updated_at = db.Column(db.DateTime, default=ph_now, onupdate=ph_now, nullable=False)
    confirmed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    confirmed_at = db.Column(db.DateTime)
    # JSON list of required attachment slots still empty when the order was
    # CONFIRMED (the SO's approval step), or NULL when complete. Written in the
    # confirm transaction; drives the "confirmed with N required files missing"
    # badge. Same marker PR/PO/RR/AP/CDV carry (migration soatt_0001).
    approved_incomplete_slots = db.Column(db.Text, nullable=True)
    cancelled_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    cancelled_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.String(500), nullable=True)

    # Per-ORDER printed signatories -- typed on the form, printed on the document.
    # Owner directive 2026-08-21: the SO uses the PurchaseOrder shape (carried
    # forward from this user's own last order, see next_so_signatories_for), NOT
    # the company-wide setting PR and RR read. Blank is meaningful: it prints an
    # empty ruled line to sign by hand, and is never back-filled.
    prepared_by = db.Column(db.String(100))
    checked_by = db.Column(db.String(100))
    noted_by = db.Column(db.String(100))
    approved_by = db.Column(db.String(100))

    line_items = db.relationship('SalesOrderItem', backref='order', lazy='select',
                                 cascade='all, delete-orphan', order_by='SalesOrderItem.line_number')

    def has_usable_line(self):
        """True when at least one line carries BOTH a product and an amount > 0.

        This is the rule the Sales Order form already states -- `validateForm()`
        in sales_orders/form.html blocks submission on "Add at least one line
        item.", then per line on "select a product" and "enter an amount greater
        than zero". Until now it lived ONLY there, so it bound a user driving the
        form with JS enabled and nobody else: a crafted POST, or the amend form
        with every row deleted, posts an explicit `[]` that validate_amendment
        allows (removing an undelivered line is legal) and left a CONFIRMED order
        with no lines and a 0.00 total, reported as a success.

        Deliberately mirrors SO's OWN rule rather than the Purchase Order's
        `has_approvable_line()` (which requires a unit PRICE, borrowed from
        approve()'s precondition). SO's confirm() has no server-side line
        precondition at all, so importing PO's stricter rule would be a new
        business rule rather than a closed guard. The shapes are parallel on
        purpose: one predicate, called from the route, judging the APPLIED
        RESULT -- re-deriving the rule from the payload is exactly how the PO
        hole survived its first fix.
        """
        for line in self.line_items:
            if line.product_id is None:
                continue
            amount = line.amount
            if amount is not None and Decimal(str(amount)) > 0:
                return True
        return False

    def calculate_totals(self):
        self.subtotal = sum((Decimal(str(li.amount or 0)) for li in self.line_items), Decimal('0.00'))
        self.vat_amount = sum((Decimal(str(li.vat_amount or 0)) for li in self.line_items), Decimal('0.00'))
        self.total_amount = self.subtotal   # no WHT on an SO

    @property
    def inventory_total(self):
        """The order in its COMPANY INVENTORY unit: the sum of the lines' inventory quantities,
        printed in the SO's total row (owner, 4-5 Nov 2026). None when the order has no lines,
        when ANY line has no inventory figure (a sum over only some lines would read as the
        order's total and be wrong), or when the lines are in different units (KG and CANS do
        not add up to anything)."""
        if self.inventory_total_unit is None:
            return None
        return sum((li.inventory_quantity for li in self.line_items), Decimal('0'))

    @property
    def inventory_total_unit(self):
        """The one inventory unit every line is in, or None (see inventory_total)."""
        lines = list(self.line_items)
        if not lines or any(li.inventory_quantity is None for li in lines):
            return None
        units = {li.inventory_unit_code for li in lines}
        return units.pop() if len(units) == 1 else None

    def to_dict(self):
        return {'id': self.id, 'so_number': self.so_number,
                'order_date': self.order_date.isoformat() if self.order_date else None,
                'customer_name': self.customer_name, 'status': self.status,
                'salesperson_id': self.salesperson_id,
                'salesperson_name': self.salesperson.full_name if self.salesperson else None,
                'total_amount': float(self.total_amount) if self.total_amount is not None else 0.0}


class SalesOrderItem(db.Model):
    __tablename__ = 'sales_order_items'

    id = db.Column(db.Integer, primary_key=True)
    sales_order_id = db.Column(db.Integer, db.ForeignKey('sales_orders.id'), nullable=False, index=True)
    line_number = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)
    quantity = db.Column(db.Numeric(15, 4), nullable=True)
    unit_price = db.Column(db.Numeric(15, 2), nullable=True)
    uom_text = db.Column(db.String(20), nullable=True)
    unit_of_measure_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    unit_of_measure = db.relationship('UnitOfMeasure')
    product = db.relationship('Product')
    vat_category = db.Column(db.String(100))
    vat_rate = db.Column(db.Numeric(5, 2), default=0.00, nullable=False)

    # Informational only -- SalesOrder posts no WHT (see module docstring). This is a
    # per-line hint that cascades as a DEFAULT into the Sales Invoice line created via
    # Pull-DR (Task 6); it never affects this SO's own totals/status.
    wt_id = db.Column(db.Integer, db.ForeignKey('withholding_tax.id'), nullable=True)
    withholding_tax = db.relationship('WithholdingTax', foreign_keys=[wt_id])

    # Per-line close (independent of the header-level cancel): marks this line's
    # remaining quantity as no longer expected to deliver, without rewriting the
    # original quantity or any delivery history. See close_line() in views.py.
    line_status = db.Column(db.String(20), nullable=False, default='open', server_default='open')
    closed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    closed_at = db.Column(db.DateTime, nullable=True)
    closed_reason = db.Column(db.String(500), nullable=True)
    # PK-1/PK-2 A: the packing line, worked out from the product's packing when the line is
    # SAVED (app.products.packing.line_packing) and kept, so a reprint matches the issued paper.
    packing_line = db.Column(db.String(200), nullable=True)

    line_total = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)
    vat_amount = db.Column(db.Numeric(15, 2), default=0.00, nullable=False)

    # Per-line delivery commitment: when + which of the header customer's delivery sites.
    delivery_date = db.Column(db.Date, nullable=True)
    delivery_site_id = db.Column(db.Integer, db.ForeignKey('customer_delivery_sites.id'), nullable=True, index=True)
    delivery_site = db.relationship('CustomerDeliverySite', foreign_keys=[delivery_site_id])

    def calculate_amounts(self):
        """Extract VAT from VAT-inclusive amount. Mirrors SalesInvoiceItem minus account/WHT."""
        # Derived amount when itemized (VAT-inclusive): amount = qty × unit_price.
        if self.quantity is not None and self.unit_price is not None:
            q = Decimal(str(self.quantity)); up = Decimal(str(self.unit_price))
            if q > 0 and up > 0:
                self.amount = (q * up).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        amt = Decimal(str(self.amount or 0))
        rate = Decimal(str(self.vat_rate or 0))
        if rate > 0:
            net = (amt / (1 + rate / 100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            self.vat_amount = amt - net
        else:
            self.vat_amount = Decimal('0.00')
        self.line_total = amt

    # ── COMPANY INVENTORY: the line in the unit the company keeps its stock in ──────────
    # Owner, 4 Nov 2026 (SO 0004: PACKS on the customer's PO, KG in the company's books) and
    # 5 Nov 2026 ("items that uses different UOM, ei. Cans"): quantity x the product's
    # inventory qty per unit, in the product's inventory unit, at amount / that quantity.
    # Since 3 Dec 2026 (SO-INV-SAME) a line already in the inventory unit shows the same figures.
    # Computed, never stored; the amount is not recomputed from it. The rule is inventory_rule()
    # above. A line still shows blank only on an order saved before it: a product with no
    # inventory unit (it fills in once the product master has one) or a line in a third unit.

    def _line_unit_code(self):
        """The unit this line is sold in, as an upper-case code: the UOM master's code, or the
        typed text when the master is off. None when the line names no unit."""
        return unit_code(self.unit_of_measure, self.uom_text)

    def _inventory_factor(self):
        """The factor for THIS line under inventory_rule(), else None."""
        factor, _problem = inventory_rule(self.product, self._line_unit_code())
        return factor

    @property
    def inventory_quantity(self):
        """Quantity x the product's inventory qty per unit, to 4 places. None when there is no
        quantity or the factor does not apply (see _inventory_factor)."""
        factor = self._inventory_factor()
        if factor is None or self.quantity is None:
            return None
        return (Decimal(str(self.quantity)) * factor).quantize(Decimal('0.0001'))

    @property
    def inventory_unit_code(self):
        """The product's inventory unit code, when the line has an inventory quantity."""
        if self.inventory_quantity is None:
            return None
        return self.product.inventory_unit.code

    @property
    def inventory_unit_price(self):
        """The line amount over its inventory quantity, to the centavo, half up."""
        qty = self.inventory_quantity
        if not qty or self.amount is None:
            return None
        return (Decimal(str(self.amount)) / qty).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    def to_dict(self):
        return {
            'id': self.id, 'line_number': self.line_number,
            'amount': float(self.amount) if self.amount is not None else 0.0,
            'quantity': float(self.quantity) if self.quantity is not None else None,
            'unit_price': float(self.unit_price) if self.unit_price is not None else None,
            'uom_text': self.uom_text, 'unit_of_measure_id': self.unit_of_measure_id,
            'uom_code': self.unit_of_measure.code if self.unit_of_measure else None,
            'uom_name': self.unit_of_measure.name if self.unit_of_measure else None,
            'uom_display': (self.unit_of_measure.code if self.unit_of_measure else self.uom_text),
            'product_id': self.product_id,
            'product_code': self.product.code if self.product else None,
            'product_name': self.product.name if self.product else None,
            'vat_category': self.vat_category,
            'vat_rate': float(self.vat_rate) if self.vat_rate is not None else 0.0,
            'wt_id': self.wt_id,
            'wt_code': self.withholding_tax.code if self.withholding_tax else None,
            'line_status': self.line_status,
            'closed_reason': self.closed_reason,
            'delivery_date': self.delivery_date.isoformat() if self.delivery_date else None,
            'delivery_site_id': self.delivery_site_id,
            'delivery_site_name': self.delivery_site.name if self.delivery_site else None,
        }


#: The SO's printed signatory slots, in SIGNING order -- which is also PRINT
#: order, so this tuple is the single source for both.
#:
#: FOUR since 2026-08-28 (owner request): PhilGen's Sales Order pad carries
#: Prepared / Checked / Noted / Approved, and `checked_by` was the one missing.
#: Applied app-wide by owner decision, CAS being one codebase across every
#: instance -- an instance that does not use the slot leaves it blank, and a
#: blank prints the same ruled line the other three already print.
#:
#: This started as the Purchase Requisition's trio (owner directive
#: 2026-08-21) and is now a superset of both it and the PO's.
SIGNATORY_FIELDS = ('prepared_by', 'checked_by', 'noted_by', 'approved_by')
SIGNATORY_ROLES = ('Prepared by', 'Checked by', 'Noted by', 'Approved by')


def next_so_signatories_for(user_id):
    """Every SIGNATORY_FIELDS slot, carried forward
    from THIS user's own last sales order.

    Scoped by user, mirroring next_po_signatories_for: the owner chose the
    PurchaseOrder shape over the company-wide setting PR and RR read, so one
    salesperson's routing never overwrites another's.

    'Last' is by id, not by order_date -- a backdated order is still the most
    recently ENTERED one, and the last thing this user typed is what they expect
    to see repeated.

    Returns blanks (never None, never a placeholder) when this user has no prior
    order: their first SO is typed from scratch, and a blank prints an empty
    ruled line to sign by hand. NEVER derive these from created_by/confirmed_by
    -- those are CAS users, while the designated signatories frequently are not.
    """
    blank = {f: '' for f in SIGNATORY_FIELDS}
    if not user_id:
        return blank
    last = (SalesOrder.query
            .filter(SalesOrder.created_by_id == user_id)
            .order_by(SalesOrder.id.desc())
            .first())
    if last is None:
        return blank
    return {f: (getattr(last, f) or '') for f in SIGNATORY_FIELDS}


def copy_salesperson(src, dst):
    """Carry the salesperson down the SO->DR->SI chain (future cascade hook)."""
    dst.salesperson_id = src.salesperson_id


# Revisions live in their own module but must be imported here so create_all()
# and Alembic autogenerate both see the mapper.
from app.sales_orders.revision_models import SalesOrderRevision  # noqa: E402,F401
