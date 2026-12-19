"""What changed between two revisions, in words, read from their stored snapshots.

PO-REV (work order 2026-12-15-po-revision-panel-line-changes; owner, 15 Dec 2026: "DEP-1: A, go
with CAS's picks"). The revision panels on the PO and PR pages showed who amended, when and why,
but not what changed. The snapshots already hold every line field, so this reads them only: no
migration, and nothing about how a revision is written changes.

A field is compared only when BOTH snapshots carry it. An older snapshot that never recorded a
field (product_code was retired, uom_code arrived later) must not read as a change: a missing
key taken as a default is the false claim the snapshot contract warns about. Blank and None are
the same value. Lines are matched by their row id (`line_id`), so a renumbered line is the same
line, and a new or dropped row is an added or removed line.
"""
import json
import re
from datetime import date

#: (label, snapshot keys in order of preference). The first key BOTH rows carry is compared.
LINE_FIELDS = (
    ('product', ('product_name',)),
    ('description', ('description',)),
    ('qty', ('quantity',)),
    ('unit', ('uom_code', 'uom_text')),
    ('price', ('unit_price_display', 'unit_price')),
    ('VAT', ('vat_category',)),
    ('amount', ('amount_display', 'amount')),
)

ARROW = '→'
#: A text longer than this on either side is named, not printed: Philgen's PO notes run to
#: several hundred characters, and both copies in full drown the panel.
LONG_TEXT = 80
_ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _blank(value):
    return value is None or (isinstance(value, str) and value.strip() == '')


def _same(a, b):
    if _blank(a) or _blank(b):
        return _blank(a) and _blank(b)
    return str(a).strip() == str(b).strip()


def _show(value, labels=None):
    if _blank(value):
        return '(blank)'
    text = str(value).strip()
    if labels and text in labels:
        return labels[text]
    if _ISO_DATE.match(text):
        try:
            return f'{date.fromisoformat(text):%b %d, %Y}'
        except ValueError:
            return text
    return text


def _pick(old, new, keys):
    """The (old, new) pair for the first key both rows carry, or None."""
    for key in keys:
        if key in old and key in new:
            return old[key], new[key]
    return None


def _first(row, keys):
    for key in keys:
        if not _blank(row.get(key)):
            return str(row[key]).strip()
    return None


def _summary(row):
    """'SAND, qty 5 CU.M @ 1200.00' -- what a whole added or removed line was."""
    name = _first(row, ('product_name', 'description')) or '(no description)'
    parts = [name]
    qty = _first(row, ('quantity',))
    if qty is not None:
        unit = _first(row, ('uom_code', 'uom_text'))
        parts.append(f'qty {qty}' + (f' {unit}' if unit else ''))
    text = ', '.join(parts)
    price = _first(row, ('unit_price_display', 'unit_price'))
    return f'{text} @ {price}' if price is not None else text


def _line_changes(prev_lines, cur_lines):
    out = []
    old_by_id = {row.get('line_id'): row for row in prev_lines if row.get('line_id') is not None}
    cur_ids = {row.get('line_id') for row in cur_lines}
    for row in cur_lines:
        number = row.get('line_number')
        old = old_by_id.get(row.get('line_id'))
        if old is None:
            out.append(f'Line {number} added: {_summary(row)}')
            continue
        parts = []
        for label, keys in LINE_FIELDS:
            pair = _pick(old, row, keys)
            if pair is not None and not _same(*pair):
                parts.append(f'{label} {_show(pair[0])} {ARROW} {_show(pair[1])}')
        if parts:
            out.append(f'Line {number}: ' + '; '.join(parts))
    for line_id, old in old_by_id.items():
        if line_id not in cur_ids:
            out.append(f'Line {old.get("line_number")} removed: {_summary(old)}')
    return out


def revision_changes(prev, cur, header_fields=(), value_labels=None):
    """The changes from snapshot *prev* to snapshot *cur*, header first, as short sentences.

    header_fields: (label, key) pairs the panel shows for this document type; any other header
    key (status, ids, approval times) is not shown. value_labels: {key: {stored: shown}}.
    Returns [] when there is no previous snapshot.
    """
    if not prev or not cur:
        return []
    value_labels = value_labels or {}
    out = []
    old_h, new_h = prev.get('header') or {}, cur.get('header') or {}
    for label, key in header_fields:
        if key in old_h and key in new_h and not _same(old_h[key], new_h[key]):
            labels = value_labels.get(key)
            if max(len(str(old_h[key] or '')), len(str(new_h[key] or ''))) > LONG_TEXT:
                out.append(f'{label} changed')
                continue
            out.append(f'{label}: {_show(old_h[key], labels)} {ARROW} {_show(new_h[key], labels)}')
    out += _line_changes(prev.get('lines') or [], cur.get('lines') or [])
    return out


def panel_changes(revisions, header_fields=(), value_labels=None):
    """{revision_number: [changes]} for revision rows already loaded (any order).

    Each revision is compared with the one numbered just before it, when that one exists.
    Reads only `revision_number` and `snapshot_json`; makes no query.
    """

    snapshots = {}
    for r in revisions:
        try:
            snapshots[r.revision_number] = json.loads(r.snapshot_json or '{}')
        except (TypeError, ValueError):
            snapshots[r.revision_number] = None
    return {n: revision_changes(snapshots.get(n - 1), snap, header_fields, value_labels)
            for n, snap in snapshots.items()}
