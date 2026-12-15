"""VENDOR-PRINT: the vendor's information prints from a pop-up page, the Vendor Information Sheet.

Owner, typed in the root Wed 2 Dec 2026: "issue work order that Vendor page information should be printable. design a
popup webpage that user can print." Work order app-docs/bug-reports/2026-12-02-vendor-page-printable.md; built for
Release 12 on "NEXT A" (8 Dec 2026).

Pinned here:
- A Print button on the vendor page for anyone who may open the vendor page; it opens /vendors/<id>/print.
- The print page sits behind the same gates as the vendor page (login, the Vendors module).
- The four groups of the vendor form, in the form's order, with the form's labels; a blank field prints a dash.
- The account number prints masked (last 4 shown) unless "Show full account number" is ticked.
- Every withholding tax code is listed, one per line.
- The footer: created and last changed (date and user, from the audit log), printed by whom and when.
- Signature lines only when the company setting is on (off by default); only a full-access user switches it.
- Printing writes no audit row, and the sheet shows no branch (the vendor master is shared by all branches).
"""
import re
from decimal import Decimal

import pytest

from app import db
from app.audit.models import AuditLog
from app.users.models import User
from app.vat_categories.models import VATCategory
from app.vendors.models import Vendor
from app.withholding_tax.models import WithholdingTax

pytestmark = [pytest.mark.vendors, pytest.mark.integration]

DASH = '—'


def _login(client, user, branch):
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['selected_branch_id'] = branch.id


@pytest.fixture
def admin_in(client, admin_user, main_branch):
    admin_user.set_branches([main_branch]); db.session.commit()
    _login(client, admin_user, main_branch)
    return client


@pytest.fixture
def full_vendor(db_session):
    cat = VATCategory(code='V12DG', name='Input Tax Domestic Goods', rate=Decimal('12.00'), is_active=True)
    wt1 = WithholdingTax(code='WC158', name='Goods - Top 20,000', rate=Decimal('1.00'), is_active=True)
    wt2 = WithholdingTax(code='WC160', name='Services - Top 20,000', rate=Decimal('2.00'), is_active=True)
    db_session.add_all([cat, wt1, wt2]); db_session.commit()
    v = Vendor(code='V226', name='WORKSFINE MARKETING CONSULTANCY', is_active=True,
               address='12 Rizal St.\nGeneral Santos City', postal_code='9500', tin='123-456-789-000',
               default_vat_category='V12DG', contact_person='Juan Dela Cruz', phone='0917 555 0101',
               email='accounts@worksfine.test', payment_terms='Net 30', check_payee_name='WORKSFINE MKTG',
               bank_name='BDO', bank_account_name='WORKSFINE MARKETING CONSULTANCY',
               bank_account_number='002610098582', deposit_slip_form=None)
    v.withholding_taxes = [wt2, wt1]
    db_session.add(v); db_session.commit()
    return v


@pytest.fixture
def bare_vendor(db_session):
    v = Vendor(code='V900', name='BARE VENDOR', is_active=False)
    db_session.add(v); db_session.commit()
    v.payment_terms = None          # the column's default fills 'Net 30' on insert; blank it as an old row may be
    db_session.commit()
    return v


def _sheet(client, vendor, **query):
    resp = client.get(f'/vendors/{vendor.id}/print', query_string=query)
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


def _row(html, label):
    """The printed value beside a label: the <td> after <th>label</th>, tags stripped, whitespace folded."""
    m = re.search(r'<th[^>]*>\s*%s\s*</th>\s*<td[^>]*>(.*?)</td>' % re.escape(label), html, re.S)
    assert m, f'no row labelled {label!r}'
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', m.group(1))).strip()


# --- the button on the vendor page ------------------------------------------------------------------------------------

def test_the_vendor_page_has_a_print_button_that_opens_the_sheet(admin_in, full_vendor):
    html = admin_in.get(f'/vendors/{full_vendor.id}').get_data(as_text=True)
    button = re.search(r'<a\b[^>]*\bdata-vendor-sheet\b[^>]*>', html)
    assert button, 'no Print button'
    assert f'href="/vendors/{full_vendor.id}/print"' in button.group(0)


def test_a_staff_user_who_may_view_vendors_gets_the_button_and_the_sheet(client, db_session, main_branch, full_vendor):
    staff = User(username='vstaff', email='vstaff@t.com', full_name='Vendor Staff', role='staff', is_active=True)
    staff.set_password('pw12345'); staff.set_book_permissions({'vendors': True}); staff.set_branches([main_branch])
    db_session.add(staff); db_session.commit()
    _login(client, staff, main_branch)
    page = client.get(f'/vendors/{full_vendor.id}').get_data(as_text=True)
    assert 'data-vendor-sheet' in page
    assert 'Edit Vendor' not in page                       # the button does not ride on the edit right
    assert 'Vendor Information Sheet' in _sheet(client, full_vendor)


# --- the gates ----------------------------------------------------------------------------------------------------------

def test_the_sheet_needs_a_login(client, full_vendor):
    resp = client.get(f'/vendors/{full_vendor.id}/print')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_a_user_without_the_vendors_module_is_refused_as_on_the_vendor_page(client, db_session, main_branch,
                                                                            full_vendor):
    staff = User(username='apstaff', email='apstaff@t.com', full_name='AP Staff', role='staff', is_active=True)
    staff.set_password('pw12345'); staff.set_book_permissions({'accounts_payable': True})
    staff.set_branches([main_branch])
    db_session.add(staff); db_session.commit()
    _login(client, staff, main_branch)
    assert client.get(f'/vendors/{full_vendor.id}').status_code == 302
    assert client.get(f'/vendors/{full_vendor.id}/print').status_code == 302


def test_an_unknown_vendor_is_404(admin_in):
    assert admin_in.get('/vendors/987654/print').status_code == 404


# --- what it prints ------------------------------------------------------------------------------------------------------

def test_the_four_groups_print_in_the_forms_order_with_its_labels(admin_in, full_vendor):
    html = _sheet(admin_in, full_vendor, full_account='1')
    groups = [m.group(1) for m in re.finditer(r'<h2 class="group">([^<]+)</h2>', html)]
    assert groups == ['Vendor Details', 'Tax Information', 'Contact Information', 'Payment Information']
    expected = [
        ('Vendor Code', 'V226'), ('Registered Name', 'WORKSFINE MARKETING CONSULTANCY'), ('Status', 'Active'),
        ('Address', '12 Rizal St. General Santos City'), ('Postal Code', '9500'), ('TIN', '123-456-789-000'),
        ('Registration Type', 'V12DG ' + DASH + ' Input Tax Domestic Goods'),
        ('Contact Person', 'Juan Dela Cruz'), ('Phone', '0917 555 0101'), ('Email', 'accounts@worksfine.test'),
        ('Payment Terms', '30 DAYS'), ('Check Payee Name', 'WORKSFINE MKTG'), ('Bank', 'BDO'),
        ('Account Name', 'WORKSFINE MARKETING CONSULTANCY'), ('Account Number', '002610098582'),
        ('Deposit Slip Form', 'Follows bank name'),
    ]
    for label, value in expected:
        assert _row(html, label) == value, label
    # the labels run in the form's order down the page
    at = [html.index('>%s<' % label) for label, _ in expected]
    assert at == sorted(at)
    assert 'Vendor Information Sheet' in html


def test_every_withholding_code_is_listed_one_per_line(admin_in, full_vendor):
    html = _sheet(admin_in, full_vendor)
    cell = re.search(r'<th[^>]*>\s*Withholding Tax\s*</th>\s*<td[^>]*>(.*?)</td>', html, re.S).group(1)
    lines = [re.sub(r'\s+', ' ', x).strip() for x in re.findall(r'<div class="wt">(.*?)</div>', cell, re.S)]
    assert lines == ['WC158 ' + DASH + ' Goods - Top 20,000 (1.00%)',
                     'WC160 ' + DASH + ' Services - Top 20,000 (2.00%)']


def test_blank_fields_print_a_dash(admin_in, bare_vendor):
    html = _sheet(admin_in, bare_vendor)
    for label in ('Address', 'Postal Code', 'TIN', 'Registration Type', 'Withholding Tax', 'Contact Person',
                  'Phone', 'Email', 'Payment Terms', 'Check Payee Name', 'Bank', 'Account Name', 'Account Number'):
        assert _row(html, label) == DASH, label
    assert _row(html, 'Status') == 'Inactive'
    assert 'None' not in re.sub(r'<script.*?</script>', '', html, flags=re.S)


def test_the_account_number_is_masked_unless_ticked(admin_in, full_vendor):
    masked = _sheet(admin_in, full_vendor)
    assert _row(masked, 'Account Number') == '•' * 8 + '8582'
    assert '002610098582' not in masked
    assert re.search(r'<input[^>]*name="full_account"[^>]*>', masked).group(0).count('checked') == 0
    full = _sheet(admin_in, full_vendor, full_account='1')
    assert _row(full, 'Account Number') == '002610098582'
    assert 'checked' in re.search(r'<input[^>]*name="full_account"[^>]*>', full).group(0)


def test_a_short_account_number_is_masked_whole(admin_in, full_vendor):
    full_vendor.bank_account_number = '8582'
    db.session.commit()
    assert _row(_sheet(admin_in, full_vendor), 'Account Number') == '•' * 4


def test_the_footer_names_who_created_and_last_changed_it_and_who_printed(admin_in, admin_user, db_session,
                                                                          full_vendor):
    from datetime import datetime
    admin_user.full_name = 'Alvin Admin'
    db.session.add_all([
        AuditLog(module='vendor', action='create', record_id=full_vendor.id, user_id=admin_user.id,
                 timestamp=datetime(2026, 12, 2, 8, 47)),
        AuditLog(module='vendor', action='update', record_id=full_vendor.id, user_id=admin_user.id,
                 timestamp=datetime(2026, 12, 3, 9, 15)),
        AuditLog(module='vendor', action='update', record_id=full_vendor.id, user_id=None,
                 timestamp=datetime(2026, 12, 1, 7, 0)),                              # older: not the last
        AuditLog(module='customer', action='update', record_id=full_vendor.id, user_id=admin_user.id,
                 timestamp=datetime(2026, 12, 9, 9, 0)),                              # another module's row
    ])
    db.session.commit()
    footer = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', re.search(r'<footer class="sheet-meta">(.*?)</footer>',
                                                                  _sheet(admin_in, full_vendor), re.S).group(1)))
    assert 'Created Dec 02, 2026 08:47 AM by Alvin Admin' in footer
    assert 'Last changed Dec 03, 2026 09:15 AM by Alvin Admin' in footer
    assert re.search(r'Printed by Alvin Admin on \w{3} \d{2}, \d{4} \d{2}:\d{2} [AP]M', footer)


def test_without_audit_rows_the_footer_falls_back_to_the_vendor_row(admin_in, full_vendor):
    from datetime import datetime
    full_vendor.created_at = datetime(2026, 9, 1, 10, 0)
    full_vendor.updated_at = datetime(2026, 9, 1, 10, 0)
    db.session.commit()
    html = _sheet(admin_in, full_vendor)
    footer = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', re.search(r'<footer class="sheet-meta">(.*?)</footer>',
                                                                  html, re.S).group(1)))
    assert 'Created Sep 01, 2026 10:00 AM' in footer and 'Created Sep 01, 2026 10:00 AM by' not in footer
    assert 'Last changed' not in footer                                   # never changed since it was created


def test_the_sheet_carries_its_own_print_and_close_buttons_hidden_in_print(admin_in, full_vendor):
    html = _sheet(admin_in, full_vendor)
    bar = re.search(r'<div class="no-print[^"]*"[^>]*>(.*?)</div>', html, re.S).group(1)
    assert 'window.print()' in bar and 'window.close()' in bar
    assert re.search(r'@media print\s*\{[^}]*\.no-print\s*\{\s*display:\s*none', html)
    assert re.search(r'@page\s*\{[^}]*size:', html)
    assert 'counter(page)' in html                                        # the page number


def test_printing_writes_no_audit_row_and_shows_no_branch(admin_in, full_vendor, main_branch):
    before = AuditLog.query.count()
    html = _sheet(admin_in, full_vendor)
    assert AuditLog.query.count() == before
    assert main_branch.name not in html and 'Branch' not in html


# --- signature lines: a company setting, off by default ------------------------------------------------------------------

def test_no_signature_lines_by_default(admin_in, full_vendor):
    html = _sheet(admin_in, full_vendor)
    assert 'class="sig-row"' not in html
    assert 'Prepared by' not in html


def test_a_full_access_user_switches_signature_lines_on_and_off(admin_in, full_vendor):
    from app.settings import AppSettings
    resp = admin_in.post('/vendors/sheet-signatures', data={'on': '1', 'vendor_id': full_vendor.id})
    assert resp.status_code == 302 and resp.headers['Location'].endswith(f'/vendors/{full_vendor.id}/print')
    assert AppSettings.get_setting('vendor_sheet_signatures') == '1'
    html = _sheet(admin_in, full_vendor)
    roles = re.findall(r'<div class="role">([^<]+)</div>', html)
    assert roles == ['Prepared by', 'Checked by', 'Approved by']
    admin_in.post('/vendors/sheet-signatures', data={'on': '0', 'vendor_id': full_vendor.id})
    assert 'class="sig-row"' not in _sheet(admin_in, full_vendor)


def test_only_a_full_access_user_may_switch_them(client, db_session, main_branch, full_vendor):
    from app.settings import AppSettings
    staff = User(username='vstaff2', email='vstaff2@t.com', full_name='Vendor Staff', role='staff', is_active=True)
    staff.set_password('pw12345'); staff.set_book_permissions({'vendors': True}); staff.set_branches([main_branch])
    db_session.add(staff); db_session.commit()
    _login(client, staff, main_branch)
    assert 'sheet-signatures' not in _sheet(client, full_vendor)            # no switch offered
    resp = client.post('/vendors/sheet-signatures', data={'on': '1', 'vendor_id': full_vendor.id})
    assert resp.status_code in (302, 403)
    assert AppSettings.get_setting('vendor_sheet_signatures') in (None, '', '0')
