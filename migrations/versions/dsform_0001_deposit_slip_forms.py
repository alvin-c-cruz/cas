"""Deposit slip forms become records (SLIP-NEW)

Owner, 2 Dec 2026: "create a work order for dposit slip creating new layout"; design approved 8 Dec 2026
("SN-OK A"): app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md. A full-access user makes
a new bank's slip form in the app instead of in code.

The two forms that lived in code are seeded under their present keys, so every saved layout
(app_settings `deposit_slip_layout:<key>`), every payee's Deposit Slip Form and every CDV's saved slip form
keeps pointing at the same form. Nothing saved is moved or rewritten.

Revision ID: dsform_0001
Revises: poamd_0001 (re-pointed 24 Dec 2026 from drpo_0001, when SLIP-NEW was laid onto main 01cbe1f7)
Create Date: 2026-12-09
"""
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op

revision = 'dsform_0001'
down_revision = 'poamd_0001'   # re-pointed 24 Dec 2026 (was drpo_0001): main moved on to PO-CR's poamd_0001
branch_labels = None
depends_on = None

_OLD_FIELDS = 'deposit_date,account_name,account_number,total_amount,check_bank,check_number,check_amount'
_SEED = [
    {'key': 'chinabank_bnk108', 'name': 'Chinabank Check Deposit Slip (BNK-108)', 'bank_names': 'CBC,CHINABANK',
     'width_mm': 226.0, 'height_mm': 97.0, 'fields': _OLD_FIELDS, 'digit_boxes': 0},
    {'key': 'bdo_v062019', 'name': 'BDO Check Transaction Slip (V062019)', 'bank_names': 'BDO,BANCODEORO',
     'width_mm': 216.3, 'height_mm': 103.6, 'fields': _OLD_FIELDS, 'digit_boxes': 0},
]


def upgrade():
    table = op.create_table(
        'deposit_slip_forms',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('key', sa.String(length=30), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('bank_names', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('width_mm', sa.Float(), nullable=False),
        sa.Column('height_mm', sa.Float(), nullable=False),
        sa.Column('fields', sa.String(length=300), nullable=False, server_default=''),
        sa.Column('digit_boxes', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('feed_note', sa.String(length=300), nullable=False, server_default=''),
        sa.Column('test_printed', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('test_printed_by', sa.String(length=80), nullable=True),
        sa.Column('test_printed_at', sa.DateTime(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('created_by_id', sa.Integer(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('updated_by_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], name='fk_deposit_slip_forms_created_by_id_users'),
        sa.ForeignKeyConstraint(['updated_by_id'], ['users.id'], name='fk_deposit_slip_forms_updated_by_id_users'),
        sa.UniqueConstraint('key', name='uq_deposit_slip_forms_key'),
    )
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)   # PH time, as ph_now()
    # The two were printed for weeks before SLIP-NEW, so they open without the HS-8 "not yet test-printed" warning.
    op.bulk_insert(table, [dict(f, feed_note='', test_printed=True, test_printed_by='in use before SLIP-NEW',
                                test_printed_at=now, is_active=True,
                                created_at=now, updated_at=now) for f in _SEED])


def downgrade():
    op.drop_table('deposit_slip_forms')
