"""HS-10: the deposit slip form file (version 1), read and written (SLIP-NEW, approved 8 Dec 2026).

Spec app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, "HS-10: the deposit slip form file
(version 1)". The one format for moving a slip form, with its layout, between CAS books and the separate Deposit
Slip product. It carries geometry only: never account numbers, names, amounts, payees, dates or users.

`parse` reads a whole file or refuses it whole (it never half-imports); every value goes through the same sanitizer
as a layout save, and what it changed is listed. `export` writes one or more forms. `apply` brings one parsed form
in, as a new form or over the form with its key, audited.
"""
import json

from app import db
from app.audit.utils import log_audit
from app.common import deposit_slip as ds
from app.deposit_slip_forms.models import (BOXES_MAX, FIELD_KEYS, HEIGHT_MAX, HEIGHT_MIN, WIDTH_MAX, WIDTH_MIN,
                                           DepositSlipForm, clean_bank_names, make_key)
from app.utils import ph_now

FORMAT = 'deposit-slip-form'
VERSION = 1
MAX_BYTES = 512 * 1024

#: CAS's date format keys and their names in the file.
DATE_NAMES = {'us': 'MM/DD/YYYY', 'mdy_dash': 'MM-DD-YYYY', 'medium': 'Mon DD, YYYY', 'full': 'Month DD, YYYY'}
_DATE_KEYS = {v: k for k, v in DATE_NAMES.items()}

_NUDGE_LIMITS = {'x_mm': ('Move right', ds.NUDGE_MM_MAX), 'y_mm': ('Move down', ds.NUDGE_MM_MAX),
                 'rotate_deg': ('Rotate', ds.ROTATE_MAX_DEG)}
_FIELD_LIMITS = {'x_mm': ('left edge', 0, ds.LETTER_W_MM, 'mm'), 'top_mm': ('top', 0, ds.LETTER_H_MM, 'mm'),
                 'width_mm': ('width', ds.WIDTH_MM_MIN, ds.LETTER_W_MM, 'mm'),
                 'font_pt': ('font', ds.FONT_PT_MIN, ds.FONT_PT_MAX, 'pt')}
_BOX_LIMITS = {'top_mm': ('top', 0, ds.LETTER_H_MM, 'mm'),
               'box_width_mm': ('box width', ds.BOX_WIDTH_MIN, ds.BOX_WIDTH_MAX, 'mm'),
               'font_pt': ('font', ds.FONT_PT_MIN, ds.FONT_PT_MAX, 'pt')}


class TransferError(ValueError):
    """The file is refused whole; the message says why, in words for the user."""


def _real(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if value == value and value not in (float('inf'), float('-inf')) else None


def _outside(raw, lo, hi):
    n = _real(raw)
    return n is not None and not lo <= n <= hi


def _g(n):
    return f'{n:g}'


# ---------------------------------------------------------------------------------------------------- reading
def parse(text):
    """The forms in an HS-10 file, each a dict: key, name, bank_names (comma text), width_mm, height_mm,
    digit_boxes, feed_note, fields (carried keys, FIELD_KEYS order), layout (sanitized v2), notes (what was
    skipped or changed), test_printed_at_source. Raises TransferError for a file that is not taken at all."""
    if isinstance(text, bytes):
        try:
            text = text.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise TransferError('This is not a deposit slip form file (it is not UTF-8 text).')
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise TransferError('This is not a deposit slip form file (it is not JSON).')
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise TransferError('This is not a deposit slip form file.')
    version = data.get('version')
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise TransferError('This is not a deposit slip form file.')
    if version > VERSION:
        raise TransferError(f'This file is version {version}; CAS reads version {VERSION}. Nothing was imported.')
    forms = data.get('forms')
    if not isinstance(forms, list) or not forms:
        raise TransferError('The file has no forms in it.')
    out, keys = [], set()
    for i, raw in enumerate(forms, start=1):
        entry = _read_form(i, raw)
        if entry['key'] in keys:
            raise TransferError(f'The file has the form key {entry["key"]} twice. Nothing was imported.')
        keys.add(entry['key'])
        out.append(entry)
    return out


def _read_form(i, raw):
    if not isinstance(raw, dict):
        raise TransferError(f'Form {i} in the file is not a form. Nothing was imported.')
    name = str(raw.get('name') or '').strip()[:100]
    if not name:
        raise TransferError(f'Form {i} in the file has no name. Nothing was imported.')
    notes = []
    paper = raw.get('paper') if isinstance(raw.get('paper'), dict) else {}
    width, height = _real(paper.get('width_mm')), _real(paper.get('height_mm'))
    if width is None or height is None:
        raise TransferError(f'{name} has no paper size. Nothing was imported.')
    for label, value, lo, hi in (('width', width, WIDTH_MIN, WIDTH_MAX), ('height', height, HEIGHT_MIN, HEIGHT_MAX)):
        if not lo <= value <= hi:
            notes.append(f'Paper {label} {_g(value)} mm is outside {_g(lo)} to {_g(hi)}; set to '
                         f'{round(min(max(value, lo), hi), 2)}.')
    width = round(min(max(width, WIDTH_MIN), WIDTH_MAX), 2)
    height = round(min(max(height, HEIGHT_MIN), HEIGHT_MAX), 2)

    raw_fields = raw.get('fields') if isinstance(raw.get('fields'), dict) else {}
    unknown = sorted(k for k in raw_fields if k not in FIELD_KEYS)
    if unknown:
        notes.append(('Skipped a field CAS does not know: ' if len(unknown) == 1
                      else 'Skipped fields CAS does not know: ') + ', '.join(unknown) + '.')
    carried = [k for k in FIELD_KEYS if k in raw_fields]
    if not carried:
        raise TransferError(f'{name} carries no fields CAS knows. Nothing was imported.')
    boxes_raw = raw_fields.get('account_boxes')
    digit_boxes = 0
    if 'account_boxes' in carried:
        xs = boxes_raw.get('xs_mm') if isinstance(boxes_raw, dict) and isinstance(boxes_raw.get('xs_mm'), list) else []
        digit_boxes = len(xs)
        if digit_boxes > BOXES_MAX:
            raise TransferError(f'{name} has {digit_boxes} account-number boxes; at most {BOXES_MAX}. '
                                'Nothing was imported.')
        if not digit_boxes:
            raise TransferError(f'{name} carries account-number boxes but places none. Nothing was imported.')

    key = make_key(str(raw.get('key') or '') or name, set())
    form = DepositSlipForm(key=key, name=name, width_mm=width, height_mm=height, fields=','.join(carried),
                           digit_boxes=digit_boxes)

    font = raw.get('font_family')
    if font is not None and font not in ds.ALLOWED_FONTS:
        notes.append(f'Font "{font}" is not offered here; it prints in Arial Narrow.')
    date_name = raw.get('date_format')
    date_key = date_name if date_name in DATE_NAMES else _DATE_KEYS.get(date_name)
    if date_name is not None and date_key is None:
        notes.append(f'Date format "{date_name}" is not offered here; it prints as MM/DD/YYYY.')
    nudge = raw.get('nudge') if isinstance(raw.get('nudge'), dict) else {}
    layout = ds.sanitize_layout(form, {
        'dateFormat': date_key or 'us',
        'page': {'fontFamily': font, 'nudge': {k: nudge.get(k, 0) for k in _NUDGE_LIMITS}},
        'fields': {k: v for k, v in raw_fields.items() if k in carried and k != 'account_boxes'},
        'account_boxes': boxes_raw,
        'more_cheque_rows_mm': raw.get('more_cheque_rows_mm'),
        'texts': raw.get('texts'),
    })
    if layout['page']['fontFamily'] not in ds.ALLOWED_FONTS:      # never: the sanitizer falls back
        layout['page']['fontFamily'] = ds.ALLOWED_FONTS[0]
    notes += _clamp_notes(nudge, raw_fields, layout)
    return {
        'key': key, 'name': name,
        'bank_names': clean_bank_names(', '.join(str(b) for b in raw['bank_names'])
                                       if isinstance(raw.get('bank_names'), list) else raw.get('bank_names')),
        'width_mm': width, 'height_mm': height, 'digit_boxes': digit_boxes,
        'feed_note': str(raw.get('feed_note') or '').strip()[:300],
        'fields': carried, 'layout': layout, 'notes': notes,
        'test_printed_at_source': raw.get('test_printed') is True,
    }


def _clamp_notes(nudge, raw_fields, layout):
    """What the sanitizer moved back inside the limits, named."""
    notes = []
    for k, (label, lim) in _NUDGE_LIMITS.items():
        if _outside(nudge.get(k), -lim, lim):
            notes.append(f'{label} {_g(nudge[k])} is outside the limits; set to {layout["page"]["nudge"][k]}.')
    for key, clean in layout['fields'].items():
        raw = raw_fields.get(key) if isinstance(raw_fields.get(key), dict) else {}
        for attr, (what, lo, hi, unit) in _FIELD_LIMITS.items():
            if _outside(raw.get(attr), lo, hi):
                notes.append(f'{ds.FIELD_LABELS[key]} {what} {_g(raw[attr])} {unit} is outside the limits; '
                             f'set to {clean[attr]}.')
    boxes, raw = layout['account_boxes'], raw_fields.get('account_boxes')
    if boxes and isinstance(raw, dict):
        for attr, (what, lo, hi, unit) in _BOX_LIMITS.items():
            if _outside(raw.get(attr), lo, hi):
                notes.append(f'Account-number boxes {what} {_g(raw[attr])} {unit} is outside the limits; '
                             f'set to {boxes[attr]}.')
        for n, x in enumerate(raw.get('xs_mm') or [], start=1):
            if _outside(x, 0, ds.LETTER_W_MM) or _real(x) is None:
                notes.append(f'Box {n} left edge {x} is not a place on the page; set to {boxes["xs_mm"][n - 1]}.')
    return notes


# ---------------------------------------------------------------------------------------------------- writing
def _field_out(f):
    out = {k: f[k] for k in ('x_mm', 'top_mm', 'width_mm', 'align', 'font_pt', 'bold')}
    if f.get('hidden'):
        out['hidden'] = True
    return out


def form_entry(form):
    """One form of the file: its geometry and nothing else."""
    layout = ds.get_layout(form.key)
    fields = {}
    for key in FIELD_KEYS:
        if key == 'account_boxes' and layout['account_boxes']:
            b = layout['account_boxes']
            fields[key] = {'top_mm': b['top_mm'], 'box_width_mm': b['box_width_mm'], 'font_pt': b['font_pt'],
                           'bold': b['bold'], 'xs_mm': list(b['xs_mm'])}
            if b.get('hidden'):
                fields[key]['hidden'] = True
        elif key in layout['fields']:
            fields[key] = _field_out(layout['fields'][key])
    return {
        'key': form.key, 'name': form.name, 'bank_names': form.bank_name_list(),
        'paper': {'width_mm': form.width_mm, 'height_mm': form.height_mm},
        'feed_note': form.feed_note or '', 'test_printed': bool(form.test_printed),
        'font_family': layout['page']['fontFamily'], 'date_format': DATE_NAMES[layout['dateFormat']],
        'nudge': dict(layout['page']['nudge']), 'fields': fields,
        'more_cheque_rows_mm': list(layout['more_cheque_rows_mm']),
        'texts': [dict({'text': t['text']}, **_field_out(t)) for t in layout['texts']],
    }


def export(forms):
    return {'format': FORMAT, 'version': VERSION, 'exported_at': ph_now().isoformat(timespec='seconds'),
            'source': 'CAS', 'forms': [form_entry(f) for f in forms]}


def file_name(forms):
    return f'{forms[0].key}.deposit-slip-form.json' if len(forms) == 1 else 'deposit-slip-forms.json'


# ---------------------------------------------------------------------------------------------------- applying
_SNAP = ['key', 'name', 'bank_names', 'width_mm', 'height_mm', 'fields', 'digit_boxes', 'feed_note',
         'test_printed', 'test_printed_by', 'is_active']


def _snapshot(form):
    snap = {f: getattr(form, f) for f in _SNAP}
    snap['layout'] = ds.AppSettings.get_setting(ds._key(form.key))
    return snap


def apply(entry, how, user):
    """Bring one parsed form in. `how` 'new' adds it (its key, or `_2` ... when that is taken); 'replace' puts
    it over the form with its key, which keeps its key and active state. Either way it arrives not test-printed
    (HS-8: this printer has not checked it). Returns the form."""
    existing = DepositSlipForm.query.filter_by(key=entry['key']).first()
    if how == 'replace' and existing is not None:
        form, old = existing, _snapshot(existing)
    else:
        taken = {k for (k,) in db.session.query(DepositSlipForm.key).all()}
        form = DepositSlipForm(key=make_key(entry['key'], taken), created_by_id=user.id, is_active=True)
        db.session.add(form)
        old = None
    for k in ('name', 'bank_names', 'width_mm', 'height_mm', 'digit_boxes', 'feed_note'):
        setattr(form, k, entry[k])
    form.fields = ','.join(entry['fields'])
    form.test_printed, form.test_printed_by, form.test_printed_at = False, None, None
    form.updated_by_id = user.id
    db.session.flush()
    layout = ds.sanitize_layout(form, entry['layout'])
    ds.AppSettings.set_setting(ds._key(form.key), json.dumps(layout), updated_by=user.username)
    db.session.commit()
    notes = 'Imported from a deposit slip form file' + (f' ({entry["key"]})' if entry['key'] != form.key else '')
    if entry['notes']:
        notes += '; ' + ' '.join(entry['notes'])
    log_audit(module='deposit_slip_form', action='import', record_id=form.id,
              record_identifier=f'{form.key} - {form.name}', old_values=old, new_values=_snapshot(form),
              notes=notes[:1000])
    return form
