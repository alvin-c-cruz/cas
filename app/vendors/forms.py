"""
Forms for Vendor management
"""
from flask_wtf import FlaskForm
from wtforms import StringField, TextAreaField, BooleanField, SelectField
from wtforms.validators import DataRequired, Length, Email, Optional
from app.utils.payment_terms import PAYMENT_TERMS_CHOICES   # "30 DAYS" labels (TERMS-1)


class VendorForm(FlaskForm):
    """Form for creating and editing vendors."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The active slip forms, plus this vendor's own if it was retired (SLIP-NEW, section 5).
        from app.common.deposit_slip import picker_forms
        current = getattr(kwargs.get('obj'), 'deposit_slip_form', None)
        self.deposit_slip_form.choices = [('', '— follow bank name')] + picker_forms(current)
        if self.deposit_slip_form.data is None:      # a NULL vendor, or a post without the field
            self.deposit_slip_form.data = ''

    code = StringField('Vendor Code', validators=[
        DataRequired(message='Vendor code is required.'),
        Length(max=20, message='Vendor code must be 20 characters or less.')
    ])

    name = StringField('Registered Name', validators=[
        DataRequired(message='Vendor name is required.'),
        Length(max=200, message='Vendor name must be 200 characters or less.')
    ])

    contact_person = StringField('Contact Person', validators=[
        Optional(),
        Length(max=200, message='Contact person must be 200 characters or less.')
    ])

    phone = StringField('Phone', validators=[
        Optional(),
        Length(max=50, message='Phone must be 50 characters or less.')
    ])

    email = StringField('Email', validators=[
        Optional(),
        Email(message='Invalid email address.'),
        Length(max=120, message='Email must be 120 characters or less.')
    ])

    tin = StringField('TIN', validators=[
        Optional(),
        Length(max=50, message='TIN must be 50 characters or less.')
    ])

    payment_terms = SelectField('Payment Terms', choices=PAYMENT_TERMS_CHOICES)

    is_active = SelectField('Status', choices=[
        ('1', 'Active'),
        ('0', 'Inactive')
    ])

    address = TextAreaField('Address', validators=[Optional()])

    check_payee_name = StringField('Check Payee Name', validators=[
        Optional(),
        Length(max=200, message='Check payee name must be 200 characters or less.')
    ])

    # The one account a deposit-paid vendor is paid into (2026-09-23).
    bank_name = StringField('Bank', validators=[
        Optional(),
        Length(max=100, message='Bank must be 100 characters or less.')
    ])
    bank_account_name = StringField('Account Name', validators=[
        Optional(),
        Length(max=200, message='Account name must be 200 characters or less.')
    ])
    bank_account_number = StringField('Account Number', validators=[
        Optional(),
        Length(max=50, message='Account number must be 50 characters or less.')
    ])
    # The bank form this vendor's deposit slip opens on; blank follows the bank name
    # (owner, 10 Nov 2026: "VS-1 A"). Choices are filled from the slip forms in __init__.
    deposit_slip_form = SelectField('Deposit Slip Form', choices=[], default='')

    postal_code = StringField('Postal Code', validators=[
        Optional(),
        Length(max=20, message='Postal code must be 20 characters or less.')
    ])

    default_vat_category = SelectField('Registration Type', choices=[], validators=[
        DataRequired(message='Default VAT category is required.')
    ])
