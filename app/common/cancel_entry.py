"""Cancelling a posted document takes its own entry out of the books -- no reversal JE.

CANC-M, owner, 2 Dec 2026, for Philgen's accountant: "Cancelation of a document, ei. CV, should
not automatically trigger a JV entry. Cancelled should have no amount in the Journals and
Ledgers." His choice A: the cancel is made in the document's own month, which must be open; when
that month is closed it is refused and the accountant makes an adjusting JV by hand. CAS never
makes that JV itself.

How the entry is kept: the document's own JournalEntry stays, lines and amounts untouched, and its
status becomes 'cancelled' -- as a JV cancel has always done. Every book and report reads only
status == 'posted' entries (GL, TB, subsidiary ledgers, statements, bank, dashboard, integrity
check), so one status change takes the amounts out everywhere at once, and nothing has to be
deleted: the amounts stay readable on the document and in the audit row, and the journal of
original entry still lists the number, marked CANCELLED with no amounts, so the series stays
accounted for. Documents cancelled before this change keep their reversal JE; they are not
converted.

Used by the SI, APV, CDV and CRV cancel routes.
"""
from app.utils import ph_now


def cancel_refusal(je, doc_date, label, number):
    """Why this posted document may not be cancelled now, or None.

    The month that must be open is the one its entry is posted in (the document's own date when
    it has no entry), and an entry cleared in a bank reconciliation is refused, as the
    administrator's override refuses it: taking it out would change a reconciliation already
    done."""
    from app.common.admin_override import reconciled_line_count
    from app.periods.utils import is_period_closed
    own_date = (je.entry_date if je is not None and je.entry_date else None) or doc_date
    if own_date and is_period_closed(own_date):
        return (f'Cannot cancel {label} {number}: {own_date:%B %Y} is closed. Make an '
                'adjusting journal voucher in an open month instead.')
    if je is not None and reconciled_line_count(je.id):
        return (f'Cannot cancel {label} {number}: it is cleared in a bank reconciliation. '
                'Unclear it in the reconciliation first.')
    return None


def take_entry_out_of_books(je, number):
    """Mark the document's own entry cancelled. Its lines stay; no reversal entry is made."""
    if je is None:
        raise ValueError(f'{number} has no journal entry to take out of the books.')
    je.status = 'cancelled'
    je.cancelled_at = ph_now()
    return je


def cancel_audit_note(je):
    """The audit row's account of what left the books, with the amount."""
    return (f'No reversal entry: its own entry {je.display_number} '
            f'({je.total_debit or 0:,.2f}) is out of the books, kept as cancelled.')


CANCEL_FLASH = 'Its entry is out of the books; no reversal entry was made.'

#: Statuses whose document prints again, stamped CANCELLED or VOID across the page
#: (_doc_stamp.html), whatever the print-access setting (CANC-1; owner, 3 Dec 2026: "#3 A",
#: "PRINT-1 A"). Cheque and deposit-slip printing stay refused for them.
STAMPED_STATUSES = ('cancelled', 'voided')
