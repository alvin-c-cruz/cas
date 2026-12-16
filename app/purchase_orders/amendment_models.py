"""Staff-initiated change request for an already-approved Purchase Order.

PO-CR (owner, 16 Dec 2026: "use the change request like the PR for PO"; picks
1A/2A/3A at 13:36). The twin of PurchaseRequestAmendmentRequest
(app/purchase_requests/amendment_models.py), for the same reason: a PO's Amend is
approver-only (purchase_orders.views._has_approve_level_role), so staff must never
gain a write path onto an approved order. This table is the seam that lets them
ASK without letting them WRITE. The order itself is touched only by the approver-
gated apply path, which runs Amend's own applier and appends a DocumentRevision.

The proposal is JSON, as on the requisition -- written once, read for the diff,
applied or discarded. Unlike the requisition's it carries the HEADER as well as the
lines (PO-CR-1 A): `{'header': {...}, 'lines': [...]}`.
"""
import json

from app import db
from app.utils import ph_now
from app.utils.concurrency import RowVersioned


class PurchaseOrderAmendmentRequest(RowVersioned, db.Model):
    """One staff request to change one approved order.

    RowVersioned because approve/reject are the classic lost-update pair: two
    approvers acting a moment apart would otherwise both apply it.
    """
    __tablename__ = 'po_amendment_requests'
    __table_args__ = (
        db.Index('ix_po_amend_req_pending', 'purchase_order_id', 'status'),
    )

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'

    #: Becomes the revision's reason, where amend_reason already requires >= 10.
    MIN_REASON_LEN = 10

    id = db.Column(db.Integer, primary_key=True)
    purchase_order_id = db.Column(db.Integer, db.ForeignKey('purchase_orders.id'),
                                  nullable=False, index=True)
    # Branch-scoped from day one, like the requisition's request table.
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id'),
                          nullable=False, index=True)
    requested_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    request_reason = db.Column(db.Text, nullable=False)
    proposed_json = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), default=STATUS_PENDING, nullable=False, index=True)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    review_notes = db.Column(db.Text, nullable=True)
    #: Which revision this became, once applied. Null while pending/rejected.
    applied_revision_number = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=ph_now, nullable=False)

    purchase_order = db.relationship('PurchaseOrder',
                                     backref=db.backref('amendment_requests', lazy='dynamic'))
    branch = db.relationship('Branch', foreign_keys=[branch_id])
    requested_by = db.relationship('User', foreign_keys=[requested_by_id])
    reviewed_by = db.relationship('User', foreign_keys=[reviewed_by_id])

    # ------------------------------------------------------------------
    def get_proposed(self):
        """The proposed payload as a dict; {} when unreadable. Never raises."""
        try:
            value = json.loads(self.proposed_json or '{}')
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def set_proposed(self, payload):
        self.proposed_json = json.dumps(payload)

    def proposed_lines(self):
        lines = self.get_proposed().get('lines')
        return lines if isinstance(lines, list) else []

    def proposed_header(self):
        header = self.get_proposed().get('header')
        return header if isinstance(header, dict) else {}

    @property
    def is_pending(self):
        return self.status == self.STATUS_PENDING

    def __repr__(self):
        return ('<PurchaseOrderAmendmentRequest po=%s status=%s>'
                % (self.purchase_order_id, self.status))
