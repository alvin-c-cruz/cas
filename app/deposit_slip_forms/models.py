"""Deposit slip forms as records (SLIP-NEW).

Owner, 2 Dec 2026: "create a work order for dposit slip creating new layout"; design approved 8 Dec 2026
("SN-OK A"): app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md. A form is what a bank's
slip IS (its name, the bank names it defaults for, its paper size, the fields it carries, its account-number
boxes); where those fields print stays in app_settings (`deposit_slip_layout:<key>`), as before. The key is
made from the name when the form is created and never changes: vendors, employees and CDVs store it.

The two forms that lived in code until then are seeded under their keys, by migration dsform_0001 on a live
database and by the after_create hook below on a database built with create_all (tests, a fresh install).
"""
import re

from sqlalchemy import event

from app import db
from app.utils import ph_now

#: The fields a form may carry, in the order a new form lists them (HS-10 keys).
FIELD_KEYS = ['deposit_date', 'account_name', 'account_number', 'account_boxes', 'total_amount',
              'total_deposit', 'check_bank', 'check_number', 'check_amount']

#: The forms that lived in code before SLIP-NEW, with what they were (app/common/deposit_slip.py, 10 Nov 2026).
_OLD_FIELDS = 'deposit_date,account_name,account_number,total_amount,check_bank,check_number,check_amount'
#: The two were printed for weeks before SLIP-NEW, so they open without the HS-8 warning (the CAS tab's call).
SEED_TESTED_BY = 'in use before SLIP-NEW'

#: A form's paper and boxes (the forms screen and the HS-10 file both hold to these).
WIDTH_MIN, WIDTH_MAX = 50.0, 216.0
HEIGHT_MIN, HEIGHT_MAX = 30.0, 279.4
BOXES_MAX = 20
KEY_MAX = 30


def make_key(name, taken):
    """A key from the name: lower case letters, digits and '_', at most 30 characters (the payee and CDV
    columns are String(30)); a key already taken gets '_2', '_3' ... It never changes afterwards."""
    slug = re.sub(r'[^a-z0-9]+', '_', (name or '').lower()).strip('_') or 'form'
    key = slug[:KEY_MAX].rstrip('_')
    n = 2
    while key in taken:
        suffix = f'_{n}'
        key = slug[:KEY_MAX - len(suffix)].rstrip('_') + suffix
        n += 1
    return key


def clean_bank_names(text):
    """'Metrobank, mbtc , METROPOLITAN' -> 'METROBANK,MBTC,METROPOLITAN' (upper case, no blanks, no repeats)."""
    out = []
    for part in (text or '').split(','):
        name = re.sub(r'\s+', ' ', part).strip().upper()[:40]
        if name and name not in out:
            out.append(name)
    return ','.join(out)
SEED_FORMS = [
    {'key': 'chinabank_bnk108', 'name': 'Chinabank Check Deposit Slip (BNK-108)', 'bank_names': 'CBC,CHINABANK',
     'width_mm': 226.0, 'height_mm': 97.0, 'fields': _OLD_FIELDS, 'digit_boxes': 0},
    {'key': 'bdo_v062019', 'name': 'BDO Check Transaction Slip (V062019)', 'bank_names': 'BDO,BANCODEORO',
     'width_mm': 216.3, 'height_mm': 103.6, 'fields': _OLD_FIELDS, 'digit_boxes': 0},
]


class DepositSlipForm(db.Model):
    __tablename__ = 'deposit_slip_forms'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(30), nullable=False, unique=True)
    name = db.Column(db.String(100), nullable=False)
    bank_names = db.Column(db.String(200), nullable=False, default='')     # upper case, comma-separated
    width_mm = db.Column(db.Float, nullable=False)
    height_mm = db.Column(db.Float, nullable=False)
    fields = db.Column(db.String(300), nullable=False, default='')        # FIELD_KEYS, comma-separated
    digit_boxes = db.Column(db.Integer, nullable=False, default=0)
    feed_note = db.Column(db.String(300), nullable=False, default='')     # HS-9
    test_printed = db.Column(db.Boolean, nullable=False, default=False)   # HS-8
    test_printed_by = db.Column(db.String(80))
    test_printed_at = db.Column(db.DateTime)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=ph_now)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    updated_at = db.Column(db.DateTime, default=ph_now, onupdate=ph_now)
    updated_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))

    def field_list(self):
        return [k for k in (self.fields or '').split(',') if k]

    def bank_name_list(self):
        return [b for b in (self.bank_names or '').split(',') if b]

    def carries(self, field_key):
        return field_key in self.field_list()

    @property
    def label(self):
        return self.name if self.is_active else f'{self.name} (retired)'

    def to_dict(self):
        return {'key': self.key, 'name': self.name, 'bank_names': self.bank_name_list(),
                'width_mm': self.width_mm, 'height_mm': self.height_mm, 'fields': self.field_list(),
                'digit_boxes': self.digit_boxes, 'feed_note': self.feed_note or '',
                'test_printed': bool(self.test_printed), 'test_printed_by': self.test_printed_by,
                'test_printed_at': self.test_printed_at.isoformat() if self.test_printed_at else None,
                'is_active': bool(self.is_active)}

    def __repr__(self):
        return f'<DepositSlipForm {self.key}>'


@event.listens_for(DepositSlipForm.__table__, 'after_create')
def _seed_on_create(target, connection, **kw):
    """A database built with create_all gets the two forms the migration seeds on a live one."""
    now = ph_now()
    connection.execute(target.insert(), [dict(f, feed_note='', test_printed=True, test_printed_by=SEED_TESTED_BY,
                                              test_printed_at=now, is_active=True, created_at=now, updated_at=now)
                                         for f in SEED_FORMS])
