"""PO-REV (work order 2026-12-15-po-revision-panel-line-changes): under each revision, the PO
and PR pages list what changed against the revision before it, read from the stored snapshots.
The first amendment compares against Rev 0, the order as approved; Rev 0 itself lists nothing.
"""
from decimal import Decimal

import pytest

from app import db
from app.amendments.service import write_revision
from app.amendments.snapshot import money
from app.purchase_orders.models import PurchaseOrderItem
from tests.integration.test_po_revision_panel import (  # noqa: F401  (fixtures)
    _detail, _entry, approved_po, logged_in, po_enabled, vendor_acme)
from tests.integration.test_pr_amend_ui import (  # noqa: F401  (fixture)
    _detail as pr_detail, _login as pr_login, _pr, pr_enabled)

pytestmark = [pytest.mark.integration]


def _amended_po(po, user):
    """Rev 0 as approved; Rev 1 changes line 1's qty, unit and VAT; Rev 2 adds a line.
    Returns the order's total after Rev 1 and after Rev 2, as the snapshots store them."""
    write_revision(po, user.id, baseline=True)
    db.session.commit()
    line = po.line_items[0]
    line.quantity = Decimal('12')
    line.amount = line.line_total = Decimal('60.00')
    line.uom_text = 'KG'
    line.vat_category = 'NV'
    po.calculate_totals()
    write_revision(po, user.id, reason='Supplier repacked the widgets')
    db.session.commit()
    total_1 = money(po.total_amount)
    po.line_items.append(PurchaseOrderItem(
        line_number=2, description='bolts', quantity=Decimal('3'), unit_price=Decimal('2.00'),
        amount=Decimal('6.00'), line_total=Decimal('6.00'), vat_rate=Decimal('0'),
        vat_amount=Decimal('0')))
    po.calculate_totals()
    write_revision(po, user.id, reason='Bolts added to the same order')
    db.session.commit()
    return total_1, money(po.total_amount)


def test_each_po_revision_lists_its_own_line_changes(client, approved_po, admin_user):
    total_1, total_2 = _amended_po(approved_po, admin_user)

    html = _detail(client, approved_po)

    rev1 = _entry(html, 1)
    assert 'Line 1: qty 10 → 12; unit (blank) → KG; VAT (blank) → NV; amount 50.00 → 60.00' in rev1
    assert 'added' not in rev1
    rev2 = _entry(html, 2)
    assert 'Line 2 added: bolts, qty 3 @ 2.00' in rev2
    assert 'Line 1:' not in rev2, 'Rev 2 compares against Rev 1, not the original'
    assert total_1 != total_2
    assert f'Total: {total_1} → {total_2}' in rev2


def test_rev_0_lists_no_changes(client, approved_po, admin_user):
    _amended_po(approved_po, admin_user)

    rev0 = _entry(_detail(client, approved_po), 0)

    assert 'Line ' not in rev0
    assert 'Original approved order' in rev0


def test_a_removed_po_line_is_listed(client, approved_po, admin_user):
    write_revision(approved_po, admin_user.id, baseline=True)
    approved_po.line_items.append(PurchaseOrderItem(
        line_number=2, description='nuts', quantity=Decimal('4'), unit_price=Decimal('1.00'),
        amount=Decimal('4.00'), line_total=Decimal('4.00'), vat_rate=Decimal('0'),
        vat_amount=Decimal('0')))
    write_revision(approved_po, admin_user.id, reason='Nuts added to the order')
    db.session.commit()
    approved_po.line_items.remove(approved_po.line_items[1])
    write_revision(approved_po, admin_user.id, reason='Nuts taken off the order')
    db.session.commit()

    rev2 = _entry(_detail(client, approved_po), 2)

    assert 'Line 2 removed: nuts, qty 4 @ 1.00' in rev2


def test_the_pr_page_lists_line_changes_too(client, accountant_user, main_branch, db_session):
    pr_login(client, accountant_user, main_branch)
    pr = _pr(db_session, main_branch)
    write_revision(pr, accountant_user.id, baseline=True)
    db_session.commit()
    line = pr.line_items[0]
    line.quantity = Decimal('12')
    line.uom_text = 'sack'
    write_revision(pr, accountant_user.id, reason='Site asked for two more sacks')
    db_session.commit()

    rev1 = _entry(pr_detail(client, pr), 1)

    assert 'Line 1: qty 10 → 12; unit bag → sack' in rev1


def test_an_amendment_through_the_real_route_lists_its_change(client, db_session, accountant_user,
                                                              main_branch):
    """End to end: the PR amend route writes the revision; the page lists what it changed."""
    import json
    pr_login(client, accountant_user, main_branch)
    pr = _pr(db_session, main_branch, status='submitted')
    client.post(f'/purchase-requests/{pr.id}/approve', follow_redirects=True)
    db_session.refresh(pr)
    client.post(f'/purchase-requests/{pr.id}/amend', data={
        'pr_number': pr.pr_number, 'request_date': '2026-08-10', 'reason': 'Site needs cement',
        'amend_reason': 'quantity corrected after site re-measure',
        'row_version': str(pr.row_version),
        'line_items': json.dumps([{'pr_item_id': pr.line_items[0].id,
                                   'description': 'Cement', 'quantity': '25'}]),
    }, follow_redirects=True)

    rev1 = _entry(pr_detail(client, pr), 1)

    assert 'Line 1: qty 10 → 25' in rev1
