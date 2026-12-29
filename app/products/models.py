"""Product / Item master — base (pre-inventory) keystone of R-01/R-02/R-03.

Per-company optional module. `standard_cost` was added by R-03a slice 2 (Income
Statement by Product Line) as an always-visible planning-cost figure. R-03 Slice 1
adds track_inventory/costing_method/reorder_level -- additive, nullable-except-
track_inventory columns gated by the `inventory` module, and reuses R-03a's
`standard_cost` (narrowed to Numeric(15,2)) as the value required alongside
costing_method when track_inventory is checked. See
docs/superpowers/specs/2026-07-19-inventory-item-fields-design.md and
docs/superpowers/plans/2026-07-19-product-standard-cost-collision-decision.md.
"""
from app import db
from app.utils import ph_now

COSTING_METHODS = ('moving_average', 'fifo', 'standard', 'lifo', 'specific_identification')

# Per-product allowed units for no-PO receiving lines (prodau_0001). Opt-in:
# an empty set means "any active unit". Surrogate id PK + a unique (product,
# unit) pair — a proper relationship, mirroring how user<->branches is modelled.
product_allowed_units = db.Table(
    'product_allowed_units',
    db.Column('id', db.Integer, primary_key=True),
    db.Column('product_id', db.Integer,
              db.ForeignKey('products.id'), nullable=False),
    db.Column('unit_of_measure_id', db.Integer,
              db.ForeignKey('units_of_measure.id'), nullable=False),
    db.UniqueConstraint('product_id', 'unit_of_measure_id',
                        name='uq_product_allowed_units_product_unit'),
)


class Product(db.Model):
    __tablename__ = 'products'

    id = db.Column(db.Integer, primary_key=True)
    # Optional since prodcode_0001 (owner, 2026-09-08): the code is retired from
    # every screen, but the column and its recorded values stay so the decision is
    # reversible. unique=True is KEPT -- SQLite allows multiple NULLs under a
    # unique index, so new products collide with nothing while the 555 existing
    # codes stay unique.
    code = db.Column(db.String(50), unique=True, nullable=True, index=True)
    # The CUSTOMER's own code for this product (e.g. their SKU/article number) --
    # distinct from `code` above (this product's own internal CAS code). Optional,
    # not unique: legacy data shows it's usually only set for customer-dedicated
    # SKUs, and different customers may coincidentally reuse a short numeric code.
    customer_code = db.Column(db.String(50), nullable=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    job_order_name = db.Column(db.String(200), nullable=True)
    default_unit_of_measure_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    default_unit_price = db.Column(db.Numeric(15, 2), nullable=True)   # VAT-inclusive
    # The unit the company keeps this product's stock in, and how many of it make ONE selling
    # unit (0.1 KG for a 100 g pack; 24 CANS for a box of 24). The SO and the Job Order Slip show
    # each line in it under COMPANY INVENTORY (owner, 4-5 Nov 2026; kgunit_0001 added it as
    # "KG per unit", invunit_0001 made the unit any unit). Both blank = no second unit.
    inventory_unit_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    inventory_qty_per_unit = db.Column(db.Numeric(15, 6), nullable=True)
    # Packing (PK-1, owner 20 Dec 2026): what one case holds, for the packing line printed under
    # the item on the SO, Job Order Slip, DR and SI -- e.g. CASE of 50 PACKS 'X 100 G'. All blank =
    # no packing line. Worked out by app.products.packing and saved on the document line (PK-2 A).
    case_unit_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    case_content_qty = db.Column(db.Numeric(15, 6), nullable=True)
    case_content_unit_id = db.Column(db.Integer, db.ForeignKey('units_of_measure.id'), nullable=True)
    pack_text = db.Column(db.String(60), nullable=True)
    default_account_id = db.Column(db.Integer, db.ForeignKey('accounts.id'), nullable=True)
    category_id = db.Column(db.Integer, db.ForeignKey('product_categories.id'), nullable=True)
    standard_cost = db.Column(db.Numeric(15, 2), nullable=True)
    track_inventory = db.Column(db.Boolean, default=False, nullable=False)
    costing_method = db.Column(db.String(30), nullable=True)
    reorder_level = db.Column(db.Numeric(15, 2), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=ph_now)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))

    default_unit_of_measure = db.relationship('UnitOfMeasure', foreign_keys=[default_unit_of_measure_id])
    inventory_unit = db.relationship('UnitOfMeasure', foreign_keys=[inventory_unit_id])
    case_unit = db.relationship('UnitOfMeasure', foreign_keys=[case_unit_id])
    case_content_unit = db.relationship('UnitOfMeasure', foreign_keys=[case_content_unit_id])
    default_account = db.relationship('Account', foreign_keys=[default_account_id])
    category = db.relationship('ProductCategory', foreign_keys=[category_id])
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    allowed_units = db.relationship('UnitOfMeasure', secondary=product_allowed_units)

    def __repr__(self):
        return f'<Product {self.code} - {self.name}>'

    def allowed_unit_ids(self):
        """The set of unit ids curated for no-PO receiving. Empty = unconstrained."""
        return {u.id for u in self.allowed_units}

    def unit_allowed(self, uom_id):
        """Whether uom_id may be used on a no-PO receiving line for this product.

        A blank unit (falls back to the product default) always passes. An empty
        curated set is unconstrained (opt-in). Otherwise the unit must be in the
        set, or be the product's default (always implicitly allowed).
        """
        if not uom_id:
            return True
        ids = self.allowed_unit_ids()
        if not ids:
            return True
        return uom_id in ids or uom_id == self.default_unit_of_measure_id

    def to_dict(self):
        return {
            'id': self.id, 'code': self.code, 'customer_code': self.customer_code,
            'name': self.name,
            'description': self.description,
            'job_order_name': self.job_order_name,
            'default_uom_id': self.default_unit_of_measure_id,
            'default_uom_code': self.default_unit_of_measure.code if self.default_unit_of_measure else None,
            'allowed_unit_ids': sorted(self.allowed_unit_ids()),
            'default_unit_price': float(self.default_unit_price) if self.default_unit_price is not None else None,
            'inventory_unit_id': self.inventory_unit_id,
            'inventory_unit_code': self.inventory_unit.code if self.inventory_unit else None,
            'inventory_qty_per_unit': (float(self.inventory_qty_per_unit)
                                       if self.inventory_qty_per_unit is not None else None),
            'case_unit_id': self.case_unit_id,
            'case_unit_code': self.case_unit.code if self.case_unit else None,
            'case_content_qty': (float(self.case_content_qty)
                                 if self.case_content_qty is not None else None),
            'case_content_unit_id': self.case_content_unit_id,
            'case_content_unit_code': self.case_content_unit.code if self.case_content_unit else None,
            'pack_text': self.pack_text,
            'default_account_id': self.default_account_id,
            'category_id': self.category_id,
            'standard_cost': float(self.standard_cost) if self.standard_cost is not None else None,
            'track_inventory': self.track_inventory,
            'costing_method': self.costing_method,
            'reorder_level': float(self.reorder_level) if self.reorder_level is not None else None,
            'is_active': self.is_active,
        }
