"""Deposit slip layouts: one per bank form (owner, 10 Nov 2026: "CAS-Q2, yes"), sanitized like the cheque layout.
Design: app-docs/superpowers/specs/2026-11-10-deposit-slip-print-design.md.

Since SLIP-NEW (approved 8 Dec 2026, "SN-OK A"; spec 2026-12-08-deposit-slip-user-forms-design.md) a layout is
kept in mm and points, in the shape of the HS-10 form file: positions to 0.01 mm (HS-1, HS-5), fonts in 0.5 pt
steps from 6 to 16 (HS-3), a centre alignment, the account-number boxes, a Total Deposit field, and a whole-print
nudge that turns as well as moves (Rotate, ±3°). A layout saved in px before then reads as the same geometry.
"""
import pytest

from app import db
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import DepositSlipForm

pytestmark = [pytest.mark.unit, pytest.mark.cash_disbursements]

CBC, BDO = 'chinabank_bnk108', 'bdo_v062019'
OLD_FIELDS = ['deposit_date', 'account_name', 'account_number', 'total_amount', 'check_bank', 'check_number',
              'check_amount']


def _form(db_session, key='metrobank_mb_i_dep_i', fields='account_name,account_boxes,check_amount,total_amount',
          boxes=13, width=215.2, height=104.8):
    f = DepositSlipForm(key=key, name='Metrobank Deposit Slip (MB-I-DEP-I)', bank_names='METROBANK',
                        width_mm=width, height_mm=height, fields=fields, digit_boxes=boxes)
    db.session.add(f)
    db.session.commit()
    return f


# ------------------------------------------------------------- the two seeded forms
def test_the_seeded_forms_lay_out_their_seven_fields(db_session):
    for key in (CBC, BDO):
        layout = ds.default_layout(key)
        assert list(layout['fields']) == OLD_FIELDS
        assert layout['account_boxes'] is None


def test_defaults_are_arial_narrow_bold_10pt_and_no_nudge(db_session):
    layout = ds.default_layout(CBC)
    assert layout['version'] == 2
    assert layout['page'] == {'fontFamily': '"Arial Narrow", Arial, sans-serif',
                              'nudge': {'x_mm': 0.0, 'y_mm': 0.0, 'rotate_deg': 0.0}}
    assert all(f['bold'] and f['font_pt'] == 10.0 for f in layout['fields'].values())
    assert layout['texts'] == []   # no X marks (owner, 9 Nov: "remove the X marks")
    assert layout['more_cheque_rows_mm'] == []


def test_chinabank_starts_where_the_interim_slip_printed(db_session):
    """The 10 Nov px positions, read in mm (96 px to the inch)."""
    f = ds.default_layout(CBC)['fields']
    assert (f['deposit_date']['x_mm'], f['deposit_date']['top_mm']) == (11.11, 16.14)
    assert (f['account_name']['x_mm'], f['account_name']['top_mm']) == (71.97, 41.8)
    assert (f['account_number']['x_mm'], f['account_number']['top_mm']) == (11.11, 48.15)
    assert (f['check_bank']['x_mm'], f['check_bank']['top_mm']) == (12.96, 79.37)
    amt = f['check_amount']     # ends at the column's right border, 139 mm
    assert amt['align'] == 'right' and round(amt['x_mm'] + amt['width_mm'], 2) == 138.91


def test_bdo_starts_where_the_interim_slip_printed(db_session):
    f = ds.default_layout(BDO)['fields']
    assert (f['deposit_date']['x_mm'], f['deposit_date']['top_mm']) == (192.09, 10.32)
    assert f['check_amount']['align'] == 'left'   # the LQ-310 prints 8in wide
    assert (f['total_amount']['x_mm'], f['total_amount']['top_mm']) == (187.06, 87.84)


def test_an_unknown_form_is_refused(db_session):
    with pytest.raises(KeyError):
        ds.default_layout('bpi_unknown')


# ------------------------------------------------------------- a new form's starting layout
def test_a_new_form_stacks_its_fields_down_the_left_edge_and_lines_up_its_boxes(db_session):
    _form(db_session)
    layout = ds.default_layout('metrobank_mb_i_dep_i')
    assert list(layout['fields']) == ['account_name', 'total_amount', 'check_amount']   # FIELD_KEYS order
    tops = [f['top_mm'] for f in layout['fields'].values()]
    assert tops == [5.0, 13.0, 21.0]
    assert all(f['x_mm'] == 5.0 and f['width_mm'] == 60.0 for f in layout['fields'].values())
    boxes = layout['account_boxes']
    assert boxes['top_mm'] == 29.0 and boxes['box_width_mm'] == 4.0
    assert boxes['xs_mm'] == [5.0 + 6.0 * i for i in range(13)]


# ------------------------------------------------------------- sanitizing
def test_sanitize_clamps_to_the_limits(db_session):
    raw = ds.default_layout(CBC)
    raw['fields']['account_name'].update(x_mm=999, top_mm=-5, font_pt=30, width_mm=0.5, align='justify')
    raw['fields']['check_number'].update(font_pt=9.7, align='center')
    raw['page'] = {'fontFamily': 'Comic Sans', 'nudge': {'x_mm': 99, 'y_mm': '-1.244', 'rotate_deg': 5}}
    clean = ds.sanitize_layout(CBC, raw)
    name = clean['fields']['account_name']
    assert (name['x_mm'], name['top_mm'], name['font_pt'], name['width_mm']) == (215.9, 0.0, 16.0, 2.0)
    assert name['align'] == 'left'                           # its default
    assert clean['fields']['check_number']['font_pt'] == 9.5
    assert clean['fields']['check_number']['align'] == 'center'
    assert clean['page'] == {'fontFamily': '"Arial Narrow", Arial, sans-serif',
                             'nudge': {'x_mm': 20.0, 'y_mm': -1.24, 'rotate_deg': 3.0}}


def test_sanitize_keeps_only_the_forms_fields(db_session):
    _form(db_session)
    raw = {'fields': {'deposit_date': {'x_mm': 10, 'top_mm': 10}, 'bogus': {}}}
    clean = ds.sanitize_layout('metrobank_mb_i_dep_i', raw)
    assert 'deposit_date' not in clean['fields'] and 'bogus' not in clean['fields']


def test_a_px_layout_reads_as_the_same_geometry(db_session):
    """A layout saved before SLIP-NEW (px, offsetX/offsetY) reads in mm and points, with no turn."""
    old = {'paper': 'letter', 'dateFormat': 'mdy_dash', 'extras': [],
           'texts': [{'id': 't1', 'text': 'X', 'x': 100, 'y': 200, 'fontSize': 12, 'bold': False, 'hidden': False}],
           'page': {'fontFamily': '"Courier New", Courier, monospace', 'offsetX': 0.5, 'offsetY': -1.2},
           'fields': {'account_name': {'x': 272, 'y': 158, 'fontSize': 13, 'bold': True, 'hidden': False,
                                       'width': 260, 'align': 'left'}}}
    clean = ds.sanitize_layout(CBC, old)
    assert clean['dateFormat'] == 'mdy_dash'
    assert clean['page'] == {'fontFamily': '"Courier New", Courier, monospace',
                             'nudge': {'x_mm': 0.5, 'y_mm': -1.2, 'rotate_deg': 0.0}}
    assert clean['fields']['account_name'] == {'x_mm': 71.97, 'top_mm': 41.8, 'width_mm': 68.79, 'align': 'left',
                                               'font_pt': 10.0, 'bold': True, 'hidden': False}
    assert clean['texts'] == [{'id': 't1', 'text': 'X', 'x_mm': 26.46, 'top_mm': 52.92, 'width_mm': 60.0,
                               'align': 'left', 'font_pt': 9.0, 'bold': False, 'hidden': False}]


def test_more_boxes_keep_the_placed_ones_and_continue_at_their_spacing(db_session):
    f = _form(db_session, boxes=3)
    saved = ds.sanitize_layout(f.key, {'account_boxes': {'top_mm': 15, 'box_width_mm': 4, 'font_pt': 10,
                                                         'bold': True, 'xs_mm': [32.2, 38.25, 44.2]}})
    f.digit_boxes = 5
    db.session.commit()
    grown = ds.sanitize_layout(f.key, saved)
    assert grown['account_boxes']['xs_mm'] == [32.2, 38.25, 44.2, 50.15, 56.1]
    f.digit_boxes = 2
    db.session.commit()
    assert ds.sanitize_layout(f.key, grown)['account_boxes']['xs_mm'] == [32.2, 38.25]


# ------------------------------------------------------------- the account number in boxes (SN-BOX A)
def test_the_digits_fill_the_boxes():
    assert ds.box_digits('1234-5678-9012-3', 13) == (list('1234567890123'), '')


def test_a_count_that_differs_leaves_every_box_blank_and_says_why():
    digits, notice = ds.box_digits('123456789012', 13)
    assert digits == [''] * 13
    assert notice == ('The account number has 12 digits; this form has 13 boxes. '
                      "Write it by hand or correct the payee's account number.")


def test_no_account_number_leaves_the_boxes_blank_quietly():
    assert ds.box_digits('', 13) == ([''] * 13, '')


# ------------------------------------------------------------- unchanged helpers
def test_the_slip_fonts_offer_arial_narrow_first():
    assert ds.ALLOWED_FONTS[0] == '"Arial Narrow", Arial, sans-serif'
    assert '"Courier New", Courier, monospace' in ds.ALLOWED_FONTS


@pytest.mark.parametrize('bank, form', [
    ('CBC', CBC), ('CHINA BANK', CBC), ('Chinabank', CBC), ('China Banking Corporation', CBC),
    ('CBC / EASTWOOD', CBC), ('BDO', BDO), ('BDO Unibank', BDO), ('bdo masangkay', BDO), ('Banco de Oro', BDO),
    ('BPI', None), ('METROBANK', None), ('Sterling Bank of Asia', None), ('', None), (None, None),
])
def test_a_bank_is_known_by_its_aliases(db_session, bank, form):
    assert ds.form_for_bank(bank) == form


def test_the_vendors_form_wins(db_session):
    assert ds.pick_form(BDO, 'CBC') == (BDO, '')


def test_a_blank_form_follows_a_known_bank(db_session):
    assert ds.pick_form(None, 'BDO Unibank') == (BDO, '')
    assert ds.pick_form('', 'CHINA BANK') == (CBC, '')


def test_a_form_that_does_not_exist_is_ignored(db_session):
    assert ds.pick_form('retired_form', 'BDO') == (BDO, '')


def test_no_bank_starts_on_the_first_form_quietly(db_session):
    assert ds.pick_form(None, '') == (CBC, '')
    assert ds.pick_form(None, None) == (CBC, '')


def test_another_bank_starts_on_the_first_form_with_a_notice(db_session):
    form, notice = ds.pick_form(None, 'BPI')
    assert form == CBC
    assert 'BPI' in notice and 'vendor maintenance' in notice


def test_an_employees_notice_points_to_employee_maintenance(db_session):
    form, notice = ds.pick_form(None, 'METROBANK', payee='employee')
    assert form == CBC
    assert "employee's bank (METROBANK)" in notice and 'employee maintenance' in notice


def test_deposit_to_names_bank_name_and_number():
    assert ds.deposit_to_line('CBC', 'ALBERTO B. HAUS', '136102037793') == \
        'Deposit to: CBC — ALBERTO B. HAUS, 136102037793'


def test_deposit_to_says_what_is_missing():
    assert ds.deposit_to_line('', 'ACCUPOINT SYSTEMS, INC.', '') == \
        'Deposit to: bank not on file — ACCUPOINT SYSTEMS, INC., account number not on file'
    assert ds.deposit_to_line(None, None, None) == \
        'Deposit to: bank not on file — name not on file, account number not on file'


@pytest.mark.parametrize('value', [float('inf'), float('-inf'), float('nan'), 'abc', None, 1e999])
def test_a_number_that_is_not_one_falls_back(value):
    """What tests/unit/test_clamp_overflow_all_modules.py asked of the old _clamp: 1e999 from a JSON payload."""
    assert ds._num(value, 0, 10, 5.0) == 5.0
