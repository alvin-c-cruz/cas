"""PO-CR: staff may REQUEST a change to an approved Purchase Order; an approver applies or rejects it.

Owner, 16 Dec 2026 13:29 (root): "use the change request like the PR for PO". It mirrors
the Purchase Requisition's amendment request (test_pr_amendment_request.py), and pins the
same invariant: staff may ASK, never WRITE. A PO's Amend is approver-only on purpose
(_has_approve_level_role), so every test that lets staff do something new is paired with
proof that the order itself did not move.

Every test issues a REAL request through the routes, because the guards live there.
"""
import json
from datetime import date
from decimal import Decimal

import pytest

from app import db
from app.amendments.models import DocumentRevision
from app.purchase_orders.amendment_models import PurchaseOrderAmendmentRequest
from app.purchase_orders.models import PurchaseOrder, PurchaseOrderItem

pytestmark = [pytest.mark.integration, pytest.mark.purchase_orders]

MODULES = ('products', 'purchase_orders')
REASON = 'Vendor quoted 12 units, not 10.'


@pytest.fixture(autouse=True)
def _open_gates(db_session, staff_user, accountant_user, branch_manila):
    """Instance flag + per-user grant + branch for both actors, or every denial
    below would pass for the wrong reason (the module gate 404s first)."""
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    for key in MODULES:
        AppSettings.set_setting('module_enabled:%s' % key, '1')
    for user in (staff_user, accountant_user):
        perms = user.get_book_permissions()
        perms.update({k: True for k in MODULES})
        user.set_book_permissions(perms)
        user.set_branches([branch_manila])
    db_session.commit(); clear_module_config_cache()
    yield
    clear_module_config_cache()


def _login(client, user, branch):
    """Direct-session login. conftest keeps ONE app context pushed for the whole
    test, so Flask-Login's cached g._login_user would otherwise keep answering as
    whoever logged in first -- switching actors mid-test needs it dropped."""
    from flask import g
    g.pop('_login_user', None)
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


@pytest.fixture
def vendor_acme(db_with_data):
    from app.vendors.models import Vendor
    v = Vendor(code='V900', name='ACME', is_active=True, default_vat_category='V12DG')
    db.session.add(v)
    db.session.commit()
    return v


def _make_draft_po(branch, vendor, number):
    po = PurchaseOrder(po_number=number, order_date=date(2026, 8, 5), status='draft',
                       vendor_id=vendor.id, vendor_name=vendor.name, notes='',
                       payment_terms='Net 30', vat_treatment='inclusive',
                       branch_id=branch.id)
    po.line_items.append(PurchaseOrderItem(
        line_number=1, description='widget', quantity=Decimal('10'),
        unit_price=Decimal('5.00'), amount=Decimal('50.00'),
        line_total=Decimal('50.00'), vat_rate=Decimal('0'), vat_amount=Decimal('0')))
    po.calculate_totals()
    db.session.add(po)
    db.session.commit()
    return po


@pytest.fixture
def approved_po(client, db_with_data, admin_user, branch_manila, vendor_acme):
    """Approved through the approve ROUTE, so Rev 0 exists and an applied request is Rev 1."""
    po = _make_draft_po(branch_manila, vendor_acme, '00997')
    _login(client, admin_user, branch_manila)
    resp = client.post(f'/purchase-orders/{po.id}/approve', follow_redirects=True)
    assert resp.status_code == 200
    db.session.expire_all()
    assert po.status == 'approved', 'fixture precondition: the approve route ran'
    return po


def _receive(po, qty, rr_number='RR-00997'):
    from app.receiving_reports.models import ReceivingReport, ReceivingReportItem
    rr = ReceivingReport(rr_number=rr_number, receipt_date=date(2026, 8, 6),
                         vendor_id=po.vendor_id, vendor_name=po.vendor_name,
                         status='approved', branch_id=po.branch_id)
    rr.line_items.append(ReceivingReportItem(
        line_number=1, purchase_order_item_id=po.line_items[0].id,
        received_quantity=Decimal(str(qty))))
    db.session.add(rr)
    db.session.commit()


def _lines(po, qty='12'):
    return json.dumps([{'po_item_id': li.id, 'product_id': li.product_id,
                        'description': li.description, 'quantity': qty,
                        'unit_price': str(li.unit_price), 'amount': str(Decimal(qty) * li.unit_price),
                        'vat_category': li.vat_category, 'vat_rate': str(li.vat_rate)}
                       for li in po.line_items])


def _file(client, po, qty='12', reason=REASON, **header):
    data = {'po_number': po.po_number, 'order_date': '2026-08-05',
            'vendor_id': po.vendor_id, 'currency': 'PHP',
            'vat_treatment': header.pop('vat_treatment', 'inclusive'),
            'payment_terms': 'Net 30', 'notes': '',
            'request_reason': reason, 'line_items': _lines(po, qty),
            'row_version': po.row_version}
    data.update(header)
    return client.post(f'/purchase-orders/{po.id}/request-amendment', data=data,
                       follow_redirects=True)


def _revs(po):
    return (DocumentRevision.query
            .filter_by(document_type='purchase_orders', document_id=po.id)
            .order_by(DocumentRevision.revision_number).all())


def _requests(po):
    return PurchaseOrderAmendmentRequest.query.filter_by(purchase_order_id=po.id).all()


def _pending(client, staff_user, branch, po, **kw):
    _login(client, staff_user, branch)
    resp = _file(client, po, **kw)
    assert resp.status_code == 200
    reqs = _requests(po)
    assert len(reqs) == 1, resp.get_data(as_text=True)[:2000]
    return reqs[0]


def _qty(po):
    db.session.expire_all()
    return db.session.get(PurchaseOrder, po.id).line_items[0].quantity


# ------------------------------------------------------------------ staff files
def test_staff_files_a_request_and_the_po_does_not_move(client, staff_user, branch_manila,
                                                        approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    assert req.status == 'pending'
    assert req.requested_by_id == staff_user.id
    assert req.request_reason == REASON
    assert req.branch_id == branch_manila.id
    assert req.proposed_lines()[0]['quantity'] == '12'
    # staff ASKED; nothing was WRITTEN
    assert _qty(approved_po) == Decimal('10')
    assert len(_revs(approved_po)) == 1


def test_filing_is_audited_as_a_request_not_an_amendment(client, staff_user, branch_manila,
                                                         approved_po):
    from app.audit.models import AuditLog
    _pending(client, staff_user, branch_manila, approved_po)
    actions = [a.action for a in AuditLog.query.filter_by(
        module='purchase_orders', record_id=approved_po.id).all()]
    assert 'amend_request' in actions
    assert actions.count('amend') == 0


def test_staff_still_cannot_amend_directly(client, staff_user, branch_manila, approved_po):
    """CONTROL: the request seam must not have widened the approver-only Amend."""
    _login(client, staff_user, branch_manila)
    resp = client.post(f'/purchase-orders/{approved_po.id}/amend', data={
        'po_number': approved_po.po_number, 'order_date': '2026-08-05',
        'vendor_id': approved_po.vendor_id, 'vat_treatment': 'inclusive',
        'payment_terms': 'Net 30', 'notes': '', 'amend_reason': REASON,
        'line_items': _lines(approved_po), 'row_version': approved_po.row_version},
        follow_redirects=True)
    assert b'You do not have permission' in resp.data
    assert _qty(approved_po) == Decimal('10')


def test_a_short_reason_is_refused(client, staff_user, branch_manila, approved_po):
    _login(client, staff_user, branch_manila)
    _file(client, approved_po, reason='too short')
    assert _requests(approved_po) == []


def test_only_one_pending_request_at_a_time(client, staff_user, branch_manila, approved_po):
    _pending(client, staff_user, branch_manila, approved_po)
    resp = _file(client, approved_po, qty='15')
    assert b'already has a change request awaiting review' in resp.data
    assert len(_requests(approved_po)) == 1


def test_a_draft_po_is_edited_not_requested(client, staff_user, branch_manila, db_with_data,
                                            vendor_acme):
    draft = _make_draft_po(branch_manila, vendor_acme, '00995')
    _login(client, staff_user, branch_manila)
    _file(client, draft)
    assert _requests(draft) == []


def test_a_closed_po_cannot_be_requested(client, staff_user, branch_manila, approved_po):
    approved_po.status = 'closed'
    db.session.commit()
    _login(client, staff_user, branch_manila)
    _file(client, approved_po)
    assert _requests(approved_po) == []


def test_a_request_below_the_received_quantity_is_refused_on_filing(
        client, staff_user, branch_manila, approved_po):
    _receive(approved_po, 4)
    _login(client, staff_user, branch_manila)
    _file(client, approved_po, qty='3')
    assert _requests(approved_po) == []


# ------------------------------------------------------------------ approver
def test_approving_applies_it_as_a_new_revision(client, staff_user, accountant_user,
                                                branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    _login(client, accountant_user, branch_manila)
    resp = client.post(f'/purchase-orders/amendment-requests/{req.id}/approve',
                       follow_redirects=True)
    assert resp.status_code == 200
    assert _qty(approved_po) == Decimal('12')
    po = db.session.get(PurchaseOrder, approved_po.id)
    assert po.total_amount == Decimal('60.00')
    assert po.status == 'approved'
    revs = _revs(po)
    assert [r.revision_number for r in revs] == [0, 1]
    assert revs[1].reason == REASON
    assert revs[1].amended_by_id == accountant_user.id
    req = db.session.get(PurchaseOrderAmendmentRequest, req.id)
    assert (req.status, req.reviewed_by_id, req.applied_revision_number) == (
        'approved', accountant_user.id, 1)


def test_a_header_change_is_applied_too(client, staff_user, accountant_user, branch_manila,
                                        approved_po):
    """PO-CR-1 A: the case that started this -- PO 01356's change was its VAT type."""
    req = _pending(client, staff_user, branch_manila, approved_po, qty='10',
                   vat_treatment='exclusive')
    assert req.get_proposed()['header']['vat_treatment'] == 'exclusive'
    _login(client, accountant_user, branch_manila)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    db.session.expire_all()
    po = db.session.get(PurchaseOrder, approved_po.id)
    assert po.vat_treatment == 'exclusive'
    assert (po.subtotal, po.vat_amount, po.total_amount) == (
        Decimal('50.00'), Decimal('6.00'), Decimal('56.00'))


def test_rejecting_leaves_the_po_untouched(client, staff_user, accountant_user,
                                           branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    _login(client, accountant_user, branch_manila)
    resp = client.post(f'/purchase-orders/amendment-requests/{req.id}/reject',
                       data={'review_notes': 'Keep 10.'}, follow_redirects=True)
    assert resp.status_code == 200
    assert _qty(approved_po) == Decimal('10')
    assert len(_revs(approved_po)) == 1
    req = db.session.get(PurchaseOrderAmendmentRequest, req.id)
    assert (req.status, req.reviewed_by_id, req.review_notes) == (
        'rejected', accountant_user.id, 'Keep 10.')


def test_a_request_cannot_be_applied_twice(client, staff_user, accountant_user,
                                           branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    _login(client, accountant_user, branch_manila)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    assert len(_revs(approved_po)) == 2


def test_staff_cannot_approve_or_reject(client, staff_user, branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/reject', follow_redirects=True)
    assert _qty(approved_po) == Decimal('10')
    assert db.session.get(PurchaseOrderAmendmentRequest, req.id).status == 'pending'


def test_receiving_after_filing_is_rechecked_at_approval(client, staff_user, accountant_user,
                                                         branch_manila, approved_po):
    """PO-CR-2 A: receiving is not blocked, so the approval re-checks. 6 requested, then 8
    received -- applying would cut the line below what was received."""
    req = _pending(client, staff_user, branch_manila, approved_po, qty='6')
    _receive(approved_po, 8)
    _login(client, accountant_user, branch_manila)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    assert _qty(approved_po) == Decimal('10')
    assert len(_revs(approved_po)) == 1
    assert db.session.get(PurchaseOrderAmendmentRequest, req.id).status == 'pending'


# ------------------------------------------------------------------ pages
def test_review_page_shows_the_reason_and_the_change(client, staff_user, accountant_user,
                                                     branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    _login(client, accountant_user, branch_manila)
    html = client.get(f'/purchase-orders/amendment-requests/{req.id}').get_data(as_text=True)
    assert REASON in html
    assert 'MODIFIED' in html
    assert 'Approve &amp; Apply' in html


def test_review_page_is_404_outside_the_approvers_branches(
        client, staff_user, accountant_user, branch_manila, main_branch, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    accountant_user.set_branches([main_branch])
    db.session.commit()
    _login(client, accountant_user, main_branch)
    assert client.get(f'/purchase-orders/amendment-requests/{req.id}').status_code == 404


def test_detail_page_offers_staff_the_request_and_approvers_the_amend(
        client, staff_user, accountant_user, branch_manila, approved_po):
    _login(client, staff_user, branch_manila)
    html = client.get(f'/purchase-orders/{approved_po.id}').get_data(as_text=True)
    assert 'Request Amendment' in html
    assert f'/purchase-orders/{approved_po.id}/amend"' not in html
    _login(client, accountant_user, branch_manila)
    html = client.get(f'/purchase-orders/{approved_po.id}').get_data(as_text=True)
    assert 'Request Amendment' not in html
    assert f'/purchase-orders/{approved_po.id}/amend"' in html


def test_detail_page_shows_a_pending_request_to_everyone(client, staff_user, accountant_user,
                                                         branch_manila, approved_po):
    req = _pending(client, staff_user, branch_manila, approved_po)
    html = client.get(f'/purchase-orders/{approved_po.id}').get_data(as_text=True)
    assert 'awaiting review' in html
    assert 'Request Amendment' not in html, 'a second request must not be offered'
    _login(client, accountant_user, branch_manila)
    html = client.get(f'/purchase-orders/{approved_po.id}').get_data(as_text=True)
    assert f'/purchase-orders/amendment-requests/{req.id}' in html


def test_a_pending_request_is_in_the_approvers_action_items(client, staff_user, accountant_user,
                                                            branch_manila, approved_po):
    from app.dashboard.action_items_service import gather_approval_items
    req = _pending(client, staff_user, branch_manila, approved_po)
    mine = [i for i in gather_approval_items(accountant_user) if i['type'] == 'PO Amendment']
    assert len(mine) == 1
    assert mine[0]['id'] == '00997'
    assert str(req.id) in mine[0]['reviewUrl']
    assert gather_approval_items(staff_user) == []


def test_only_the_fields_the_requester_changed_are_proposed(client, staff_user, accountant_user,
                                                            branch_manila, approved_po):
    """An approver may Amend the order while a request waits. Approving the request
    afterwards must not quietly put back the header fields the requester never
    touched -- so a request carries only the fields it changes."""
    req = _pending(client, staff_user, branch_manila, approved_po, qty='10',
                   vat_treatment='exclusive')
    assert set(req.proposed_header()) == {'vat_treatment'}

    po = db.session.get(PurchaseOrder, approved_po.id)
    po.payment_terms = 'Net 60'          # the approver's own change, made meanwhile
    db.session.commit()

    _login(client, accountant_user, branch_manila)
    client.post(f'/purchase-orders/amendment-requests/{req.id}/approve', follow_redirects=True)
    db.session.expire_all()
    po = db.session.get(PurchaseOrder, approved_po.id)
    assert (po.vat_treatment, po.payment_terms) == ('exclusive', 'Net 60')
