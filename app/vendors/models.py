"""
Vendor model for supplier/vendor management
"""
from app import db
from app.utils import ph_now


# Association table for many-to-many relationship between vendors and withholding taxes
vendor_withholding_taxes = db.Table('vendor_withholding_taxes',
    db.Column('vendor_id', db.Integer, db.ForeignKey('vendors.id'), primary_key=True),
    db.Column('withholding_tax_id', db.Integer, db.ForeignKey('withholding_tax.id'), primary_key=True)
)


class Vendor(db.Model):
    """
    Vendor/Supplier model for managing business partners.

    Fields based on Philippine business requirements:
    - TIN: Tax Identification Number (BIR requirement)
    - Terms: Payment terms (Net 15, Net 30, Net 45, etc.)
    - Default VAT: VATOG (VAT on Goods) 12%, VATSV (VAT on Services) 12%
    - Default WT: Withholding Tax (WC158, WC160, WC100, etc.)
    """
    __tablename__ = 'vendors'

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    contact_person = db.Column(db.String(200))
    phone = db.Column(db.String(50))
    tin = db.Column(db.String(50))  # Tax Identification Number

    # Payment terms (Net 15, Net 30, Net 45, etc.)
    payment_terms = db.Column(db.String(50), default='Net 30')

    # Address and other details
    address = db.Column(db.Text)
    email = db.Column(db.String(120))

    # Check payee name (for printing on checks)
    check_payee_name = db.Column(db.String(200))

    # The one account a deposit-paid vendor is paid into (owner, 2026-09-23). Shown on a
    # Bank Transfer / Online CDV, read live. The number is text: leading zeros matter.
    bank_name = db.Column(db.String(100))
    bank_account_name = db.Column(db.String(200))
    bank_account_number = db.Column(db.String(50))
    # The bank form this vendor's CDV deposit slip opens on, a key of
    # a deposit_slip_forms key (SLIP-NEW); NULL follows bank_name (owner, 10 Nov 2026: "VS-1 A").
    deposit_slip_form = db.Column(db.String(30))

    # Postal code
    postal_code = db.Column(db.String(20))

    # Default VAT Category
    default_vat_category = db.Column(db.String(100))

    # Dynamic withholding tax relationship (many-to-many)
    withholding_taxes = db.relationship('WithholdingTax',
                                       secondary=vendor_withholding_taxes,
                                       backref=db.backref('vendors', lazy='dynamic'))

    # Status
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    @property
    def status(self):
        """'active' | 'inactive' -- read-only, derived from `is_active`.

        A vendor is MASTER DATA and has no lifecycle, so it has no status column
        and needs none. This exists because the attachments module keys its
        upload/delete gate on `doc.status` against a target's `open_statuses`
        (app/attachments/registry.py::can_upload), a shape built for approvable
        documents. Rather than make that gate status-agnostic for one caller --
        which would loosen it for the four documents where the status check is
        the whole point -- the vendor target declares BOTH values open, and this
        property gives the gate something real to read.

        Deliberately not stored and not settable: `is_active` stays the single
        source of truth, so the two can never drift.
        """
        return 'active' if self.is_active else 'inactive'

    @property
    def bank_details_line(self):
        """The deposit account on one line -- 'BDO · JUAN DELA CRUZ · 001234567890' --
        or '' when none of the three is filled. The pre-printed voucher prints this;
        the screens lay the three parts out separately."""
        parts = (self.bank_name, self.bank_account_name, self.bank_account_number)
        return ' · '.join(p.strip() for p in parts if p and p.strip())

    @property
    def deposit_slip_label(self):
        """The name of the slip form set on this vendor, or '' when it follows the bank name."""
        from app.common.deposit_slip import get_form
        form = get_form(self.deposit_slip_form)
        return form.label if form is not None else ''

    # Timestamps
    created_at = db.Column(db.DateTime, default=ph_now)
    updated_at = db.Column(db.DateTime, default=ph_now, onupdate=ph_now)

    def __repr__(self):
        return f'<Vendor {self.code} - {self.name}>'

    def to_dict(self):
        """Convert vendor to dictionary for JSON serialization."""
        return {
            'id': self.id,
            'code': self.code,
            'name': self.name,
            'contact_person': self.contact_person,
            'phone': self.phone,
            'tin': self.tin,
            'email': self.email,
            'payment_terms': self.payment_terms,
            'address': self.address,
            'check_payee_name': self.check_payee_name,
            'bank_name': self.bank_name,
            'bank_account_name': self.bank_account_name,
            'bank_account_number': self.bank_account_number,
            'deposit_slip_form': self.deposit_slip_form,
            'postal_code': self.postal_code,
            'default_vat_category': self.default_vat_category,
            'withholding_taxes': [{'id': wt.id, 'code': wt.code, 'name': wt.name, 'rate': wt.rate} for wt in self.withholding_taxes],
            'is_active': self.is_active,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }
