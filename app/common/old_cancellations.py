"""`flask convert-old-cancellations`: give the documents cancelled before CANC-M the CANC-M form.

CANC-OLD (work order 2026-12-18-convert-old-method-cancellations). Owner, 18 Dec 2026, on a
cancelled CDV whose amounts still showed in the downloaded journal: "CANC-OLD: B.. all cancelled
should be this wat". Then, 20 Dec 2026: "CO-1 B, CO-2 A, build CANC-OLD", "CO-3 A", "RN-1 A".

Before CANC-M (3 Dec 2026) a cancel left the document's own entry posted and posted a reversal JV
beside it (`reference` CANCEL-<number>, `reversed_entry_id` = the own entry). The books netted to
zero, but the journal of original entry still showed the amounts. For each such SI, APV, CDV and
CRV this command:

* marks the own entry cancelled, lines and amounts kept (`take_entry_out_of_books`, as CANC-M);
* deletes the reversal JV with its lines (CO-1 B);
* renumbers the JVs left in each month that lost a reversal, from 0001 without gaps, and rewrites
  a moved JV number where an entry's description, reference or line text names it (RN-1 A);
* names the JV numbers the next new JVs of those months will be given (CO-3 A: a freed number is
  issued again, as after any deleted JV);
* writes an audit row for every change, citing this order.

Without `--apply` it is a dry run that changes nothing (CO-2 A). A pair is left as it is, and
said why, when its month is closed, when a line of either entry is cleared in a bank
reconciliation, when converting it would move the trial balance of any month (the reversal is
not a mirror in the same month), or when anything else points at the reversal JV. A payroll,
depreciation or transfer reversal is never touched: only a cancelled document's own entry is
looked at. Run it again and it finds nothing.
"""
import getpass
import json
import re
from dataclasses import dataclass
from decimal import Decimal

import click
from flask.cli import with_appcontext

ORDER_NOTE = ('CANC-OLD (work order 2026-12-18-convert-old-method-cancellations). Owner 18 Dec '
              '2026: "CANC-OLD: B.. all cancelled should be this wat"; 20 Dec 2026: CO-1 B '
              '(delete the reversal JV), CO-2 A, CO-3 A, RN-1 A (renumber the JVs left).')

JV_NUMBER = re.compile(r'JV-\d{4}-\d{2}-\d{4,}')
JV_PREFIX = re.compile(r'^(JV-\d{4}-\d{2}-)(\d+)$')


@dataclass
class OldCancellation:
    label: str          # SI / APV / CDV / CRV
    module: str         # the document's audit module
    doc: object
    number: str
    own: object         # the document's own entry, still posted
    reversal: object    # the posted reversal JV beside it, or None
    refusal: str = None


def _kinds():
    from app.accounts_payable.models import AccountsPayable
    from app.cash_disbursements.models import CashDisbursementVoucher
    from app.cash_receipts.models import CashReceiptVoucher
    from app.sales_invoices.models import SalesInvoice
    return (('SI', 'sales_invoice', SalesInvoice, 'invoice_number'),
            ('APV', 'accounts_payable', AccountsPayable, 'ap_number'),
            ('CDV', 'cash_disbursement', CashDisbursementVoucher, 'cdv_number'),
            ('CRV', 'cash_receipt', CashReceiptVoucher, 'crv_number'))


def find_old_cancellations():
    """Every cancelled SI, APV, CDV and CRV whose own entry is still posted."""
    from app.journal_entries.models import JournalEntry
    found = []
    for label, module, model, number_attr in _kinds():
        docs = (model.query.filter(model.status == 'cancelled',
                                   model.journal_entry_id.isnot(None))
                .order_by(model.id).all())
        for doc in docs:
            own = doc.journal_entry
            if own is None or own.status != 'posted':
                continue
            reversals = (JournalEntry.query
                         .filter(JournalEntry.reversed_entry_id == own.id,
                                 JournalEntry.status == 'posted')
                         .order_by(JournalEntry.id).all())
            item = OldCancellation(label, module, doc, getattr(doc, number_attr), own,
                                   reversals[0] if len(reversals) == 1 else None)
            item.refusal = _refusal(item, reversals)
            found.append(item)
    return found


def _refusal(item, reversals):
    """Why this pair must be left as it is, or None."""
    from app.common.admin_override import reconciled_line_count
    from app.periods.utils import is_period_closed
    if not reversals:
        return 'no posted reversal entry was found beside it'
    if len(reversals) > 1:
        return f'{len(reversals)} posted reversal entries point at its entry'
    rev = reversals[0]
    for je in (item.own, rev):
        if je.entry_date and is_period_closed(je.entry_date):
            return f'{je.entry_date:%B %Y} is closed'
        if reconciled_line_count(je.id):
            return f'{je.entry_number} is cleared in a bank reconciliation'
    moved = _months_that_would_move(item.own, rev)
    if moved:
        return ('converting would change the trial balance of ' + ', '.join(moved)
                + ' (its reversal is not a mirror in the same month)')
    other = _other_references(rev, item.own)
    if other:
        return f'{rev.entry_number} is referenced by {other}'
    return None


def _months_that_would_move(own, rev):
    """Months whose per-account totals change when both entries leave the books."""
    net = {}
    for je in (own, rev):
        month = (je.entry_date.year, je.entry_date.month) if je.entry_date else None
        for line in je.lines:
            key = (month, line.account_id)
            net[key] = net.get(key, Decimal('0')) + Decimal(str(line.debit_amount or 0)) \
                - Decimal(str(line.credit_amount or 0))
    months = sorted({m for (m, _a), v in net.items() if v != 0 and m}, reverse=False)
    return [f'{_month_name(y, mo)}' for y, mo in months]


def _month_name(year, month):
    from datetime import date
    return f'{date(year, month, 1):%B %Y}'


def _other_references(rev, own):
    """Tables (other than its own lines, and the own entry's reversed_by_id) whose rows point at
    the reversal JV. Deleting it would leave them dangling."""
    from sqlalchemy import func, select
    from app import db
    found = []
    for table in db.metadata.sorted_tables:
        for col in table.columns:
            if not any(fk.column.table.name == 'journal_entries' and fk.column.name == 'id'
                       for fk in col.foreign_keys):
                continue
            if table.name == 'journal_entry_lines':
                continue
            query = select(func.count()).select_from(table).where(col == rev.id)
            if table.name == 'journal_entries':
                query = query.where(table.c.id != rev.id)
                if col.name == 'reversed_by_id':
                    query = query.where(table.c.id != own.id)
            if db.session.execute(query).scalar():
                found.append(f'{table.name}.{col.name}')
    try:
        from app.fixed_assets import services as fixed_asset_services
        tags = fixed_asset_services.get_tags_for_document('jv', rev.id)
        if tags:
            found.append('fixed asset ' + ', '.join(a.code for a in tags))
    except Exception:
        pass
    return ', '.join(found)


@dataclass
class RenumberPlan:
    moves: list         # (entry, old number, new number)
    freed: list         # numbers the next new JVs will be given
    texts: list         # (entry or line, field, old text, new text, label)
    stale: list         # (label, field, deleted number): text naming a deleted reversal, left as is


def renumber_plan(todo):
    """RN-1 A: the JVs left in each month that loses a reversal, renumbered from 0001."""
    from app.journal_entries.models import JournalEntry, JournalEntryLine
    deleted = {i.reversal.entry_number for i in todo}
    prefixes = sorted({m.group(1) for n in deleted if (m := JV_PREFIX.match(n or ''))})
    moves, freed = [], []
    for prefix in prefixes:
        numbered = []
        for je in JournalEntry.query.filter(JournalEntry.entry_number.like(f'{prefix}%')).all():
            m = JV_PREFIX.match(je.entry_number or '')
            if m and m.group(1) == prefix:
                numbered.append((int(m.group(2)), je))
        numbered.sort(key=lambda t: (t[0], t[1].id))
        survivors = [je for _n, je in numbered if je.entry_number not in deleted]
        for position, je in enumerate(survivors, start=1):
            new = f'{prefix}{position:04d}'
            if new != je.entry_number:
                moves.append((je, je.entry_number, new))
        freed += [f'{prefix}{n:04d}' for n in sorted({n for n, _je in numbered})
                  if n > len(survivors)]

    mapping = {old: new for _je, old, new in moves}
    texts, stale = [], []

    def swap(text):
        return JV_NUMBER.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)

    def look(obj, field, label):
        old = getattr(obj, field) or ''
        for number in sorted(set(JV_NUMBER.findall(old)) & deleted):
            stale.append((label, field, number))
        new = swap(old)
        if new != old:
            texts.append((obj, field, old, new, label))

    if deleted:
        for je in JournalEntry.query.filter(
                (JournalEntry.description.like('%JV-%')) | (JournalEntry.reference.like('%JV-%'))):
            if je.entry_number not in deleted:
                for field in ('description', 'reference'):
                    look(je, field, je.entry_number)
        for line in JournalEntryLine.query.filter(JournalEntryLine.description.like('%JV-%')):
            entry = line.entry
            if entry is not None and entry.entry_number not in deleted:
                look(line, 'description', f'{entry.entry_number} line {line.line_number}')
    return RenumberPlan(moves, freed, texts, stale)


def _audit(module, action, record_id, identifier, old_values, new_values, notes, branch_id):
    """An audit row inside the conversion's own transaction (log_audit commits on its own)."""
    from app import db
    from app.audit.models import AuditLog
    db.session.add(AuditLog(
        module=module, action=action, record_id=record_id, record_identifier=identifier,
        branch_id=branch_id, old_values=json.dumps(old_values) if old_values else None,
        new_values=json.dumps(new_values) if new_values else None, notes=notes))


def apply_conversion(todo, plan, actor):
    """Convert every pair in *todo* and carry out *plan*, in one transaction."""
    from app import db
    from app.common.admin_override import journal_entry_snapshot
    from app.common.cancel_entry import take_entry_out_of_books
    note = f'{ORDER_NOTE} Run by {actor}.'
    for item in todo:
        own, rev = item.own, item.reversal
        snapshot = journal_entry_snapshot(rev)
        rev_number, rev_id = rev.entry_number, rev.id
        if own.reversed_by_id == rev.id:
            own.reversed_by_id = None
        take_entry_out_of_books(own, item.number)
        db.session.delete(rev)   # its lines go with it
        _audit('journal_entry', 'delete', rev_id, rev_number, snapshot, None,
               f'Reversal of {item.label} {item.number} deleted. {note}', rev.branch_id)
        _audit('journal_entry', 'cancel_converted', own.id, own.display_number,
               {'status': 'posted'}, {'status': 'cancelled'},
               f'Own entry of {item.label} {item.number} taken out of the books. {note}',
               own.branch_id)
        _audit(item.module, 'cancel_converted', item.doc.id, item.number, None, None,
               f'{item.label} {item.number}: own entry {own.display_number} '
               f'({own.total_debit or 0:,.2f}) kept as cancelled; reversal {rev_number} '
               f'deleted. {note}', item.doc.branch_id)
    db.session.flush()

    # Two steps, so no number is ever held by two entries at the flush (unique index).
    for je, _old, new in plan.moves:
        je.entry_number = f'{new}~{je.id}'
    db.session.flush()
    for je, old, new in plan.moves:
        je.entry_number = new
        _audit('journal_entry', 'renumber', je.id, new, {'entry_number': old},
               {'entry_number': new}, f'JV renumbered after its month lost a reversal. {note}',
               je.branch_id)
    changed = {}   # entry id -> (entry, old values, new values): one audit row per entry
    for obj, field, old, new, _label in plan.texts:
        setattr(obj, field, new)
        record = obj if hasattr(obj, 'entry_number') else obj.entry
        key = field if record is obj else f'line {obj.line_number} {field}'
        _rec, olds, news = changed.setdefault(record.id, (record, {}, {}))
        olds[key], news[key] = old, new
    for record, olds, news in changed.values():
        _audit('journal_entry', 'update', record.id, record.entry_number, olds, news,
               f'A JV number in its text follows the renumbering. {note}', record.branch_id)
    db.session.commit()


def _describe(item):
    own, rev = item.own, item.reversal
    head = (f'  {item.label} {item.number} (branch {item.doc.branch_id}): own entry '
            f'{own.entry_number} {own.entry_date} {own.total_debit or 0:,.2f}')
    if rev is None:
        return head
    return f'{head} -> cancelled; reversal {rev.entry_number} {rev.entry_date} -> deleted'


@click.command('convert-old-cancellations')
@click.option('--apply', 'do_apply', is_flag=True,
              help='Make the change. Without it, a dry run that changes nothing.')
@with_appcontext
def convert_old_cancellations_cmd(do_apply):
    """Give documents cancelled before CANC-M the CANC-M form (CANC-OLD)."""
    items = find_old_cancellations()
    if not items:
        click.echo('No old-method cancellations found. Nothing to do.')
        return
    todo = [i for i in items if i.refusal is None]
    left = [i for i in items if i.refusal is not None]
    plan = renumber_plan(todo)

    mode = 'APPLY' if do_apply else 'DRY RUN: nothing is changed; run again with --apply'
    click.echo(f'CANC-OLD -- {mode}')
    click.echo(f'Old-method cancellations found: {len(items)} '
               f'(to convert: {len(todo)}, left as they are: {len(left)})')
    for item in todo:
        click.echo(_describe(item))
    for item in left:
        click.echo(f'{_describe(item)}\n    LEFT AS IT IS: {item.refusal}')
    if todo:
        click.echo('Trial balance: unchanged (each pair nets to zero, account by account, '
                   'within its month).')
    if plan.moves:
        click.echo('JV renumbering (RN-1 A):')
        for je, old, new in plan.moves:
            click.echo(f'  {old} -> {new}  ({je.status}, dated {je.entry_date})')
    if plan.texts:
        click.echo('Text naming a moved JV number:')
        for _obj, field, old, new, label in plan.texts:
            changed = [(a, b) for a, b in zip(old.splitlines(), new.splitlines()) if a != b]
            for a, b in changed or [(old, new)]:
                click.echo(f'  {label} {field}: {a.strip()!r}\n    -> {b.strip()!r}')
    if plan.stale:
        click.echo('Text naming a deleted reversal JV (left as it is; check it by hand):')
        for label, field, number in plan.stale:
            click.echo(f'  {label} {field} names {number}')
    for number in plan.freed:
        click.echo(f'{number} will be given to the next JV of {number[3:10]}.')

    if not do_apply or not todo:
        return
    try:
        actor = f'server user {getpass.getuser()}'
    except Exception:
        actor = 'server user unknown'
    apply_conversion(todo, plan, actor)
    click.echo(f'Done: {len(todo)} converted, {len(left)} left as they are, '
               f'{len(plan.moves)} JVs renumbered, {len(plan.texts)} texts updated.')
