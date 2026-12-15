"""A cancel uses up no JV number (CANC-M, owner 2 Dec 2026: "CANC-M A").

Until 3 Dec 2026 cancelling a posted document posted a reversal entry in the General Journal,
numbered JV-####; this file tested that numbering. A cancel now makes no reversal entry, so the
JV series is untouched by it: the next JV number is the same before and after.
"""
from datetime import date
from decimal import Decimal
import pytest

from app import db
from app.customers.models import Customer
from app.journal_entries.models import JournalEntry, JournalEntryLine
from app.journal_entries.utils import generate_jv_number
from app.sales_invoices.models import SalesInvoice

pytestmark = [pytest.mark.integration]


def test_si_cancel_takes_no_jv_number(client, db_session, main_branch, admin_user,
                                      cash_account, revenue_account):
    cust = Customer(code='C001', name='ACME')
    db.session.add(cust)
    db.session.commit()
    inv = SalesInvoice(invoice_number='AR-2099-06-0001', customer_name='ACME',
                       customer_id=cust.id, invoice_date=date(2099, 6, 5),
                       due_date=date(2099, 7, 5), branch_id=main_branch.id, status='posted',
                       subtotal=Decimal('100'), total_amount=Decimal('100'), balance=Decimal('100'),
                       amount_paid=Decimal('0'))
    db.session.add(inv)
    db.session.flush()
    je = JournalEntry(entry_number='JE-2099-0001', entry_date=date(2099, 6, 5),
                      description='Sales', reference='AR-2099-06-0001', entry_type='sale',
                      branch_id=main_branch.id, status='posted', is_balanced=True,
                      total_debit=Decimal('100'), total_credit=Decimal('100'))
    db.session.add(je)
    db.session.flush()
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=1, account_id=cash_account.id,
                                    debit_amount=Decimal('100'), credit_amount=Decimal('0')))
    db.session.add(JournalEntryLine(entry_id=je.id, line_number=2, account_id=revenue_account.id,
                                    debit_amount=Decimal('0'), credit_amount=Decimal('100')))
    inv.journal_entry_id = je.id
    db.session.commit()

    client.post('/login', data={'username': 'admin', 'password': 'admin123'},
                follow_redirects=True)
    with client.session_transaction() as s:
        s['selected_branch_id'] = main_branch.id
    next_before = generate_jv_number(main_branch.id, entry_date=date(2099, 6, 10))

    client.post(f'/sales-invoices/{inv.id}/cancel',
                data={'cancel_reason': 'Encoded twice by mistake'}, follow_redirects=True)

    db.session.refresh(inv)
    assert inv.status == 'cancelled'
    assert generate_jv_number(main_branch.id, entry_date=date(2099, 6, 10)) == next_before
    assert JournalEntry.query.filter(JournalEntry.entry_number.like('JV-%')).count() == 0
