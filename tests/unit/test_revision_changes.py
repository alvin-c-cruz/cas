"""PO-REV (work order 2026-12-15-po-revision-panel-line-changes; owner 15 Dec 2026: "DEP-1: A,
go with CAS's picks"): what changed between two stored revision snapshots, in words.

Read from the snapshots only. A field is compared only when BOTH snapshots carry it: an older
snapshot that never recorded a field must not be read as a change (a missing key read as a
default is the false claim the snapshot contract warns about).
"""
from app.amendments.changes import revision_changes

HEADER = (('Vendor TIN', 'vendor_tin'), ('VAT', 'vat_treatment'), ('Total', 'total_amount_display'),
          ('Expected date', 'expected_date'))
LABELS = {'vat_treatment': {'inclusive': 'VAT Inclusive', 'exclusive': 'VAT Exclusive'}}


def _line(line_id, n, **kw):
    row = {'line_id': line_id, 'line_number': n, 'product_name': 'CEMENT', 'description': 'cement',
           'quantity': '100', 'uom_code': None, 'uom_text': None, 'unit_price_display': '250.00',
           'vat_category': 'V12DG', 'amount_display': '25000.00'}
    row.update(kw)
    return row


def _snap(lines, **header):
    h = {'vendor_tin': None, 'vat_treatment': 'inclusive', 'total_amount_display': '25000.00',
         'expected_date': None, 'approved_at': '2026-12-16T09:00:00+08:00'}
    h.update(header)
    return {'header': h, 'lines': lines}


def _changes(prev, cur):
    return revision_changes(prev, cur, HEADER, LABELS)


def test_a_modified_line_lists_each_changed_field():
    prev = _snap([_line(7, 1)])
    cur = _snap([_line(7, 1, uom_code='KG', vat_category='NV', quantity='120')])

    assert _changes(prev, cur) == ['Line 1: qty 100 → 120; unit (blank) → KG; VAT V12DG → NV']


def test_an_added_line_is_listed():
    prev = _snap([_line(7, 1)])
    cur = _snap([_line(7, 1), _line(9, 2, product_name='SAND', quantity='5', uom_code='CU.M',
                                    unit_price_display='1200.00')])

    assert _changes(prev, cur) == ['Line 2 added: SAND, qty 5 CU.M @ 1200.00']


def test_a_removed_line_is_listed():
    prev = _snap([_line(7, 1), _line(9, 2, product_name='SAND')])
    cur = _snap([_line(7, 1)])

    assert _changes(prev, cur) == ['Line 2 removed: SAND, qty 100 @ 250.00']


def test_an_unchanged_revision_lists_nothing():
    assert _changes(_snap([_line(7, 1)]), _snap([_line(7, 1)])) == []


def test_blank_and_none_are_the_same_value():
    prev = _snap([_line(7, 1, uom_text='')])
    cur = _snap([_line(7, 1, uom_text=None)])

    assert _changes(prev, cur) == []


def test_a_field_one_snapshot_never_recorded_is_not_a_change():
    old = _line(7, 1)
    del old['uom_code']
    del old['uom_text']
    cur = _line(7, 1, uom_code='KG')

    assert _changes(_snap([old]), _snap([cur])) == []


def test_unit_falls_back_to_the_typed_unit_when_no_code_was_recorded():
    old = _line(7, 1, uom_text='BAGS')
    del old['uom_code']
    cur = _line(7, 1, uom_text='SACKS')
    del cur['uom_code']

    assert _changes(_snap([old]), _snap([cur])) == ['Line 1: unit BAGS → SACKS']


def test_header_changes_come_first_with_their_labels():
    prev = _snap([_line(7, 1)])
    cur = _snap([_line(7, 1, quantity='120')], vat_treatment='exclusive',
                total_amount_display='30000.00')

    assert _changes(prev, cur) == ['VAT: VAT Inclusive → VAT Exclusive',
                                   'Total: 25000.00 → 30000.00',
                                   'Line 1: qty 100 → 120']


def test_a_filled_in_tin_is_a_header_change():
    """Seen on PO 01356 (16 Dec 2026): the amend filled the blank TIN from the vendor master."""
    prev = _snap([_line(7, 1)])
    cur = _snap([_line(7, 1)], vendor_tin='123-456-789-000')

    assert _changes(prev, cur) == ['Vendor TIN: (blank) → 123-456-789-000']


def test_fields_outside_the_panel_list_are_not_shown():
    """approved_at was stored with "+08:00" on Rev 0 and without it on Rev 1 (PO 01356)."""
    prev = _snap([_line(7, 1)])
    cur = _snap([_line(7, 1)], approved_at='2026-12-16T09:00:00')

    assert _changes(prev, cur) == []


def test_dates_read_as_dates():
    prev = _snap([_line(7, 1)], expected_date='2026-12-20')
    cur = _snap([_line(7, 1)], expected_date='2026-12-28')

    assert _changes(prev, cur) == ['Expected date: Dec 20, 2026 → Dec 28, 2026']


def test_no_previous_snapshot_lists_nothing():
    assert revision_changes(None, _snap([_line(7, 1)]), HEADER, LABELS) == []


def test_a_long_text_change_is_named_not_printed():
    """Notes on Philgen POs run to several hundred characters; both copies in full is unreadable."""
    old_note = 'FROM PAPER PO 01325. ' + 'ENTERED IN BOXES TO MATCH THE PR. ' * 3
    new_note = 'FROM PAPER PO 01325. ' + 'ENTERED IN ROLLS AS ON THE PAPER. ' * 3
    header = HEADER + (('Notes', 'notes'),)
    prev = _snap([_line(7, 1)], notes=old_note)
    cur = _snap([_line(7, 1)], notes=new_note)

    assert revision_changes(prev, cur, header, LABELS) == ['Notes changed']


def test_a_short_text_change_is_printed():
    header = HEADER + (('Notes', 'notes'),)
    prev = _snap([_line(7, 1)], notes='Deliver to GenSan')
    cur = _snap([_line(7, 1)], notes='Deliver to Malandag')

    assert revision_changes(prev, cur, header, LABELS) == [
        'Notes: Deliver to GenSan → Deliver to Malandag']


def test_the_document_number_is_on_both_panels():
    """PRs 00914, 00915, 00972 and 00984 were amended only to change the number (Philgen copy,
    18 Dec 2026); the panel listed nothing for them."""
    from app.purchase_orders.models import PurchaseOrder
    from app.purchase_requests.models import PurchaseRequest

    assert ('PO number', 'po_number') in PurchaseOrder.REVISION_HEADER_FIELDS
    assert ('PR number', 'pr_number') in PurchaseRequest.REVISION_HEADER_FIELDS
