"""SLIP-NEW task 6: the HS-10 deposit slip form file (version 1), read and written.

Spec app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, "HS-10: the deposit slip form file
(version 1)": geometry only; a wrong `format` or a higher `version` is refused whole ("It never half-imports"); an
unknown field key is skipped and named; a font the reader doesn't offer falls back to Arial Narrow.
"""
import json

import pytest

from app import db
from app.common import deposit_slip as ds
from app.deposit_slip_forms import transfer as tr
from app.deposit_slip_forms.models import DepositSlipForm

pytestmark = [pytest.mark.unit, pytest.mark.cash_disbursements]

#: The spec's example, word for word: the bank-validated Metrobank slip.
SPEC_EXAMPLE = '''{
  "format": "deposit-slip-form",
  "version": 1,
  "exported_at": "2026-12-08T19:30:00+08:00",
  "source": "CAS",
  "forms": [
    {
      "key": "metrobank_mb_i_dep_i",
      "name": "Metrobank Deposit Slip (MB-I-DEP-I)",
      "bank_names": ["METROBANK", "MBTC", "METROPOLITAN"],
      "paper": { "width_mm": 215.2, "height_mm": 104.8 },
      "feed_note": "Feed the slip face up, Metrobank logo first and to the left, against the left guide.",
      "test_printed": true,
      "font_family": "\\"Arial Narrow\\", Arial, sans-serif",
      "date_format": "MM/DD/YYYY",
      "nudge": { "x_mm": -4.58, "y_mm": 3.05, "rotate_deg": -0.93 },
      "fields": {
        "deposit_date":  { "x_mm": 92.0,  "top_mm": 30.2,  "width_mm": 22.0, "align": "left",   "font_pt": 10, "bold": true },
        "account_name":  { "x_mm": 20.0,  "top_mm": 21.93, "width_mm": 95.0, "align": "left",   "font_pt": 10, "bold": true },
        "account_boxes": { "top_mm": 14.93, "box_width_mm": 4.0, "font_pt": 10, "bold": true,
                           "xs_mm": [32.20, 38.25, 44.20, 52.85, 61.40, 67.20, 73.00, 78.80, 84.65, 90.45, 96.20, 102.10, 110.70] },
        "check_bank":    { "x_mm": 118.0, "top_mm": 60.68, "width_mm": 31.9, "align": "center", "font_pt": 10, "bold": true },
        "check_number":  { "x_mm": 149.9, "top_mm": 60.68, "width_mm": 28.9, "align": "center", "font_pt": 10, "bold": true },
        "check_amount":  { "x_mm": 180.5, "top_mm": 60.68, "width_mm": 28.0, "align": "right",  "font_pt": 10, "bold": true },
        "total_amount":  { "x_mm": 180.5, "top_mm": 92.63, "width_mm": 28.0, "align": "right",  "font_pt": 10, "bold": true },
        "total_deposit": { "x_mm": 180.5, "top_mm": 96.78, "width_mm": 28.0, "align": "right",  "font_pt": 10, "bold": true }
      },
      "more_cheque_rows_mm": [],
      "texts": []
    }
  ]
}'''

XS = [32.2, 38.25, 44.2, 52.85, 61.4, 67.2, 73.0, 78.8, 84.65, 90.45, 96.2, 102.1, 110.7]


def _file(**form_changes):
    data = json.loads(SPEC_EXAMPLE)
    data['forms'][0].update(form_changes)
    return json.dumps(data)


class TestReading:

    def test_the_spec_example_reads_in_full(self, db_session):
        (f,) = tr.parse(SPEC_EXAMPLE)
        assert f['key'] == 'metrobank_mb_i_dep_i' and f['name'] == 'Metrobank Deposit Slip (MB-I-DEP-I)'
        assert f['bank_names'] == 'METROBANK,MBTC,METROPOLITAN'
        assert (f['width_mm'], f['height_mm'], f['digit_boxes']) == (215.2, 104.8, 13)
        assert f['fields'] == ['deposit_date', 'account_name', 'account_boxes', 'total_amount', 'total_deposit',
                               'check_bank', 'check_number', 'check_amount']
        assert f['feed_note'].startswith('Feed the slip face up')
        lay = f['layout']
        assert lay['dateFormat'] == 'us' and lay['page']['fontFamily'] == '"Arial Narrow", Arial, sans-serif'
        assert lay['page']['nudge'] == {'x_mm': -4.58, 'y_mm': 3.05, 'rotate_deg': -0.93}
        assert lay['fields']['check_amount'] == {'x_mm': 180.5, 'top_mm': 60.68, 'width_mm': 28.0, 'align': 'right',
                                                 'font_pt': 10.0, 'bold': True, 'hidden': False}
        assert lay['account_boxes']['xs_mm'] == XS and lay['account_boxes']['top_mm'] == 14.93
        assert f['notes'] == []

    @pytest.mark.parametrize('text, message', [
        ('not json', 'This is not a deposit slip form file (it is not JSON).'),
        ('[1, 2]', 'This is not a deposit slip form file.'),
        (json.dumps({'format': 'cheque-layout', 'version': 1, 'forms': []}), 'This is not a deposit slip form file.'),
        (json.dumps({'format': 'deposit-slip-form', 'version': 2, 'forms': []}),
         'This file is version 2; CAS reads version 1. Nothing was imported.'),
        (json.dumps({'format': 'deposit-slip-form', 'version': 1, 'forms': []}), 'The file has no forms in it.'),
    ])
    def test_a_file_that_is_not_ours_is_refused_whole(self, db_session, text, message):
        with pytest.raises(tr.TransferError) as e:
            tr.parse(text)
        assert str(e.value) == message

    def test_one_bad_form_refuses_the_whole_file(self, db_session):
        data = json.loads(SPEC_EXAMPLE)
        good = data['forms'][0]
        data['forms'] = [good, dict(good, key='second', name='')]
        with pytest.raises(tr.TransferError) as e:
            tr.parse(json.dumps(data))
        assert str(e.value) == 'Form 2 in the file has no name. Nothing was imported.'

    def test_two_forms_with_one_key_are_refused(self, db_session):
        data = json.loads(SPEC_EXAMPLE)
        data['forms'] = [data['forms'][0], dict(data['forms'][0], name='Copy')]
        with pytest.raises(tr.TransferError) as e:
            tr.parse(json.dumps(data))
        assert 'metrobank_mb_i_dep_i' in str(e.value) and 'twice' in str(e.value)

    def test_unknown_field_keys_are_skipped_and_named(self, db_session):
        data = json.loads(SPEC_EXAMPLE)
        data['forms'][0]['fields']['teller_stamp'] = {'x_mm': 1, 'top_mm': 1}
        (f,) = tr.parse(json.dumps(data))
        assert 'teller_stamp' not in f['fields'] and 'teller_stamp' not in f['layout']['fields']
        assert 'Skipped a field CAS does not know: teller_stamp.' in f['notes']

    def test_values_outside_the_limits_are_clamped_and_named(self, db_session):
        data = json.loads(SPEC_EXAMPLE)
        form = data['forms'][0]
        form['paper'] = {'width_mm': 300, 'height_mm': 104.8}
        form['nudge'] = {'x_mm': -4.58, 'y_mm': 3.05, 'rotate_deg': 9}
        form['fields']['check_amount']['font_pt'] = 30
        (f,) = tr.parse(json.dumps(data))
        assert f['width_mm'] == 216.0 and f['layout']['page']['nudge']['rotate_deg'] == 3.0
        assert f['layout']['fields']['check_amount']['font_pt'] == 16.0
        assert 'Paper width 300 mm is outside 50 to 216; set to 216.0.' in f['notes']
        assert 'Rotate 9 is outside the limits; set to 3.0.' in f['notes']
        assert 'Amount font 30 pt is outside the limits; set to 16.0.' in f['notes']

    def test_a_font_cas_does_not_offer_falls_back_to_arial_narrow(self, db_session):
        (f,) = tr.parse(_file(font_family='Comic Sans MS'))
        assert f['layout']['page']['fontFamily'] == '"Arial Narrow", Arial, sans-serif'
        assert 'Font "Comic Sans MS" is not offered here; it prints in Arial Narrow.' in f['notes']

    def test_more_than_twenty_boxes_is_refused(self, db_session):
        data = json.loads(SPEC_EXAMPLE)
        data['forms'][0]['fields']['account_boxes']['xs_mm'] = [5.0 + 6 * i for i in range(21)]
        with pytest.raises(tr.TransferError) as e:
            tr.parse(json.dumps(data))
        assert '21 account-number boxes' in str(e.value)

    def test_the_key_is_cleaned_to_thirty_letters(self, db_session):
        (f,) = tr.parse(_file(key='Metrobank Deposit Slip, Ortigas Branch Copy'))
        assert f['key'] == 'metrobank_deposit_slip_ortigas' and len(f['key']) <= 30


class TestWriting:

    def test_a_form_goes_out_as_geometry_only_and_reads_back_the_same(self, db_session):
        (f,) = tr.parse(SPEC_EXAMPLE)
        form = DepositSlipForm(key=f['key'], name=f['name'], bank_names=f['bank_names'], width_mm=f['width_mm'],
                               height_mm=f['height_mm'], fields=','.join(f['fields']), digit_boxes=f['digit_boxes'],
                               feed_note=f['feed_note'], test_printed=True, is_active=True)
        db.session.add(form)
        db.session.commit()
        db.session.add(ds.AppSettings(key=ds._key(form.key), value=json.dumps(f['layout'])))
        db.session.commit()
        out = tr.export([form])
        assert out['format'] == 'deposit-slip-form' and out['version'] == 1 and out['source'] == 'CAS'
        assert out['exported_at'].endswith('+08:00')
        (entry,) = out['forms']
        assert entry == json.loads(SPEC_EXAMPLE)['forms'][0]
        text = json.dumps(out)
        for never in ('created_by', 'updated_by', 'test_printed_by', 'account_number":', 'is_active'):
            assert never not in text
        (again,) = tr.parse(text)
        assert again['layout'] == f['layout']

    def test_the_file_names(self, db_session):
        assert tr.file_name([DepositSlipForm(key='bdo_v062019')]) == 'bdo_v062019.deposit-slip-form.json'
        assert tr.file_name([DepositSlipForm(key='a'), DepositSlipForm(key='b')]) == 'deposit-slip-forms.json'
