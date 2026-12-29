"""SN-GATE A (owner, 15 Dec 2026, "SN-GATE: A"): the deploy integrity check can be told the rows a migration is
expected to create in a NEW table ("deposit_slip_forms: 2"). Exactly that passes; any other new data still fails.

Why: SLIP-NEW's migration dsform_0001 creates `deposit_slip_forms` with the two forms already in use (Chinabank BNK-108,
BDO V062019). On the 15 Dec rehearsal copies the check read `drift: deposit_slip_forms:None->2`, INTEGRITY FAILED.
"""
import pytest

from app.integrity.checks import compare_aggregates

pytestmark = pytest.mark.unit


def _aggs(counts, dr='0', cr='0'):
    return {'table_counts': dict(counts), 'tb_debit': dr, 'tb_credit': cr}


def _finding(findings, check):
    return next((f for f in findings if f['check'] == check), None)


BEFORE = _aggs({'users': 2})


def test_the_named_new_rows_pass_and_are_named_in_a_note():
    findings = compare_aggregates(BEFORE, _aggs({'users': 2, 'deposit_slip_forms': 2}),
                                  expected_new={'deposit_slip_forms': 2})
    assert _finding(findings, 'aggregate_row_counts')['ok'] is True
    note = _finding(findings, 'aggregate_expected_new_rows')
    assert note['ok'] is True and note['level'] == 'note'
    assert note['detail'] == 'new rows as expected: deposit_slip_forms:None->2'


def test_a_different_count_than_named_still_fails():
    f = _finding(compare_aggregates(BEFORE, _aggs({'users': 2, 'deposit_slip_forms': 3}),
                                    expected_new={'deposit_slip_forms': 2}), 'aggregate_row_counts')
    assert f['ok'] is False
    assert 'deposit_slip_forms:None->3 (expected None->2)' in f['detail']


def test_a_named_table_that_did_not_appear_fails():
    """The expectation says the migration ran; if the table is not there, something is off."""
    f = _finding(compare_aggregates(BEFORE, _aggs({'users': 2}), expected_new={'deposit_slip_forms': 2}),
                 'aggregate_row_counts')
    assert f['ok'] is False
    assert 'deposit_slip_forms:None->None (expected None->2)' in f['detail']


def test_a_named_table_that_already_existed_fails():
    f = _finding(compare_aggregates(_aggs({'users': 2, 'deposit_slip_forms': 2}),
                                    _aggs({'users': 2, 'deposit_slip_forms': 4}),
                                    expected_new={'deposit_slip_forms': 2}), 'aggregate_row_counts')
    assert f['ok'] is False
    assert 'deposit_slip_forms:2->4 (expected None->2)' in f['detail']


def test_other_new_data_beside_the_named_rows_still_fails():
    f = _finding(compare_aggregates(BEFORE, _aggs({'users': 2, 'deposit_slip_forms': 2, 'backfilled_thing': 7}),
                                    expected_new={'deposit_slip_forms': 2}), 'aggregate_row_counts')
    assert f['ok'] is False
    assert 'backfilled_thing:None->7' in f['detail']
    assert 'deposit_slip_forms' not in f['detail']


def test_without_a_name_the_new_rows_fail_as_before():
    f = _finding(compare_aggregates(BEFORE, _aggs({'users': 2, 'deposit_slip_forms': 2})), 'aggregate_row_counts')
    assert f['ok'] is False
    assert f['detail'] == 'drift: deposit_slip_forms:None->2'
