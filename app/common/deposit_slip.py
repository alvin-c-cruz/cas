"""Deposit slip print-over: the forms, their layouts, and the values a slip carries.

Owner, 9 Nov 2026: "we will create a deposit slip in CAS ... it will be printed over the deposit
slip, like the check and vouchers"; Epson LQ-310, Edge, Letter, margins None; one slip per
cheque; no X marks. 10 Nov 2026: slips print from a CDV and from a CRV ("CAS-Q1: CRV, CDV,
both"), one layout per bank form set in a designer ("CAS-Q2, yes"), the date blank unless asked
for ("CAS-Q3, yes"); the design was approved as written ("CAS-D, approve as is").
Design: app-docs/superpowers/specs/2026-11-10-deposit-slip-print-design.md (beside the checkout).

SLIP-NEW (owner, 2 Dec 2026: "create a work order for dposit slip creating new layout"; design approved
8 Dec 2026, "SN-OK A": app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md):
- The forms are records (app/deposit_slip_forms), no longer a dict in this file. A full-access user makes a new
  bank's form in the app. The two forms that lived here are seeded under their keys.
- A layout is kept in mm and points, in the shape of the HS-10 form file: each field a box (`x_mm` its left
  edge, `top_mm` the top of its line, `width_mm`, `align` left/center/right, `font_pt` in 0.5 steps from 6 to
  16, `bold`, `hidden`), the account-number boxes (`account_boxes`), free texts, and a whole-print nudge that
  moves and turns (`nudge`: x_mm, y_mm, rotate_deg), applied on paper only, about the slip's top-left. A layout
  saved in px before SLIP-NEW reads as the same geometry (96 px to the inch), with no turn.
"""
import copy
import json
import re

from app.audit.utils import log_audit
from app.deposit_slip_forms.models import FIELD_KEYS, DepositSlipForm
from app.settings import AppSettings

SETTING_PREFIX = 'deposit_slip_layout'

PX_PER_MM = 96 / 25.4
LETTER_W_MM, LETTER_H_MM = 215.9, 279.4
FONT_PT_MIN, FONT_PT_MAX = 6.0, 16.0
WIDTH_MM_MIN = 2.0
NUDGE_MM_MAX = 20.0
ROTATE_MAX_DEG = 3.0
BOX_WIDTH_MIN, BOX_WIDTH_MAX = 2.0, 15.0
BOX_SPACING_MM = 6.0
MAX_TEXTS = 20
ALIGNS = ('left', 'center', 'right')

FONT_GROUPS = [
    ('Deposit slip', ['"Arial Narrow", Arial, sans-serif']),
    ('Dot-matrix friendly', [
        '"Courier New", Courier, monospace',
        'Consolas, "Courier New", monospace',
        '"Lucida Console", Monaco, monospace',
    ]),
    ('Standard', [
        'Arial, sans-serif',
        'Calibri, Candara, "Segoe UI", sans-serif',
        'Tahoma, Geneva, sans-serif',
        'Verdana, Geneva, sans-serif',
        '"Times New Roman", Times, serif',
    ]),
]
ALLOWED_FONTS = [f for _label, fonts in FONT_GROUPS for f in fonts]

DATE_FORMATS = {
    'us':       '%m/%d/%Y',
    'mdy_dash': '%m-%d-%Y',
    'medium':   '%b %d, %Y',
    'full':     '%B %d, %Y',
}

#: The fields placed one by one in a layout; the boxes are `account_boxes`.
LAYOUT_FIELD_KEYS = [k for k in FIELD_KEYS if k != 'account_boxes']
FIELD_LABELS = {
    'deposit_date': 'Date',
    'account_name': 'Account Name',
    'account_number': 'Account Number',
    'account_boxes': 'Account Number boxes',
    'total_amount': 'Total Amount',
    'total_deposit': 'Total Deposit',
    'check_bank': 'Bank/Branch',
    'check_number': 'Check No.',
    'check_amount': 'Amount',
}

# The interim slips' fonts and offset (clients/philgen/forms/deposit-slips, 9 Nov 2026):
# Arial Narrow bold 10 pt, a field's top 0.86 em above its baseline, and the whole print
# raised 1.2 mm after the first test print on the LQ-310. Kept in px, as they were set on 10 Nov,
# and read in mm through the same conversion as any old saved layout.
_FONT_PT = 10
_FONT_PX = int(_FONT_PT * 96 / 72)               # 13
_TOP_ABOVE_BASELINE_MM = 0.86 * _FONT_PT * 25.4 / 72 + 1.2


def _px(mm):
    return int(round(mm * PX_PER_MM))


def _field(x_mm, baseline_mm, width_px, align='left'):
    """A field from the interim slip's measurement: x (or the right edge when right-aligned)
    and the baseline, in mm from the slip's top-left."""
    x = _px(x_mm) - width_px if align == 'right' else _px(x_mm)
    return {'x': x, 'y': _px(baseline_mm - _TOP_ABOVE_BASELINE_MM), 'fontSize': _FONT_PX,
            'bold': True, 'hidden': False, 'width': width_px, 'align': align}


#: The starting layouts of the two forms that lived in code (their Reset default).
_SEED_PX = {
    # Chinabank Check Deposit Slip, BNK-108 (05-24) P/N, about 226 x 97 mm; the stub right of
    # the perforation gets nothing. Positions: the work order's table.
    'chinabank_bnk108': {
        'deposit_date':   _field(11.0, 20.5, 120),
        'account_name':   _field(72.0, 46.0, 260),
        'account_number': _field(11.0, 52.5, 220),
        'total_amount':   _field(11.0, 64.0, 200),
        'check_bank':     _field(13.0, 83.6, 200),
        'check_number':   _field(69.0, 83.6, 140),
        'check_amount':   _field(139.0, 83.6, 113, align='right'),
    },
    # BDO Check Transaction Slip, form V062019, 216.3 x 103.6 mm. Positions:
    # interim/ub_3586838.json. The LQ-310 prints 8in wide, so the amounts are written
    # left-aligned at 187 mm rather than right-aligned at the column border.
    'bdo_v062019': {
        'deposit_date':   _field(192.0, 14.5, 88),
        'account_name':   _field(36.0, 22.0, 360),
        'account_number': _field(36.0, 30.0, 300),
        'total_amount':   _field(187.0, 92.0, 105),
        'check_bank':     _field(132.5, 37.0, 105),
        'check_number':   _field(161.5, 37.0, 95),
        'check_amount':   _field(187.0, 37.0, 105),
    },
}


# ------------------------------------------------------------- the forms
def get_form(key):
    """The form record for `key` (active or retired), or None."""
    if not key or not isinstance(key, str):
        return None
    return DepositSlipForm.query.filter_by(key=key).first()


def _require(key):
    form = get_form(key)
    if form is None:
        raise KeyError(key)
    return form


def active_forms():
    """The active forms, in the order they were made (Chinabank first, as before)."""
    return DepositSlipForm.query.filter_by(is_active=True).order_by(DepositSlipForm.id).all()


def picker_forms(current_key=None):
    """(key, label) for a form picker: the active forms, plus `current_key` marked "(retired)" when it is a
    retired form, so a payee or a voucher that keeps one still shows it."""
    out = [(f.key, f.name) for f in active_forms()]
    current = get_form(current_key)
    if current is not None and not current.is_active:
        out.append((current.key, current.label))
    return out


def _letters(text):
    return re.sub(r'[^A-Z0-9]', '', (text or '').upper())


def form_for_bank(bank_name):
    """The active form of the bank a free-text bank name names, or None (blank, or a bank with no
    form yet). Letters and digits only, upper-cased, matched at the start against each form's
    bank names: 'China Bank', 'CBC / EASTWOOD' and 'Chinabank' are Chinabank; 'BDO Unibank' and
    'Banco de Oro' are BDO (owner, 10 Nov 2026: "VS-3 A"); 'Metrobank - Ortigas' is a form whose
    bank names include METROBANK (SLIP-NEW)."""
    name = _letters(bank_name)
    if not name:
        return None
    for form in active_forms():
        if any(alias and name.startswith(alias) for alias in map(_letters, form.bank_name_list())):
            return form.key
    return None


def _first_key():
    first = DepositSlipForm.query.filter_by(is_active=True).order_by(DepositSlipForm.id).first()
    return first.key if first else None


def default_form_for(bank_name):
    """The form a slip starts on, from the bank of the account deposited into: the first
    active form when the bank is blank or has no form (None when no form is active)."""
    return form_for_bank(bank_name) or _first_key()


def pick_form(chosen, bank_name, payee='vendor'):
    """(form, notice) for a payee's slip (owner, 10 Nov 2026: "VS-1 A, VS-2 A, VS-3 A"). The
    form set on the payee (a vendor or an employee) wins; a blank one (or one that no longer
    exists) follows the bank name. A named bank with no form starts on the first form with a
    notice, never quietly. A retired form set on the payee follows the bank name too, with a
    notice saying so (SLIP-NEW, section 5)."""
    form = get_form(chosen)
    if form is not None and form.is_active:
        return chosen, ''
    retired = (f"The slip form set for this {payee} ({form.name}) is retired; this slip follows the bank name. "
               f"Choose another in {payee} maintenance.") if form is not None else ''
    known = form_for_bank(bank_name)
    if known:
        return known, retired
    if not (bank_name or '').strip():
        return _first_key(), retired
    return _first_key(), retired or (f"No slip form set for this {payee}'s bank ({bank_name.strip()}); "
                                     f"choose one here or in {payee} maintenance.")


def deposit_to_line(bank_name, account_name, account_number):
    """The screen's one-line answer to "which account does this go into?" (owner, 10 Nov 2026:
    "...fill in the deposit slip with account number as well as the receipt's bank, ei. CBC or
    BDO"). Neither form has a receiving-bank box, so the bank is named here, not printed."""
    bank = (bank_name or '').strip() or 'bank not on file'
    name = (account_name or '').strip() or 'name not on file'
    number = (account_number or '').strip() or 'account number not on file'
    return f'Deposit to: {bank} — {name}, {number}'


def box_digits(account_number, boxes):
    """(one digit per box, notice) for the account-number boxes (SN-BOX A, owner 8 Dec 2026): the digits
    of the account number, everything else dropped. When their count differs from the boxes every box
    stays blank and the notice says why: a blank box is written in at the bank, a number shifted by one
    box goes into the wrong account."""
    digits = re.sub(r'[^0-9]', '', account_number or '')
    if not digits:
        return [''] * boxes, ''
    if len(digits) != boxes:
        return [''] * boxes, (f'The account number has {len(digits)} digits; this form has {boxes} boxes. '
                              "Write it by hand or correct the payee's account number.")
    return list(digits), ''


# ------------------------------------------------------------- layouts (mm and points)
def _num(value, lo, hi, fallback, places=2):
    """`value` as a number within lo..hi, to `places` decimals; `fallback` when it is not a number."""
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if n != n or n in (float("inf"), float("-inf")):     # NaN, or 1e999 from a JSON payload
        return fallback
    return round(max(lo, min(hi, n)), places)


def _pt(value, fallback):
    n = _num(value, FONT_PT_MIN, FONT_PT_MAX, None, places=6)
    return fallback if n is None else round(n * 2) / 2


def _px_mm(value):
    try:
        return round(float(value) / PX_PER_MM, 2)
    except (TypeError, ValueError, OverflowError):
        return None


def _from_px(raw):
    """A field or text saved in px (before SLIP-NEW) in mm and points; anything else as it is."""
    if not isinstance(raw, dict) or 'x_mm' in raw or not any(k in raw for k in ('x', 'y', 'width', 'fontSize')):
        return raw
    out = {k: raw[k] for k in ('id', 'text', 'align', 'bold', 'hidden') if k in raw}
    for px_key, mm_key in (('x', 'x_mm'), ('y', 'top_mm'), ('width', 'width_mm')):
        mm = _px_mm(raw.get(px_key)) if px_key in raw else None
        if mm is not None:
            out[mm_key] = mm
    try:
        out['font_pt'] = float(raw['fontSize']) * 0.75
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return out


def _new_field(top_mm):
    return {'x_mm': 5.0, 'top_mm': round(top_mm, 2), 'width_mm': 60.0, 'align': 'left', 'font_pt': 10.0,
            'bold': True, 'hidden': False}


_SEED_MM = {key: {k: _from_px(f) for k, f in fields.items()} for key, fields in _SEED_PX.items()}


def starting_layout(form):
    """A form's Reset default. The two old forms keep their 10 Nov positions; any other field is stacked down
    the slip's left edge, 8 mm apart, and the boxes sit in a row 6 mm apart below them (spec section 3)."""
    seed = _SEED_MM.get(form.key, {})
    fields, stacked = {}, 0
    for key in LAYOUT_FIELD_KEYS:
        if not form.carries(key):
            continue
        if key in seed:
            f = seed[key]
            fields[key] = {'x_mm': f['x_mm'], 'top_mm': f['top_mm'], 'width_mm': f['width_mm'], 'align': f['align'],
                           'font_pt': round(f['font_pt'] * 2) / 2, 'bold': f['bold'], 'hidden': f['hidden']}
        else:
            fields[key] = _new_field(5.0 + 8.0 * stacked)
            stacked += 1
    boxes = None
    if form.carries('account_boxes'):
        boxes = {'top_mm': round(5.0 + 8.0 * stacked, 2), 'box_width_mm': 4.0, 'font_pt': 10.0, 'bold': True,
                 'hidden': False, 'xs_mm': [round(5.0 + BOX_SPACING_MM * i, 2) for i in range(form.digit_boxes)]}
    return {'version': 2, 'dateFormat': 'us',
            'page': {'fontFamily': ALLOWED_FONTS[0], 'nudge': {'x_mm': 0.0, 'y_mm': 0.0, 'rotate_deg': 0.0}},
            'fields': fields, 'account_boxes': boxes, 'more_cheque_rows_mm': [], 'texts': []}


def default_layout(form_key):
    return starting_layout(_require(form_key))


def _clean_field(raw, default):
    raw = raw if isinstance(raw, dict) else {}
    align = raw.get('align', default['align'])
    return {
        'x_mm': _num(raw.get('x_mm', default['x_mm']), 0, LETTER_W_MM, default['x_mm']),
        'top_mm': _num(raw.get('top_mm', default['top_mm']), 0, LETTER_H_MM, default['top_mm']),
        'width_mm': _num(raw.get('width_mm', default['width_mm']), WIDTH_MM_MIN, LETTER_W_MM, default['width_mm']),
        'align': align if align in ALIGNS else default['align'],
        'font_pt': _pt(raw.get('font_pt', default['font_pt']), default['font_pt']),
        'bold': bool(raw.get('bold', default['bold'])),
        'hidden': bool(raw.get('hidden', default['hidden'])),
    }


def _clean_boxes(raw, default, count):
    """The boxes, one left edge each, `count` of them: boxes already placed are kept, and new ones follow the
    last at its spacing (spec section 3, "changing the box count")."""
    raw = raw if isinstance(raw, dict) else {}
    xs = raw.get('xs_mm') if isinstance(raw.get('xs_mm'), list) else default['xs_mm']
    xs = [x for x in (_num(v, 0, LETTER_W_MM, None) for v in xs) if x is not None][:count]
    while len(xs) < count:
        if not xs:
            xs = list(default['xs_mm'][:count])
            continue
        step = round(xs[-1] - xs[-2], 2) if len(xs) >= 2 else BOX_SPACING_MM
        xs.append(round(min(LETTER_W_MM, xs[-1] + (step if step > 0 else BOX_SPACING_MM)), 2))
    return {
        'top_mm': _num(raw.get('top_mm', default['top_mm']), 0, LETTER_H_MM, default['top_mm']),
        'box_width_mm': _num(raw.get('box_width_mm', default['box_width_mm']), BOX_WIDTH_MIN, BOX_WIDTH_MAX,
                             default['box_width_mm']),
        'font_pt': _pt(raw.get('font_pt', default['font_pt']), default['font_pt']),
        'bold': bool(raw.get('bold', default['bold'])),
        'hidden': bool(raw.get('hidden', default['hidden'])),
        'xs_mm': xs,
    }


def _clean_texts(raw):
    """Fixed words printed on every slip (HS-10 `texts`), at most MAX_TEXTS."""
    out = []
    for i, t in enumerate(raw if isinstance(raw, list) else []):
        t = _from_px(t)
        if not isinstance(t, dict) or len(out) >= MAX_TEXTS:
            continue
        text = str(t.get('text') or '').strip()[:100]
        if not text:
            continue
        tid = re.sub(r'[^A-Za-z0-9_-]', '', str(t.get('id') or ''))[:20] or f't{i + 1}'
        out.append(dict({'id': tid, 'text': text},
                        **_clean_field(t, dict(_new_field(5.0), bold=False))))
    return out


def sanitize_layout(form, raw):
    """A full, valid layout for `form` (a record or its key) built from `raw` over the form's starting
    layout. Only the fields the form carries are kept. `raw` may be a layout saved in px."""
    form = form if isinstance(form, DepositSlipForm) else _require(form)
    d = starting_layout(form)
    raw = raw if isinstance(raw, dict) else {}
    page = raw.get('page') if isinstance(raw.get('page'), dict) else {}
    nudge = page.get('nudge') if isinstance(page.get('nudge'), dict) else \
        {'x_mm': page.get('offsetX', 0), 'y_mm': page.get('offsetY', 0), 'rotate_deg': 0}
    font = page.get('fontFamily')
    raw_fields = raw.get('fields') if isinstance(raw.get('fields'), dict) else {}
    rows = raw.get('more_cheque_rows_mm') if isinstance(raw.get('more_cheque_rows_mm'), list) else []
    return {
        'version': 2,
        'dateFormat': raw.get('dateFormat') if raw.get('dateFormat') in DATE_FORMATS else d['dateFormat'],
        'page': {'fontFamily': font if font in ALLOWED_FONTS else d['page']['fontFamily'],
                 'nudge': {'x_mm': _num(nudge.get('x_mm', 0), -NUDGE_MM_MAX, NUDGE_MM_MAX, 0.0),
                           'y_mm': _num(nudge.get('y_mm', 0), -NUDGE_MM_MAX, NUDGE_MM_MAX, 0.0),
                           'rotate_deg': _num(nudge.get('rotate_deg', 0), -ROTATE_MAX_DEG, ROTATE_MAX_DEG, 0.0)}},
        'fields': {k: _clean_field(_from_px(raw_fields.get(k)), d['fields'][k]) for k in d['fields']},
        'account_boxes': (None if d['account_boxes'] is None
                          else _clean_boxes(raw.get('account_boxes'), d['account_boxes'], form.digit_boxes)),
        'more_cheque_rows_mm': [r for r in (_num(v, 0, LETTER_H_MM, None) for v in rows) if r is not None][:9],
        'texts': _clean_texts(raw.get('texts')),
    }


def _key(form_key):
    return f'{SETTING_PREFIX}:{form_key}'


def get_layout(form_key):
    """The form's saved layout, or its starting layout."""
    form = _require(form_key)
    stored = AppSettings.get_setting(_key(form_key))
    if stored:
        try:
            return sanitize_layout(form, json.loads(stored))
        except (ValueError, TypeError):
            pass
    return starting_layout(form)


def _money(value):
    from decimal import Decimal
    return '{:,.2f}'.format(Decimal(str(value or 0)))


def _bank_account_for(gl_account_id):
    from app.bank_accounts.models import BankAccount
    return BankAccount.query.filter_by(account_id=gl_account_id).first() if gl_account_id else None


# The CDV slip's Bank/Branch, kept per GL cash account (owner, 13 Nov 2026: "BB-1 A"; work order
# 2026-11-13-cdv-deposit-slip-bank-branch). A company's cheques name their own bank and branch
# (Philgen: "CBC/Eastwood this is the bank/branch of both our bank account"), which the voucher's
# Bank box ("CHINA BANK") does not, and a value typed on the slip lasts one print. Keyed by the GL
# account, not the branch: one cash account can serve two branches. Works with the Bank Accounts
# module off. Data, not code: each client keeps its own from the slip page.
BANK_SETTING_PREFIX = 'deposit_slip_bank'
BANK_MAX = 100              # the voucher's own Bank column (check_bank, String(100))


def _bank_key(cash_account_id):
    return f'{BANK_SETTING_PREFIX}:{cash_account_id}'


def kept_bank(cash_account_id):
    """The Bank/Branch kept for a cash account's slips, or ''."""
    if not cash_account_id:
        return ''
    return (AppSettings.get_setting(_bank_key(cash_account_id)) or '').strip()


def cash_account_label(cash_account_id):
    """'<code> <name>' of a GL cash account, as the slip page names it."""
    from app import db
    from app.accounts.models import Account
    account = db.session.get(Account, cash_account_id) if cash_account_id else None
    return f'{account.code} {account.name}' if account else 'this cash account'


def keep_bank(cash_account_id, text, username):
    """Keep `text` as the Bank/Branch of every slip on the cash account; blank clears it.
    Trimmed and cut to the voucher's Bank length; audited old -> new. Returns the kept value."""
    from app import db
    clean = ('' if text is None else str(text)).strip()[:BANK_MAX]
    key = _bank_key(cash_account_id)
    row = AppSettings.query.filter_by(key=key).first()
    old = row.value if row else ''
    if clean:
        AppSettings.set_setting(key, clean, updated_by=username)
    elif row:
        db.session.delete(row)
        db.session.commit()
    log_audit(module='cash_disbursements', action='update', record_id=None, record_identifier=key,
              old_values={'bank': old}, new_values={'bank': clean},
              notes=(f'Deposit slip Bank/Branch {"kept" if clean else "cleared"} for '
                     f'{cash_account_label(cash_account_id)}'))
    return clean


def cdv_check_bank(cdv, bank_acct=None, use_saved=True):
    """(Bank/Branch, the line saying where it came from) for a CDV's slip: the value saved on
    this voucher (CVS-1 A), else the value kept for its cash account, else the Bank Accounts
    master's bank name, else the voucher's Bank. `use_saved=False` gives the default the
    voucher's own value is measured against."""
    if use_saved and (cdv.slip_check_bank or '').strip():
        return cdv.slip_check_bank, 'Saved on this voucher.'
    label = cash_account_label(cdv.cash_account_id)
    kept = kept_bank(cdv.cash_account_id)
    if kept:
        return kept, f'Kept for {label}.'
    bank_acct = bank_acct or _bank_account_for(cdv.cash_account_id)
    master = (bank_acct.bank_name or '').strip() if bank_acct else ''
    if master:
        return master, f'From Bank Accounts for {label}.'
    return cdv.check_bank or '', f"From this voucher's Bank. Nothing kept for {label}."


def cdv_payee(cdv):
    """The CDV's payee master row, a Vendor or an Employee, or None. A vendor comes through
    vendor_id, as before employees were added; an employee through payee_id."""
    if cdv.payee_type == 'employee':
        return cdv.payee
    return cdv.vendor if cdv.payee_type == 'vendor' else None


def cdv_values(cdv, use_saved=True):
    """(values, deposit bank) for a CDV's slip: the defaults (cdv_default_values) with what was
    saved on this voucher on top (CVS-1 A). Cheque number and amounts always come from the
    voucher itself."""
    values, deposit_bank = cdv_default_values(cdv)
    if use_saved:
        for key, col in SAVED_FIELDS.items():
            saved = getattr(cdv, col)
            if saved is not None and saved.strip() != '':
                values[key] = saved
    return values, deposit_bank


#: Slip box -> the CDV column that keeps this voucher's own value (CVS-1 A, cdvslip_0001).
SAVED_FIELDS = {'account_name': 'slip_account_name', 'account_number': 'slip_account_number',
                'check_bank': 'slip_check_bank'}
_SAVED_MAX = {'slip_account_name': 200, 'slip_account_number': 50, 'slip_check_bank': 100}


def voucher_saved(cdv):
    return any(getattr(cdv, c) for c in list(SAVED_FIELDS.values()) + ['slip_form'])


def cdv_default_form(cdv):
    """The slip form a CDV opens on when nothing is saved: the payee's own, else its bank's."""
    payee = cdv_payee(cdv)
    _values, deposit_bank = cdv_default_values(cdv)
    return pick_form(payee.deposit_slip_form if payee else None, deposit_bank,
                     payee=cdv.payee_type or 'vendor')


def _slip_audit_values(cdv):
    return {c: getattr(cdv, c) for c in list(SAVED_FIELDS.values()) + ['slip_form']}


def save_on_voucher(cdv, raw, form_key, username):
    """Keep this voucher's slip boxes and form, ONLY where they differ from the defaults (so
    the defaults stay live), and audit it. Nothing is written to any master. Caller commits."""
    old = _slip_audit_values(cdv)
    defaults, _bank = cdv_default_values(cdv)
    defaults['check_bank'] = cdv_check_bank(cdv, use_saved=False)[0]
    raw = raw or {}
    for key, col in SAVED_FIELDS.items():
        value = str(raw.get(key) or '').strip()[:_SAVED_MAX[col]]
        setattr(cdv, col, value if value != (defaults.get(key) or '').strip() else None)
    default_form = cdv_default_form(cdv)[0]
    cdv.slip_form = form_key if (get_form(form_key) is not None and form_key != default_form) else None
    log_audit(module='cash_disbursements', action='save_deposit_slip', record_id=cdv.id,
              record_identifier=cdv.cdv_number, old_values=old, new_values=_slip_audit_values(cdv),
              notes=f'Deposit slip details saved on this voucher by {username}')


def clear_voucher(cdv, username):
    """'Use the defaults': forget everything saved on this voucher. Caller commits."""
    old = _slip_audit_values(cdv)
    for col in list(SAVED_FIELDS.values()) + ['slip_form']:
        setattr(cdv, col, None)
    log_audit(module='cash_disbursements', action='reset_deposit_slip', record_id=cdv.id,
              record_identifier=cdv.cdv_number, old_values=old, new_values=_slip_audit_values(cdv),
              notes=f'Deposit slip back to the defaults, by {username}')


def voucher_deposit_to(cdv):
    """The CDV page's line when this voucher keeps its own slip details, else ''."""
    if not voucher_saved(cdv):
        return ''
    values, _bank = cdv_values(cdv)
    parts = [p for p in (values['account_name'], values['account_number']) if p]
    return ('Deposit slip to ' + ', '.join(parts) + ' (saved on this voucher)') if parts else \
        'Deposit slip details saved on this voucher'


def cdv_default_values(cdv):
    """(values, deposit bank) for Philgen's own cheque deposited into the payee's account.

    The payee's account, from the vendor's or the employee's bank details (employees since
    10 Nov 2026, "EMP-B"): the bank account name, else a vendor's cheque payee name, else the
    payee; the bank account number, or blank to be typed (Resaida on V151 PETTY CASH has
    none). The cheque's bank: cdv_check_bank (the value kept for the CDV's cash account, else
    the Bank Accounts master's bank name, else the CDV's cheque bank).
    """
    payee = cdv_payee(cdv)
    name = ((payee.bank_account_name or '').strip()
            or ((payee.check_payee_name or '').strip() if cdv.payee_type == 'vendor' else '')) if payee else ''
    bank_acct = _bank_account_for(cdv.cash_account_id)
    amount = _money(cdv.total_amount)
    values = {
        'deposit_date': '',
        'account_name': name or cdv.vendor_name or '',
        'account_number': ((payee.bank_account_number or '').strip() if payee else ''),
        'total_amount': amount,
        'total_deposit': amount,
        'check_bank': cdv_check_bank(cdv, bank_acct, use_saved=False)[0],
        'check_number': (cdv.check_number or '').strip(),
        'check_amount': amount,
    }
    return values, ((payee.bank_name or '') if payee else '')


def crv_values(crv):
    """(values, deposit bank) for a customer's cheque deposited into the company's account.

    The account: the company name, and the Bank Accounts master's number for the CRV's
    cash account (blank to be typed when the master has none: Philgen's was empty on
    9 Nov 2026). The cheque: the CRV's cheque bank and number.
    """
    bank_acct = _bank_account_for(crv.cash_account_id)
    amount = _money(crv.total_amount)
    values = {
        'deposit_date': '',
        'account_name': AppSettings.get_setting('company_name', '') or '',
        'account_number': ((bank_acct.account_number or '').strip() if bank_acct else ''),
        'total_amount': amount,
        'total_deposit': amount,
        'check_bank': crv.check_bank or '',
        'check_number': (crv.check_number or '').strip(),
        'check_amount': amount,
    }
    return values, (bank_acct.bank_name if bank_acct else '')


def render_slip(title, form_key, values, form_url, save_url, notice='', deposit_to='', bank_keep=None,
                voucher_save=None):
    """The slip page: the values at the form's layout positions, editable before printing;
    for full-access users it doubles as the layout designer, as the cheque page does.
    `bank_keep` (a CDV slip only: {'source', 'account', 'url'}) adds the line under Bank/Branch
    saying where it came from and, for full access, the Keep button. `voucher_save` (a CDV slip:
    {'save_url', 'reset_url', 'saved'}) adds "Save on this voucher" / "Use the defaults" (CVS-1 A).
    SLIP-NEW: the slip is drawn at the form's size; the account-number boxes take the digits (SN-BOX A);
    the page says when the form has no Date box (HS-7), when it was never test-printed (HS-8), and how to
    feed it (HS-9)."""
    from datetime import date
    from flask import render_template
    from flask_login import current_user
    from app.utils import ph_now
    form = _require(form_key)
    layout = get_layout(form_key)
    boxes = layout['account_boxes']
    digits, box_notice = box_digits(values.get('account_number'), len(boxes['xs_mm'])) if boxes else ([], '')
    words = amount_words(values.get('check_amount'))
    return render_template(
        'deposit_slip_print.html', title=title, form_key=form_key, form=form, forms=picker_forms(form_key),
        layout=layout, values=values, digits=digits, box_notice=box_notice, words=words, field_labels=FIELD_LABELS,
        font_groups=FONT_GROUPS, date_formats=DATE_FORMATS,
        date_labels={k: date(2026, 6, 17).strftime(v) for k, v in DATE_FORMATS.items()},
        today=ph_now().date(), form_url=form_url, save_url=save_url, notice=notice, deposit_to=deposit_to,
        bank_keep=bank_keep, voucher_save=voucher_save, can_edit_layout=current_user.has_full_access)


def amount_words(amount_text):
    """HS-11: the cheque's amount in words, shown on the slip page (never printed) to check against the cheque;
    '' when the amount is not a positive number."""
    from decimal import Decimal, InvalidOperation
    from app.common.amount_to_words import amount_to_words
    try:
        return amount_to_words(Decimal(str(amount_text or '').replace(',', '').strip()))
    except (InvalidOperation, TypeError, ValueError):
        return ''


def save_layout(form_key, raw, username):
    """Sanitize, persist, audit, and return the clean layout."""
    form = _require(form_key)
    clean = sanitize_layout(form, raw)
    old = AppSettings.get_setting(_key(form_key))
    AppSettings.set_setting(_key(form_key), json.dumps(clean), updated_by=username)
    log_audit(module='cash_disbursements', action='update', record_id=None,
              record_identifier=_key(form_key),
              old_values={'layout': old}, new_values={'layout': json.dumps(clean)},
              notes=f'Deposit slip layout updated ({form.name})')
    return clean
