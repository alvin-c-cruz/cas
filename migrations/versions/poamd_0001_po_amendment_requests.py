"""Purchase Order change requests (PO-CR): staff ask, approvers apply.

Owner, 16 Dec 2026: "use the change request like the PR for PO"; the new table was
approved at 13:36 ("go with CAS's picks for PO-CR", PO-CR-3 A).

The twin of pramd_0001 (pr_amendment_requests), and like it purely ADDITIVE: one
new table, no column added to or altered on any existing table, so a client that
never uses the feature is byte-identical afterwards.

Hand-written (Migrate() has no render_as_batch). create_table needs no batch
wrapper. Every FK is NAMED so a later batch rebuild can reproduce it.

Revision ID: poamd_0001
Revises: drpo_0001
"""
import sqlalchemy as sa
from alembic import op

revision = 'poamd_0001'
down_revision = 'drpo_0001'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'po_amendment_requests',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('purchase_order_id', sa.Integer(), nullable=False),
        sa.Column('branch_id', sa.Integer(), nullable=False),
        sa.Column('requested_by_id', sa.Integer(), nullable=False),
        sa.Column('request_reason', sa.Text(), nullable=False),
        sa.Column('proposed_json', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False,
                  server_default='pending'),
        sa.Column('reviewed_by_id', sa.Integer(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('review_notes', sa.Text(), nullable=True),
        sa.Column('applied_revision_number', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        # RowVersioned's column: the optimistic-lock guard for approve/reject.
        sa.Column('row_version', sa.Integer(), nullable=False, server_default='1'),
        sa.PrimaryKeyConstraint('id', name='pk_po_amendment_requests'),
        sa.ForeignKeyConstraint(['purchase_order_id'], ['purchase_orders.id'],
                                name='fk_po_amend_req_purchase_order'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'],
                                name='fk_po_amend_req_branch'),
        sa.ForeignKeyConstraint(['requested_by_id'], ['users.id'],
                                name='fk_po_amend_req_requested_by'),
        sa.ForeignKeyConstraint(['reviewed_by_id'], ['users.id'],
                                name='fk_po_amend_req_reviewed_by'),
    )
    op.create_index('ix_po_amendment_requests_purchase_order_id',
                    'po_amendment_requests', ['purchase_order_id'])
    op.create_index('ix_po_amendment_requests_branch_id',
                    'po_amendment_requests', ['branch_id'])
    op.create_index('ix_po_amendment_requests_status',
                    'po_amendment_requests', ['status'])
    # The hot path: "does this order have a pending request?" is asked on every
    # detail page and on every request filed.
    op.create_index('ix_po_amend_req_pending', 'po_amendment_requests',
                    ['purchase_order_id', 'status'])


def downgrade():
    op.drop_index('ix_po_amend_req_pending', table_name='po_amendment_requests')
    op.drop_index('ix_po_amendment_requests_status', table_name='po_amendment_requests')
    op.drop_index('ix_po_amendment_requests_branch_id', table_name='po_amendment_requests')
    op.drop_index('ix_po_amendment_requests_purchase_order_id',
                  table_name='po_amendment_requests')
    op.drop_table('po_amendment_requests')
