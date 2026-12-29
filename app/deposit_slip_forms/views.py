"""The Deposit Slip Forms screen (SLIP-NEW), full access only.

Owner, 2 Dec 2026: "create a work order for dposit slip creating new layout"; design approved 8 Dec 2026
("SN-OK A"): app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, section 3. A full-access
user makes a bank's slip form here (name, bank names, size, the fields it carries, its account-number boxes),
then lays it out on the slip page. A form that has been used is deactivated, never deleted. Every change is
audited, module `deposit_slip_form`.
"""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import db
from app.audit.utils import log_audit, log_create, log_delete, log_update
from app.deposit_slip_forms.models import (BOXES_MAX, FIELD_KEYS, HEIGHT_MAX, HEIGHT_MIN, WIDTH_MAX, WIDTH_MIN,
                                           DepositSlipForm, clean_bank_names, make_key)
from app.utils import ph_now
from app.utils.authz import full_access_required

deposit_slip_forms_bp = Blueprint('deposit_slip_forms', __name__, template_folder='templates',
                                  url_prefix='/deposit-slip-forms')

MODULE = 'deposit_slip_form'
AUDIT_FIELDS = ['key', 'name', 'bank_names', 'width_mm', 'height_mm', 'fields', 'digit_boxes', 'feed_note',
                'test_printed', 'test_printed_by', 'is_active']


def _snapshot(form):
    return {f: getattr(form, f) for f in AUDIT_FIELDS}


def _ident(form):
    return f'{form.key} - {form.name}'


def _number(raw, cast=float):
    try:
        value = cast(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value == value and value not in (float('inf'), float('-inf')) else None


def _read(source):
    """(entries, errors) from the posted form."""
    entries = {
        'name': (source.get('name') or '').strip()[:100],
        'bank_names': clean_bank_names(source.get('bank_names')),
        'width_mm': _number(source.get('width_mm')),
        'height_mm': _number(source.get('height_mm')),
        'digit_boxes': _number(source.get('digit_boxes') or '0', int),
        'feed_note': (source.get('feed_note') or '').strip()[:300],
        'fields': [k for k in FIELD_KEYS if k in source.getlist('fields')],
    }
    errors = []
    if not entries['name']:
        errors.append('Name is required.')
    if entries['width_mm'] is None or not WIDTH_MIN <= entries['width_mm'] <= WIDTH_MAX:
        errors.append('Width must be 50 to 216 mm.')
    if entries['height_mm'] is None or not HEIGHT_MIN <= entries['height_mm'] <= HEIGHT_MAX:
        errors.append('Height must be 30 to 279.4 mm.')
    if entries['digit_boxes'] is None or not 0 <= entries['digit_boxes'] <= BOXES_MAX:
        errors.append('Boxes must be 0 to 20.')
    if not entries['fields']:
        errors.append('Tick at least one field.')
    elif 'account_boxes' in entries['fields'] and not entries['digit_boxes']:
        errors.append('Set how many account-number boxes the form has.')
    if not errors:
        entries['width_mm'] = round(entries['width_mm'], 2)
        entries['height_mm'] = round(entries['height_mm'], 2)
    return entries, errors


def _apply(form, entries):
    for k in ('name', 'bank_names', 'width_mm', 'height_mm', 'digit_boxes', 'feed_note'):
        setattr(form, k, entries[k])
    form.fields = ','.join(entries['fields'])
    form.updated_by_id = current_user.id


def usage(key):
    """How a form is used: vouchers that saved it, payees set to it, and slips printed on it."""
    from app.audit.models import AuditLog
    from app.cash_disbursements.models import CashDisbursementVoucher
    from app.employees.models import Employee
    from app.vendors.models import Vendor
    vouchers = CashDisbursementVoucher.query.filter_by(slip_form=key).count()
    payees = (Vendor.query.filter_by(deposit_slip_form=key).count()
              + Employee.query.filter_by(deposit_slip_form=key).count())
    prints = AuditLog.query.filter(AuditLog.action == 'print_deposit_slip',
                                   AuditLog.notes.like(f'% / {key}')).count()
    return {'vouchers': vouchers, 'payees': payees, 'prints': prints}


def _used_text(u):
    parts = []
    for n, one, many in ((u['vouchers'], 'voucher', 'vouchers'), (u['payees'], 'payee', 'payees'),
                         (u['prints'], 'print', 'prints')):
        if n:
            parts.append(f'{n} {one if n == 1 else many}')
    return ', '.join(parts) or 'not used'


@deposit_slip_forms_bp.route('/')
@login_required
@full_access_required
def list_forms():
    forms = DepositSlipForm.query.order_by(DepositSlipForm.id).all()
    rows = [(f, usage(f.key)) for f in forms]
    return render_template('deposit_slip_forms/list.html', rows=[(f, u, _used_text(u)) for f, u in rows])


def _render_form(form, entries, errors):
    return render_template('deposit_slip_forms/form.html', form=form, entries=entries, errors=errors,
                           field_keys=FIELD_KEYS, field_labels=_labels())


def _labels():
    from app.common.deposit_slip import FIELD_LABELS
    return FIELD_LABELS


@deposit_slip_forms_bp.route('/create', methods=['GET', 'POST'])
@login_required
@full_access_required
def create():
    if request.method == 'GET':
        return _render_form(None, {'name': '', 'bank_names': '', 'width_mm': '', 'height_mm': '',
                                   'digit_boxes': 0, 'feed_note': '', 'fields': []}, [])
    entries, errors = _read(request.form)
    if errors:
        return _render_form(None, entries, errors)
    taken = {k for (k,) in db.session.query(DepositSlipForm.key).all()}
    form = DepositSlipForm(key=make_key(entries['name'], taken), created_by_id=current_user.id,
                           test_printed=False, is_active=True)
    _apply(form, entries)
    db.session.add(form)
    db.session.commit()
    log_create(module=MODULE, record_id=form.id, record_identifier=_ident(form), new_values=_snapshot(form))
    flash(f'Deposit slip form "{form.name}" created. Lay it out on a slip page: choose it in the form picker '
          'and press Edit Layout.', 'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))


@deposit_slip_forms_bp.route('/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@full_access_required
def edit(id):
    form = db.get_or_404(DepositSlipForm, id)
    if request.method == 'GET':
        return _render_form(form, {'name': form.name, 'bank_names': ', '.join(form.bank_name_list()),
                                   'width_mm': form.width_mm, 'height_mm': form.height_mm,
                                   'digit_boxes': form.digit_boxes, 'feed_note': form.feed_note or '',
                                   'fields': form.field_list()}, [])
    entries, errors = _read(request.form)
    if errors:
        return _render_form(form, entries, errors)
    old = _snapshot(form)
    _apply(form, entries)
    db.session.commit()
    log_update(module=MODULE, record_id=form.id, record_identifier=_ident(form), old_values=old,
               new_values=_snapshot(form))
    flash(f'Deposit slip form "{form.name}" updated.', 'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))


@deposit_slip_forms_bp.route('/<int:id>/active', methods=['POST'])
@login_required
@full_access_required
def toggle_active(id):
    form = db.get_or_404(DepositSlipForm, id)
    old = _snapshot(form)
    form.is_active = not form.is_active
    form.updated_by_id = current_user.id
    db.session.commit()
    log_audit(module=MODULE, action='reactivate' if form.is_active else 'deactivate', record_id=form.id,
              record_identifier=_ident(form), old_values=old, new_values=_snapshot(form))
    flash(f'"{form.name}" is {"active again" if form.is_active else "deactivated"}.', 'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))


@deposit_slip_forms_bp.route('/<int:id>/delete', methods=['POST'])
@login_required
@full_access_required
def delete(id):
    form = db.get_or_404(DepositSlipForm, id)
    u = usage(form.key)
    if any(u.values()):
        flash(f'"{form.name}" has been used, so it can only be deactivated ({_used_text(u)}).', 'error')
        return redirect(url_for('deposit_slip_forms.list_forms'))
    old, ident, fid = _snapshot(form), _ident(form), form.id
    from app.settings import AppSettings
    layout = AppSettings.query.filter_by(key=f'deposit_slip_layout:{form.key}').first()
    if layout is not None:
        old['layout'] = layout.value
        db.session.delete(layout)
    db.session.delete(form)
    db.session.commit()
    log_delete(module=MODULE, record_id=fid, record_identifier=ident, old_values=old)
    flash(f'Deposit slip form "{old["name"]}" deleted.', 'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))


@deposit_slip_forms_bp.route('/<int:id>/test-printed', methods=['POST'])
@login_required
@full_access_required
def toggle_test_printed(id):
    """HS-8: marks the form checked on a real slip (who and when), or clears the mark."""
    form = db.get_or_404(DepositSlipForm, id)
    old = _snapshot(form)
    form.test_printed = not form.test_printed
    form.test_printed_by = current_user.username if form.test_printed else None
    form.test_printed_at = ph_now() if form.test_printed else None
    form.updated_by_id = current_user.id
    db.session.commit()
    log_audit(module=MODULE, action='mark_test_printed' if form.test_printed else 'clear_test_printed',
              record_id=form.id, record_identifier=_ident(form), old_values=old, new_values=_snapshot(form))
    flash(f'"{form.name}" is {"marked test-printed" if form.test_printed else "no longer marked test-printed"}.',
          'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))


# ---------------------------------------------------------------------------------------------------- HS-10
def _download(forms, identifier, record_id=None):
    import json as _json
    from flask import Response
    from app.deposit_slip_forms import transfer
    data = transfer.export(forms)
    name = transfer.file_name(forms)
    log_audit(module=MODULE, action='export', record_id=record_id, record_identifier=identifier,
              notes=f'{name}: ' + ', '.join(f.key for f in forms))
    return Response(_json.dumps(data, indent=2, ensure_ascii=False), mimetype='application/json',
                    headers={'Content-Disposition': f'attachment; filename="{name}"'})


@deposit_slip_forms_bp.route('/<int:id>/export')
@login_required
@full_access_required
def export_one(id):
    """HS-10: one form with its layout, as a file (geometry only)."""
    form = db.get_or_404(DepositSlipForm, id)
    return _download([form], _ident(form), record_id=form.id)


@deposit_slip_forms_bp.route('/export')
@login_required
@full_access_required
def export_all():
    """HS-10: every active form in one file."""
    forms = DepositSlipForm.query.filter_by(is_active=True).order_by(DepositSlipForm.id).all()
    if not forms:
        flash('No form is active, so there is nothing to export.', 'error')
        return redirect(url_for('deposit_slip_forms.list_forms'))
    return _download(forms, 'all active forms')


def _preview(entries, payload):
    taken = {f.key: f for f in DepositSlipForm.query.filter(
        DepositSlipForm.key.in_([e['key'] for e in entries])).all()}
    return render_template('deposit_slip_forms/import.html', entries=entries, payload=payload, taken=taken)


@deposit_slip_forms_bp.route('/import', methods=['GET', 'POST'])
@login_required
@full_access_required
def import_forms():
    """HS-10: read a deposit slip form file, show what it holds, and bring in the forms ticked. The file is never
    stored: its text rides in the confirm form and is read again, whole, on confirm."""
    from app.deposit_slip_forms import transfer
    if request.method == 'GET':
        return render_template('deposit_slip_forms/import.html', entries=None, payload='', taken={})
    if request.form.get('step') == 'apply':
        payload = request.form.get('payload') or ''
    else:
        upload = request.files.get('file')
        payload = upload.read(transfer.MAX_BYTES + 1) if upload and upload.filename else \
            (request.form.get('text') or '').encode('utf-8')
        if len(payload) > transfer.MAX_BYTES:
            flash('The file is larger than 512 KB; a deposit slip form file is a few KB. Nothing was imported.',
                  'error')
            return redirect(url_for('deposit_slip_forms.import_forms'))
    try:
        entries = transfer.parse(payload)
    except transfer.TransferError as e:
        flash(str(e), 'error')
        return redirect(url_for('deposit_slip_forms.import_forms'))
    if isinstance(payload, bytes):
        payload = payload.decode('utf-8-sig')
    if request.form.get('step') != 'apply':
        return _preview(entries, payload)
    picked = [(e, request.form.get(f'how_{i}', 'new')) for i, e in enumerate(entries)
              if request.form.get(f'take_{i}')]
    if not picked:
        flash('Nothing was imported: no form was ticked.', 'error')
        return _preview(entries, payload)
    done = [transfer.apply(e, how if how in ('new', 'replace') else 'new', current_user) for e, how in picked]
    flash('Imported: ' + ', '.join(f'{f.name} ({f.key})' for f in done) + '. Test-print each before use.', 'success')
    return redirect(url_for('deposit_slip_forms.list_forms'))
