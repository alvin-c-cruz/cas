"""CV-ORD step 2 (owner, 28 Dec 2026: "follow this in SI, CR, AP and GJ. In all documents we have. but do CV first").

The AP, SI and CR journal downloads and the document list exports run by document number, lowest first, compared as
numbers with step 1's key (app/journals/doc_order.py). View Journal and Print, the GJ downloads and the Books of
Accounts bundle are not changed here: those are questions with the owner.
"""
from datetime import date

from app.journals.doc_order import document_number_key


def journal_rows_by_number(rows, doc_key, number_attr, date_attr):
    """Rows from a build_columnar_* matrix, by document number. An entry row's number is its reference (the No.
    column); a voided row (no entry) carries its document under `doc_key`. Ties fall back to the date, then the
    record, so the order never shuffles."""
    def key(r):
        if r.get('is_voided'):
            d = r[doc_key]
            return (document_number_key(getattr(d, number_attr)), getattr(d, date_attr), 1, d.id)
        e = r['entry']
        return (document_number_key(e.reference), e.entry_date, 0, e.id)

    return sorted(rows, key=key)


def by_document_number(items, number_attr, date_attr):
    """A list export's records by document number, lowest first; ties by date (a blank date last), then the
    record."""
    def key(o):
        day = getattr(o, date_attr, None)
        return (document_number_key(getattr(o, number_attr, None)), day is None, day or date.min,
                getattr(o, 'id', 0) or 0)

    return sorted(items, key=key)
