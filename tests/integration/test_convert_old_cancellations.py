"""CANC-OLD (owner, 18 Dec 2026: "CANC-OLD: B.. all cancelled should be this wat"; 20 Dec 2026:
"CO-1 B, CO-2 A, build CANC-OLD", then "CO-3 A" and "RN-1 A").

A document cancelled before CANC-M (3 Dec 2026) kept its own entry posted and got a reversal JV
beside it, so the journal of original entry still shows its amounts. `flask
convert-old-cancellations` turns each such cancellation into the CANC-M form:

  * the document's own entry is marked cancelled (lines and amounts kept);
  * the reversal JV is deleted, with its lines (CO-1 B);
  * a dry run comes first and changes nothing; `--apply` makes the change (CO-2 A);
  * the trial balance does not move, and a pair that would move it is left alone, as is one in
    a closed month or with a line cleared in a bank reconciliation;
  * the JVs left in a month that lost a reversal are renumbered from 0001 without gaps, and a
    JV number named in an entry's text follows its move (RN-1 A);
  * the dry run names any JV number that the next JV of its month will be given (CO-3 A);
  * every change has an audit row citing the order.
"""
from datetime import date
from decimal import Decimal

import pytest

from app.audit.models import AuditLog
from app.journal_entries.models import JournalEntry, JournalEntryLine
from app.periods.models import AccountingPeriod
from app.utils import ph_now
from tests.integration.test_cancel_no_reversal import (
    AMT, CLOSED_DATE, KIND_IDS, KINDS, OPEN_DATE, OTHER_AMT, _accounts, _login, _make,
    _month_args)

pytestmark = [pytest.mark.integration]

CMD = 'convert-old-cancellations'


def _old_cancel(db_session, kind, branch_id, user, d=OPEN_DATE, reversal_date=None,
                jv_number='JV-2099-03-0001', amount=AMT):
    """A document cancelled the pre-CANC-M way: status cancelled, own entry still posted, a
    posted reversal JV mirroring it."""
    doc, je = _make(kind, db_session, branch_id, user, d=d, amount=amount)
    doc.status = 'cancelled'
    rev = JournalEntry(
        entry_number=jv_number, entry_date=reversal_date or d,
        description=f'Cancel — {KINDS[kind][5]} (reversal)',
        reference=f'CANCEL-{KINDS[kind][5]}', entry_type='reversal', is_reversing=True,
        reversed_entry_id=je.id, branch_id=branch_id, created_by_id=user.id, status='posted',
        is_balanced=True, total_debit=amount, total_credit=amount, posted_by_id=user.id,
        posted_at=ph_now())
    db_session.add(rev)
    db_session.flush()
    for i, line in enumerate(je.lines.all(), start=1):
        db_session.add(JournalEntryLine(
            entry_id=rev.id, line_number=i, account_id=line.account_id,
            description=f'Cancel: {line.description}', debit_amount=line.credit_amount,
            credit_amount=line.debit_amount))
    db_session.commit()
    return doc, je, rev


def _run(app, *args):
    return app.test_cli_runner().invoke(args=[CMD, *args])


def _trial_balance():
    """Net of every posted line, per account."""
    out = {}
    rows = (JournalEntryLine.query.join(JournalEntry, JournalEntryLine.entry_id == JournalEntry.id)
            .filter(JournalEntry.status == 'posted').all())
    for l in rows:
        out[l.account_id] = out.get(l.account_id, Decimal('0')) + (l.debit_amount or 0) - (
            l.credit_amount or 0)
    return {k: v for k, v in out.items() if v}


# ── dry run ───────────────────────────────────────────────────────────────────

def test_dry_run_lists_the_pair_and_changes_nothing(app, db_session, admin_user, main_branch):
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user)

    result = _run(app)

    assert result.exit_code == 0, result.output
    assert 'DRY RUN' in result.output
    assert KINDS['cdv'][5] in result.output
    assert 'JV-2099-03-0001' in result.output
    assert '7,654.32' in result.output
    db_session.expire_all()
    assert db_session.get(JournalEntry, je.id).status == 'posted'
    assert db_session.get(JournalEntry, rev.id) is not None


def test_dry_run_names_a_deleted_number_the_next_jv_will_get(app, db_session, admin_user,
                                                            main_branch):
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)

    result = _run(app)

    assert 'JV-2099-03-0001 will be given to the next JV of 2099-03' in result.output


def _survivors(db_session, admin_user, main_branch):
    """JV-2099-03-0002 and -0003 beside the reversal JV-2099-03-0001; 0003's text names 0002."""
    from tests.integration.test_cancel_no_reversal import _own_jv
    two = _own_jv(db_session, main_branch.id, admin_user, number='JV-2099-03-0002')
    three = _own_jv(db_session, main_branch.id, admin_user, number='JV-2099-03-0003')
    three.description = 'CORP SIDE; EXTRA SIDE REVERSED BY JV-2099-03-0002'
    three.reference = 'see JV-2099-03-0002'
    db_session.commit()
    return two, three


def test_dry_run_lists_each_jv_move_and_changes_nothing(app, db_session, admin_user,
                                                        main_branch):
    """RN-1 A (owner, 20 Dec 2026): the surviving JVs of the month are renumbered."""
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    two, three = _survivors(db_session, admin_user, main_branch)

    result = _run(app)

    assert 'JV-2099-03-0002 -> JV-2099-03-0001' in result.output
    assert 'JV-2099-03-0003 -> JV-2099-03-0002' in result.output
    assert 'JV-2099-03-0003 will be given to the next JV of 2099-03' in result.output
    assert 'REVERSED BY JV-2099-03-0001' in result.output, 'the text fix is shown'
    db_session.expire_all()
    assert db_session.get(JournalEntry, two.id).entry_number == 'JV-2099-03-0002'
    assert db_session.get(JournalEntry, three.id).entry_number == 'JV-2099-03-0003'


# ── apply ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('kind', KIND_IDS)
def test_apply_cancels_own_entry_and_deletes_the_reversal(kind, app, db_session, admin_user,
                                                          main_branch):
    doc, je, rev = _old_cancel(db_session, kind, main_branch.id, admin_user)
    rev_id, je_id = rev.id, je.id

    result = _run(app, '--apply')

    assert result.exit_code == 0, result.output
    db_session.expire_all()
    own = db_session.get(JournalEntry, je_id)
    assert own.status == 'cancelled'
    assert own.cancelled_at is not None
    assert own.lines.count() == 2, 'the own entry keeps its lines and amounts'
    assert db_session.get(JournalEntry, rev_id) is None
    assert JournalEntryLine.query.filter_by(entry_id=rev_id).count() == 0
    assert db_session.get(type(doc), doc.id).status == 'cancelled'


def test_apply_leaves_the_trial_balance_unchanged(app, db_session, admin_user, main_branch):
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    _make('cdv', db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    before = _trial_balance()

    _run(app, '--apply')

    db_session.expire_all()
    assert _trial_balance() == before
    assert before, 'the untouched voucher keeps the trial balance non-empty'


def test_cd_journal_lists_the_converted_voucher_without_amounts(client, app, db_session,
                                                               admin_user, main_branch):
    _login(client, main_branch.id)
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    _make('cdv', db_session, main_branch.id, admin_user, amount=OTHER_AMT, second=True)
    assert '7,654.32' in client.get(f'/journals/cd?{_month_args()}').data.decode()

    _run(app, '--apply')

    page = client.get(f'/journals/cd?{_month_args()}').data.decode()
    assert KINDS['cdv'][5] in page
    assert 'cancelled' in page.lower()
    assert '7,654.32' not in page, 'no amount on the converted row'
    assert '1,111.11' in page
    assert '8,765.43' not in page, 'the cancelled amount is out of the totals'


def test_general_journal_no_longer_lists_the_reversal(client, app, db_session, admin_user,
                                                     main_branch):
    _login(client, main_branch.id)
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    jv_list = '/journals/voucher?date_from=2099-03-01&date_to=2099-03-31'
    assert 'JV-2099-03-0001' in client.get(jv_list).data.decode()

    _run(app, '--apply')

    assert 'JV-2099-03-0001' not in client.get(jv_list).data.decode()


def test_apply_writes_audit_rows_citing_the_order(app, db_session, admin_user, main_branch):
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    rev_id = rev.id

    _run(app, '--apply')

    deleted = AuditLog.query.filter_by(module='journal_entry', action='delete',
                                       record_id=rev_id).one()
    assert 'CANC-OLD' in deleted.notes
    assert 'JV-2099-03-0001' in (deleted.old_values or '')
    own = AuditLog.query.filter_by(module='journal_entry', action='cancel_converted',
                                   record_id=je.id).one()
    assert 'posted' in own.old_values and 'cancelled' in own.new_values
    doc_row = AuditLog.query.filter_by(module='cash_disbursement', action='cancel_converted',
                                       record_id=doc.id).one()
    assert 'CANC-OLD' in doc_row.notes and 'JV-2099-03-0001' in doc_row.notes


def test_apply_renumbers_the_surviving_jvs_and_fixes_their_text(app, db_session, admin_user,
                                                               main_branch):
    from app.journal_entries.utils import generate_jv_number
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    two, three = _survivors(db_session, admin_user, main_branch)
    two_id, three_id = two.id, three.id

    result = _run(app, '--apply')

    assert result.exit_code == 0, result.output
    db_session.expire_all()
    two, three = db_session.get(JournalEntry, two_id), db_session.get(JournalEntry, three_id)
    assert two.entry_number == 'JV-2099-03-0001'
    assert three.entry_number == 'JV-2099-03-0002'
    assert three.description == 'CORP SIDE; EXTRA SIDE REVERSED BY JV-2099-03-0001'
    assert three.reference == 'see JV-2099-03-0001'
    assert generate_jv_number(entry_date=OPEN_DATE) == 'JV-2099-03-0003'
    moved = AuditLog.query.filter_by(module='journal_entry', action='renumber',
                                     record_id=three_id).one()
    assert 'JV-2099-03-0003' in moved.old_values and 'JV-2099-03-0002' in moved.new_values
    assert 'RN-1 A' in moved.notes
    text = AuditLog.query.filter_by(module='journal_entry', action='update',
                                    record_id=three_id).one()
    assert 'REVERSED BY JV-2099-03-0002' in text.old_values
    assert 'REVERSED BY JV-2099-03-0001' in text.new_values


def test_dry_run_flags_text_naming_a_deleted_reversal(app, db_session, admin_user, main_branch):
    """After the renumber that number belongs to another JV, so the text is shown for a hand
    check rather than silently pointing elsewhere."""
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    two, _three = _survivors(db_session, admin_user, main_branch)
    two.description = 'Corrects JV-2099-03-0001'
    db_session.commit()

    result = _run(app)

    assert 'JV-2099-03-0002 description names JV-2099-03-0001' in result.output


def test_months_without_a_deleted_reversal_are_not_renumbered(app, db_session, admin_user,
                                                             main_branch):
    from tests.integration.test_cancel_no_reversal import _own_jv
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    feb = _own_jv(db_session, main_branch.id, admin_user, d=date(2099, 2, 5),
                  number='JV-2099-02-0002')

    _run(app, '--apply')

    db_session.expire_all()
    assert db_session.get(JournalEntry, feb.id).entry_number == 'JV-2099-02-0002'


def test_a_second_run_finds_nothing(app, db_session, admin_user, main_branch):
    _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    _run(app, '--apply')

    result = _run(app)

    assert result.exit_code == 0
    assert 'No old-method cancellations' in result.output


# ── left alone ────────────────────────────────────────────────────────────────

def _assert_untouched(db_session, je_id, rev_id):
    db_session.expire_all()
    assert db_session.get(JournalEntry, je_id).status == 'posted'
    assert db_session.get(JournalEntry, rev_id) is not None


def test_closed_month_is_left_alone(app, db_session, admin_user, main_branch):
    db_session.add(AccountingPeriod(year=CLOSED_DATE.year, month=CLOSED_DATE.month,
                                    status='closed'))
    db_session.commit()
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user, d=CLOSED_DATE,
                               jv_number='JV-2024-01-0001')

    result = _run(app, '--apply')

    assert 'January 2024 is closed' in result.output
    _assert_untouched(db_session, je.id, rev.id)


def test_reconciled_line_is_left_alone(app, db_session, admin_user, main_branch):
    from app.bank_accounts.models import BankAccount
    from app.bank_reconciliation.models import BankReconciliation, ReconciliationItem
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    dr, cr = _accounts(db_session)
    bank = BankAccount(branch_id=main_branch.id, code='CANCOBK', name='Cancold Bank',
                       account_id=cr.id)
    db_session.add(bank)
    db_session.flush()
    rec = BankReconciliation(bank_account_id=bank.id, statement_date=OPEN_DATE,
                             statement_ending_balance=Decimal('0'), beginning_balance=Decimal('0'))
    db_session.add(rec)
    db_session.flush()
    db_session.add(ReconciliationItem(reconciliation_id=rec.id, je_line_id=rev.lines.first().id))
    db_session.commit()

    result = _run(app, '--apply')

    assert 'bank reconciliation' in result.output
    _assert_untouched(db_session, je.id, rev.id)


def test_reversal_in_another_month_is_left_alone(app, db_session, admin_user, main_branch):
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user,
                               reversal_date=date(2099, 4, 2), jv_number='JV-2099-04-0001')

    result = _run(app, '--apply')

    assert 'trial balance' in result.output.lower()
    _assert_untouched(db_session, je.id, rev.id)


def test_reversal_of_a_document_not_cancelled_is_not_listed(app, db_session, admin_user,
                                                          main_branch):
    """A payroll-style CANCEL- reversal, or one beside a document still posted, is not an
    old-method document cancellation."""
    doc, je, rev = _old_cancel(db_session, 'cdv', main_branch.id, admin_user)
    doc.status = 'posted'
    db_session.commit()

    result = _run(app, '--apply')

    assert 'No old-method cancellations' in result.output
    _assert_untouched(db_session, je.id, rev.id)
