"""Product packing and the packing line saved on SO, DR and SI lines (PK-1)

Owner, 20 Dec 2026 (in the root, relayed): "PK-1 A" (a packing field on the product), "PK-2: fix the
packing line when the document is saved", "PK-3: drafts get the packing line when next saved",
"PK-4 A" -- given as the go to build the rehearsal with these nullable columns.

- products: case_unit_id (the unit a case is counted in, e.g. CASE), case_content_qty and
  case_content_unit_id (what one case holds, e.g. 50 PACKS), pack_text (e.g. "X 100 G").
- sales_order_items, delivery_receipt_items, sales_invoice_items: packing_line, the text worked out
  when the line is saved (PK-2 A), so a document reprints as issued.

Purely additive: every column is nullable and starts NULL, so no existing product or document
changes and nothing prints differently until a product is given its packing. Hand-written; FKs are
NAMED so a later batch rebuild can reproduce them.

Revision ID: pkline_0001
Revises: poamd_0001
Create Date: 2026-12-20
"""
import sqlalchemy as sa
from alembic import op

revision = 'pkline_0001'
down_revision = 'poamd_0001'
branch_labels = None
depends_on = None

LINE_TABLES = ('sales_order_items', 'delivery_receipt_items', 'sales_invoice_items')


def upgrade():
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.add_column(sa.Column('case_unit_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('case_content_qty', sa.Numeric(15, 6), nullable=True))
        batch_op.add_column(sa.Column('case_content_unit_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('pack_text', sa.String(length=60), nullable=True))
        batch_op.create_foreign_key('fk_products_case_unit', 'units_of_measure',
                                    ['case_unit_id'], ['id'])
        batch_op.create_foreign_key('fk_products_case_content_unit', 'units_of_measure',
                                    ['case_content_unit_id'], ['id'])
    for table in LINE_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column('packing_line', sa.String(length=200), nullable=True))


def downgrade():
    for table in reversed(LINE_TABLES):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column('packing_line')
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.drop_constraint('fk_products_case_content_unit', type_='foreignkey')
        batch_op.drop_constraint('fk_products_case_unit', type_='foreignkey')
        batch_op.drop_column('pack_text')
        batch_op.drop_column('case_content_unit_id')
        batch_op.drop_column('case_content_qty')
        batch_op.drop_column('case_unit_id')
