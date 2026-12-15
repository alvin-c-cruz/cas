"""SLIP-NEW task 1: deposit slip forms become records (table deposit_slip_forms).

Owner, 2 Dec 2026: "create a work order for dposit slip creating new layout"; design approved 8 Dec 2026
("SN-OK A"), app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, section 1: the two
forms that lived in code (Chinabank BNK-108, BDO V062019) are seeded under their present keys, so every
saved layout, payee choice and voucher choice keeps pointing at the same key.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from app import db
from app.deposit_slip_forms.models import DepositSlipForm

CBC, BDO = 'chinabank_bnk108', 'bdo_v062019'


def test_a_fresh_database_has_the_two_seeded_forms(db_session):
    rows = {f.key: f for f in DepositSlipForm.query.all()}
    assert set(rows) == {CBC, BDO}
    cbc, bdo = rows[CBC], rows[BDO]
    assert cbc.name == 'Chinabank Check Deposit Slip (BNK-108)'
    assert cbc.bank_name_list() == ['CBC', 'CHINABANK']
    assert (float(cbc.width_mm), float(cbc.height_mm)) == (226.0, 97.0)
    assert cbc.field_list() == ['deposit_date', 'account_name', 'account_number', 'total_amount',
                                'check_bank', 'check_number', 'check_amount']
    assert cbc.digit_boxes == 0 and cbc.is_active
    # printed for weeks before SLIP-NEW, so no HS-8 warning (the CAS tab's call)
    assert cbc.test_printed and cbc.test_printed_by == 'in use before SLIP-NEW'
    assert bdo.name == 'BDO Check Transaction Slip (V062019)'
    assert bdo.bank_name_list() == ['BDO', 'BANCODEORO']
    assert (float(bdo.width_mm), float(bdo.height_mm)) == (216.3, 103.6)


def test_keys_are_unique(db_session):
    import pytest
    from sqlalchemy.exc import IntegrityError
    db.session.add(DepositSlipForm(key=CBC, name='Another', width_mm=100, height_mm=50, fields='account_name'))
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()


def test_to_dict_lists_the_fields_and_bank_names(db_session):
    d = db.session.query(DepositSlipForm).filter_by(key=BDO).one().to_dict()
    assert d['key'] == BDO and d['bank_names'] == ['BDO', 'BANCODEORO']
    assert d['fields'][0] == 'deposit_date' and d['digit_boxes'] == 0 and d['is_active'] is True


# ------------------------------------------------------------- the migration
CAS_ROOT = Path(__file__).resolve().parents[2]


def _run_flask(args, db_path):
    env = dict(os.environ, SECRET_KEY='migration-test', FLASK_APP='flask_app.py',
               SQLALCHEMY_DATABASE_URI=f'sqlite:///{db_path}')
    env.pop('CAS_EXPECT_COMPANY', None)
    return subprocess.run([sys.executable, '-m', 'flask', 'db', *args], cwd=CAS_ROOT, env=env,
                          capture_output=True, text=True, check=True)


def test_the_migration_seeds_the_two_forms_and_leaves_saved_layouts_alone(tmp_path):
    db_path = tmp_path / 'dsform.db'; db_path.touch()
    _run_flask(['upgrade', 'drpo_0001'], db_path)
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO app_settings (key, value) VALUES ('deposit_slip_layout:chinabank_bnk108', '{\"x\": 1}')")
    con.commit(); con.close()

    _run_flask(['upgrade', 'dsform_0001'], db_path)
    con = sqlite3.connect(db_path)
    rows = con.execute('SELECT key, name, width_mm, height_mm, digit_boxes, is_active, test_printed '
                       'FROM deposit_slip_forms ORDER BY key').fetchall()
    assert rows == [('bdo_v062019', 'BDO Check Transaction Slip (V062019)', 216.3, 103.6, 0, 1, 1),
                    ('chinabank_bnk108', 'Chinabank Check Deposit Slip (BNK-108)', 226.0, 97.0, 0, 1, 1)]
    assert con.execute("SELECT value FROM app_settings WHERE key = 'deposit_slip_layout:chinabank_bnk108'"
                       ).fetchone() == ('{"x": 1}',)
    con.close()

    _run_flask(['downgrade', 'drpo_0001'], db_path)
    con = sqlite3.connect(db_path)
    assert con.execute("SELECT name FROM sqlite_master WHERE name = 'deposit_slip_forms'").fetchone() is None
    con.close()
