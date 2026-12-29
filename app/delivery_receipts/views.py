"""Delivery Receipt views -- deliveries against a confirmed Sales Order. Operational only."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import (Blueprint, render_template, redirect, url_for, flash, request, session,
                   abort, jsonify)
from flask_login import login_required, current_user

from app import db
from app.delivery_receipts.models import (
    DeliveryReceipt, DeliveryReceiptItem, so_line_open_qty, generate_dr_number, last_dr_number)
from app.delivery_receipts.forms import DeliveryReceiptForm
from app.delivery_receipts.preprinted_layout import (
    get_layout, save_layout, FONT_GROUPS, COLUMN_LABELS, PAPER_SIZES, PAPER_LABELS,
    DATE_FORMATS, FIELD_LABELS, TEXT_KEYS, MULTILINE_FIELD_KEYS, cap_note_lines)
from app.sales_orders.models import SalesOrder, SalesOrderItem, copy_salesperson
from app.customers.models import Customer
from app.audit.utils import log_audit, log_create, log_update, model_to_dict
from app.utils import ph_now
from app.utils.concurrency import claim_version, conflict_message, submitted_version
from app.utils.branch_scope import require_same_branch

delivery_receipts_bp = Blueprint('delivery_receipts', __name__, template_folder='templates')

VALID_DR_STATUSES = {'draft', 'approved', 'delivered', 'billed', 'cancelled'}


# -- gates ---------------------------------------------------------------------

def _dr_role_gate():
    if current_user.role not in ['staff', 'accountant', 'admin', 'chief_accountant']:
        flash('You do not have permission to manage Delivery Receipts.', 'error')
        return redirect(url_for('delivery_receipts.list'))
    return None


def _approve_role_gate():
    # TODO(Approver role): swap this interim gate for the dedicated Approver role when it ships.
    # has_full_access == admin or chief_accountant.
    if not (current_user.has_full_access or current_user.role == 'accountant'):
        flash('Only an approver (accountant/admin) can approve Delivery Receipts.', 'error')
        return False
    return True


# -- form context --------------------------------------------------------------

def _eligible_sales_orders(branch_id):
    """Confirmed SOs in this branch that still have at least one line with open qty."""
    sos = (SalesOrder.query.filter_by(branch_id=branch_id, status='confirmed')
           .order_by(SalesOrder.order_date.desc(), SalesOrder.id.desc()).all())
    return [so for so in sos if any(so_line_open_qty(li) > 0 for li in so.line_items)]


def _salesperson_choices(branch_id):
    from app.sales_orders.views import _salesperson_choices as so_choices
    return so_choices(branch_id)


def _so_lines_payload(eligible, exclude_dr_id=None):
    """{so_id: [line dicts]} for the create/edit form's open-qty grid."""
    payload = {}
    for so in eligible:
        rows = []
        for li in so.line_items:
            open_qty = so_line_open_qty(li, exclude_dr_id=exclude_dr_id)
            ordered = Decimal(str(li.quantity or 0))
            rows.append({
                'sales_order_item_id': li.id,
                'line_number': li.line_number,
                'product_code': li.product.code if li.product else '',
                'product_name': li.product.name if li.product else '',
                'uom': (li.unit_of_measure.code if li.unit_of_measure else (li.uom_text or '')),
                'ordered': float(ordered),
                'delivered': float(ordered - open_qty),
                'open': float(open_qty),
            })
        payload[so.id] = rows
    return payload


def _existing_lines(dr):
    """{sales_order_item_id: delivered_qty} so the edit form pre-fills its grid."""
    if not dr:
        return {}
    return {li.sales_order_item_id: float(li.delivered_quantity) for li in dr.line_items}


def _submitted_existing_lines():
    """The same shape as _existing_lines(), rebuilt from the POSTed hidden JSON.

    On a bounced edit the grid must show what the encoder typed, not what the
    database holds -- otherwise a conflict banner claims their work is preserved
    while silently redisplaying someone else's quantities.
    """
    try:
        items = json.loads(request.form.get('lines', '[]') or '[]')
    except (ValueError, TypeError):
        return {}
    out = {}
    for d in items:
        soi_id = d.get('sales_order_item_id')
        if not soi_id:
            continue
        try:
            out[int(soi_id)] = float(d.get('delivered_quantity') or 0)
        except (TypeError, ValueError):
            continue
    return out


def _submitted_direct_lines():
    """The lines typed for a delivery without a sales order, rebuilt from the POSTed JSON, in the
    shape _direct_ctx() gives a saved one's: what _submitted_existing_lines() is to an order's
    quantities."""
    def whole(value):
        try:
            return int(value) if value not in (None, '') else None
        except (TypeError, ValueError):
            return None
    try:
        items = json.loads(request.form.get('direct_lines', '[]') or '[]')
    except (ValueError, TypeError):
        return []
    out = []
    for d in items if isinstance(items, type([])) else []:      # `list` in this module is the list VIEW
        if not isinstance(d, dict):
            continue
        try:
            qty = float(d.get('delivered_quantity') or 0)
        except (TypeError, ValueError):
            qty = 0.0
        out.append({'product_id': whole(d.get('product_id')), 'uom_id': whole(d.get('uom_id')),
                    'delivered_quantity': qty})
    return out


SO_REQUIRED = 'Select the sales order to deliver against, or choose "Deliver without a sales order".'


def _posted_po(default=None):
    """B2 A: the Customer PO as sent, trimmed; a blank one is none. A page opened before the box existed sends no
    Customer PO at all: then `default` stands (the order's PO on a new DR, the DR's own on an edit)."""
    if 'customer_po_number' not in request.form:
        return default
    return (request.form.get('customer_po_number') or '').strip() or None


def _order_po(so):
    return ((so.customer_po_number or '').strip() or None) if so else None


def _order_label(so):
    """How an order reads in the form's order picker. Its customer is already chosen by then."""
    label = f"{so.so_number} · {so.order_date.strftime('%b %d, %Y')}"
    return f'{label} · PO {so.customer_po_number}' if so.customer_po_number else label


def _form_customers(eligible, dr):
    """The customers the form offers, read "CODE - Name" and ordered by name as on the Sales
    Invoice form: the active ones, and any whose order is still open (a customer made inactive
    since must not strand its order). A saved DR offers only its own."""
    if dr is not None:
        own = db.session.get(Customer, dr.customer_id)
        return [{'id': dr.customer_id, 'name': f'{own.code} - {own.name}' if own else dr.customer_name}]
    with_open_order = {so.customer_id for so in eligible}
    customers = Customer.query.filter(db.or_(Customer.is_active.is_(True),
                                             Customer.id.in_(with_open_order))).order_by(Customer.name).all()
    return [{'id': c.id, 'name': f'{c.code} - {c.name}'} for c in customers]


def _chosen(dr, form, eligible):
    """What the page opens on: the customer, the way (against a sales order, or without one) and
    the order. A saved DR keeps what it was made with ('locked'). A new one starts empty, or on
    the order named by ?so=, or -- after a refused save -- on what the user had chosen."""
    if dr is not None:
        return {'customer_id': dr.customer_id, 'source': 'so' if dr.sales_order_id else 'none',
                'sales_order_id': dr.sales_order_id, 'locked': True}
    by_id = {so.id: so for so in eligible}
    if request.method == 'POST':
        order = by_id.get(form.sales_order_id.data or 0)
        source = request.form.get('dr_source')
        if source not in ('so', 'none'):
            source = 'so' if order else 'none'
        customer_id = form.customer_id.data or (order.customer_id if order else None)
        if order and order.customer_id != customer_id:
            order = None                                # another customer's order is not this one's to pick
        return {'customer_id': customer_id, 'source': source if customer_id else '',
                'sales_order_id': order.id if (order and source == 'so') else None, 'locked': False}
    order = by_id.get(request.args.get('so', type=int) or 0)
    if order:
        return {'customer_id': order.customer_id, 'source': 'so', 'sales_order_id': order.id, 'locked': False}
    return {'customer_id': None, 'source': '', 'sales_order_id': None, 'locked': False}


def _render_form(dr, form, eligible):
    """The create / edit page (BUG-10 A: it follows the Sales Invoice form -- the customer first,
    then with or without a sales order). On a refused save it carries back what the user chose
    and typed, not what the database holds."""
    posted = request.method == 'POST'
    orders = ([dr.sales_order] if dr.sales_order else []) if dr is not None else eligible
    chosen = _chosen(dr, form, eligible)
    customers = _form_customers(eligible, dr)
    if chosen['customer_id'] not in {c['id'] for c in customers}:
        # A customer the page does not offer (made inactive meanwhile) is not given back as chosen.
        chosen = {'customer_id': None, 'source': '', 'sales_order_id': None, 'locked': False}
    direct = _direct_ctx(dr)
    if posted:
        direct['direct_existing'] = _submitted_direct_lines()
    # B5-W A: a new DR's number is compared with the last one while it is typed (a saved DR's own is older anyway).
    direct['last_dr_number'] = last_dr_number(session.get('selected_branch_id')) if dr is None else None
    return render_template(
        'delivery_receipts/form.html', form=form, dr=dr, customers=customers, selected=chosen,
        selected_customer_name=next((c['name'] for c in customers if c['id'] == chosen['customer_id']), ''),
        orders=[{'id': so.id, 'customer_id': so.customer_id, 'label': _order_label(so), 'po': _order_po(so) or ''}
                for so in orders],
        so_lines=_so_lines_payload(orders, exclude_dr_id=dr.id if dr is not None else None),
        existing=_submitted_existing_lines() if posted else _existing_lines(dr), **direct)


from app.products.packing import line_packing  # noqa: E402


def _parse_dr_lines(dr, lines_json):
    """Attach DR lines from the hidden JSON: [{sales_order_item_id, delivered_quantity}]."""
    items = json.loads(lines_json) if lines_json else []
    kept = 0
    for d in items:
        try:
            qty = Decimal(str(d.get('delivered_quantity')))
        except (InvalidOperation, TypeError):
            qty = Decimal('0')
        soi_id = d.get('sales_order_item_id')
        if not soi_id or qty <= 0:
            continue
        kept += 1
        soi = db.session.get(SalesOrderItem, int(soi_id))
        if soi is None or soi.sales_order_id != dr.sales_order_id:
            raise ValueError('A line does not belong to this sales order.')
        line = DeliveryReceiptItem(
            line_number=kept, sales_order_item_id=int(soi_id),
            product_id=soi.product_id,
            delivered_quantity=qty)
        # PK-2 A: the packing line is worked out now, when the line is saved, and kept.
        line.packing_line = line_packing(line)
        dr.line_items.append(line)
    if kept == 0:
        raise ValueError('Add at least one delivered line.')


def _parse_direct_lines(dr, lines_json):
    """DR-NOSO (owner, 17 Nov 2026): attach lines entered directly, with no sales order --
    [{product_id, uom_id, delivered_quantity}]. Each needs an active product and a quantity
    above zero; the unit defaults to the product's."""
    from app.products.models import Product
    items = json.loads(lines_json) if lines_json else []
    kept = 0
    for d in items:
        try:
            qty = Decimal(str(d.get('delivered_quantity')))
        except (InvalidOperation, TypeError):
            qty = Decimal('0')
        pid = d.get('product_id')
        if not pid or qty <= 0:
            continue
        product = db.session.get(Product, int(pid))
        if product is None or not product.is_active:
            raise ValueError('A line names a product that is not active.')
        uom_id = d.get('uom_id')
        kept += 1
        line = DeliveryReceiptItem(
            line_number=kept, sales_order_item_id=None, product_id=product.id,
            own_unit_of_measure_id=int(uom_id) if uom_id else product.default_unit_of_measure_id,
            delivered_quantity=qty)
        # PK-2 A: the packing line is worked out now, when the line is saved, and kept.
        line.packing_line = line_packing(line)
        dr.line_items.append(line)
    if kept == 0:
        raise ValueError('Add at least one delivered line.')


def _direct_ctx(dr):
    """What the form needs for a DR with no sales order: customers, products, units, and a
    saved DR's own direct lines."""
    from app.products.models import Product
    from app.units_of_measure.models import UnitOfMeasure
    products = Product.query.filter_by(is_active=True).order_by(Product.name).all()
    units = UnitOfMeasure.query.filter_by(is_active=True).order_by(UnitOfMeasure.code).all()
    existing = [] if (dr is None or dr.sales_order_id) else [
        {'product_id': li.product_id, 'uom_id': li.own_unit_of_measure_id,
         'delivered_quantity': float(li.delivered_quantity or 0)} for li in dr.line_items]
    return {'direct_products': [{'id': p.id, 'name': p.name, 'uom_id': p.default_unit_of_measure_id}
                                for p in products],
            'direct_units': [{'id': u.id, 'code': u.code} for u in units],
            'direct_existing': existing}


def _dr_or_404(id):
    dr = db.get_or_404(DeliveryReceipt, id)
    require_same_branch(dr)
    return dr


# -- routes --------------------------------------------------------------------

@delivery_receipts_bp.route('/delivery-receipts')
@login_required
def list():
    branch_id = session.get('selected_branch_id')
    page = request.args.get('page', 1, type=int)

    query = DeliveryReceipt.query.filter_by(branch_id=branch_id)

    status_filter = request.args.get('status', 'all')
    if status_filter in VALID_DR_STATUSES:
        query = query.filter_by(status=status_filter)

    customer_filter = request.args.get('customer_id', 'all')
    if customer_filter != 'all':
        try:
            query = query.filter_by(customer_id=int(customer_filter))
        except ValueError:
            pass

    q_text = request.args.get('q', '').strip()
    if q_text:
        like = f'%{q_text}%'
        query = query.filter(
            db.or_(DeliveryReceipt.dr_number.ilike(like),
                   DeliveryReceipt.customer_name.ilike(like))
        )

    year = ph_now().year
    date_from = request.args.get('date_from', f'{year}-01-01')
    if date_from:
        try:
            query = query.filter(DeliveryReceipt.delivery_date >= date.fromisoformat(date_from))
        except ValueError:
            pass

    date_to = request.args.get('date_to', f'{year}-12-31')
    if date_to:
        try:
            query = query.filter(DeliveryReceipt.delivery_date <= date.fromisoformat(date_to))
        except ValueError:
            pass

    query = query.order_by(DeliveryReceipt.delivery_date.desc(), DeliveryReceipt.id.desc())
    pagination = query.paginate(page=page, per_page=50, error_out=False)
    customers = Customer.query.filter_by(is_active=True).order_by(Customer.name).all()

    from app.delivery_receipts.utils import compute_delivery_receipts_summary
    summary = compute_delivery_receipts_summary(branch_id)

    return render_template('delivery_receipts/list.html',
                           receipts=pagination.items,
                           pagination=pagination,
                           customers=customers,
                           summary=summary,
                           status_filter=status_filter,
                           customer_filter=customer_filter,
                           q=q_text,
                           date_from=date_from,
                           date_to=date_to)


@delivery_receipts_bp.route('/delivery-receipts/create', methods=['GET', 'POST'])
@login_required
def create():
    gate = _dr_role_gate()
    if gate:
        return gate
    branch_id = session.get('selected_branch_id')
    form = DeliveryReceiptForm()
    eligible = _eligible_sales_orders(branch_id)
    # The page draws the customer and the order pickers itself (the customer comes first, BUG-10 A);
    # neither field checks its value against a list of choices.
    form.sales_order_id.choices = []
    form.customer_id.choices = []
    form.salesperson_id.choices = _salesperson_choices(branch_id)

    # The way the user chose, when the page says so: 'so' = against a sales order, 'none' = without.
    source = request.form.get('dr_source')
    if form.validate_on_submit() and source == 'so' and not form.sales_order_id.data:
        # Never fall through to "without a sales order" because the order came empty.
        flash(SO_REQUIRED, 'error')
        return _render_form(None, form, eligible)
    if form.validate_on_submit() and (source == 'none' or not form.sales_order_id.data):
        return _create_without_so(form, branch_id, eligible)
    if form.validate_on_submit():
        so = db.session.get(SalesOrder, form.sales_order_id.data)
        if not so or so.branch_id != branch_id or so.status != 'confirmed':
            flash('Select a valid confirmed Sales Order.', 'error')
            return _render_form(None, form, eligible)
        if form.customer_id.data and form.customer_id.data != so.customer_id:
            flash('That sales order belongs to another customer.', 'error')
            return _render_form(None, form, eligible)

        dr_number = (form.dr_number.data or '').strip()
        if dr_number:
            if DeliveryReceipt.query.filter(DeliveryReceipt.dr_number == dr_number).first():
                flash('Delivery Receipt number already exists.', 'error')
                return _render_form(None, form, eligible)
        else:
            dr_number = generate_dr_number(branch_id)

        try:
            dr = DeliveryReceipt(
                dr_number=dr_number, branch_id=branch_id,
                delivery_date=form.delivery_date.data, sales_order_id=so.id,
                customer_id=so.customer_id, customer_name=so.customer_name,
                customer_po_number=_posted_po(_order_po(so)),
                remarks=form.remarks.data or None,
                packing_notes=form.packing_notes.data or None,
                schedule_notes=form.schedule_notes.data or None,
                carrier=form.carrier.data or None,
                checked_by=form.checked_by.data or None,
                approved_by=form.approved_by.data or None,
                status='draft',
                created_by_id=current_user.id)
            copy_salesperson(so, dr)
            if form.salesperson_id.data:   # allow override; 0 == Company Account
                dr.salesperson_id = form.salesperson_id.data
            _parse_dr_lines(dr, request.form.get('lines', '[]'))
            db.session.add(dr); db.session.commit()
            log_create(module='delivery_receipts', record_id=dr.id,
                       record_identifier=f'{dr.dr_number} - {dr.customer_name}',
                       new_values=model_to_dict(dr, ['dr_number', 'status', 'delivery_date']))
            flash(f'Delivery Receipt "{dr.dr_number}" created.', 'success')
            return redirect(url_for('delivery_receipts.view', id=dr.id))
        except ValueError as e:
            db.session.rollback(); flash(str(e), 'error')
        except Exception:
            db.session.rollback(); flash('An error occurred creating the Delivery Receipt.', 'error')

    if request.method == 'GET':
        form.dr_number.data = generate_dr_number(branch_id)
        form.delivery_date.data = ph_now().date()
        # Coming from a sales order (?so=): the Customer PO starts as that order's (B2 A).
        from_order = next((so for so in eligible if so.id == request.args.get('so', type=int)), None)
        form.customer_po_number.data = _order_po(from_order)
    return _render_form(None, form, eligible)


def _create_without_so(form, branch_id, eligible):
    """DR-NOSO (owner, 17 Nov 2026: "some DR need no SO"; "A (my pick)"): a delivery receipt
    with no sales order -- the customer and the lines are entered directly."""
    def again():
        return _render_form(None, form, eligible)
    customer = db.session.get(Customer, form.customer_id.data) if form.customer_id.data else None
    if customer is None or not customer.is_active:
        flash('Choose the customer for a delivery receipt with no sales order.', 'error')
        return again()
    dr_number = (form.dr_number.data or '').strip()
    if dr_number and DeliveryReceipt.query.filter(DeliveryReceipt.dr_number == dr_number).first():
        flash('Delivery Receipt number already exists.', 'error')
        return again()
    try:
        dr = DeliveryReceipt(
            dr_number=dr_number or generate_dr_number(branch_id), branch_id=branch_id,
            delivery_date=form.delivery_date.data, sales_order_id=None,
            customer_id=customer.id, customer_name=customer.name, customer_po_number=_posted_po(),
            remarks=form.remarks.data or None, packing_notes=form.packing_notes.data or None,
            schedule_notes=form.schedule_notes.data or None, carrier=form.carrier.data or None,
            checked_by=form.checked_by.data or None, approved_by=form.approved_by.data or None,
            status='draft', created_by_id=current_user.id)
        if form.salesperson_id.data:
            dr.salesperson_id = form.salesperson_id.data
        _parse_direct_lines(dr, request.form.get('direct_lines', '[]'))
        db.session.add(dr); db.session.commit()
        log_create(module='delivery_receipts', record_id=dr.id,
                   record_identifier=f'{dr.dr_number} - {dr.customer_name}',
                   new_values=model_to_dict(dr, ['dr_number', 'status', 'delivery_date']),
                   notes='No sales order')
        flash(f'Delivery Receipt "{dr.dr_number}" created (no sales order).', 'success')
        return redirect(url_for('delivery_receipts.view', id=dr.id))
    except ValueError as e:
        db.session.rollback(); flash(str(e), 'error')
    return again()


@delivery_receipts_bp.route('/delivery-receipts/<int:id>')
@login_required
def view(id):
    from app.settings import AppSettings
    dr = _dr_or_404(id)
    return render_template('delivery_receipts/detail.html', dr=dr,
                           dr_print_form=AppSettings.get_setting('dr_print_form', 'current'))


@delivery_receipts_bp.route('/delivery-receipts/<int:id>/edit', methods=['GET', 'POST'])
@login_required
def edit(id):
    gate = _dr_role_gate()
    if gate:
        return gate
    dr = _dr_or_404(id)
    if dr.status != 'draft':
        flash('Only a draft Delivery Receipt can be edited.', 'error')
        return redirect(url_for('delivery_receipts.view', id=dr.id))
    branch_id = session.get('selected_branch_id')
    form = DeliveryReceiptForm(obj=dr)
    # A DR keeps what it was made with: its customer, and its sales order or none (DR-NOSO). The
    # page shows both and lets neither be changed; nothing below reads them from the form.
    eligible = []
    form.sales_order_id.choices = []
    form.customer_id.choices = []
    form.salesperson_id.choices = _salesperson_choices(branch_id)

    if form.validate_on_submit():
        old = model_to_dict(dr, ['dr_number', 'status', 'delivery_date'])
        try:
            # Lost-update guard: the first write, before dr.line_items.clear() below.
            # DR is the module that motivated an explicit row_version column: its
            # header carries no totals, so a line-only edit never dirties the row
            # and `updated_at`'s onupdate would never fire.
            if not claim_version(DeliveryReceipt, dr.id, submitted_version()):
                db.session.rollback()
                flash(conflict_message('delivery_receipts', dr.id), 'error')
                return _render_form(dr, form, eligible)

            dr.delivery_date = form.delivery_date.data
            dr.customer_po_number = _posted_po(dr.customer_po_number)
            dr.remarks = form.remarks.data or None
            dr.packing_notes = form.packing_notes.data or None
            dr.schedule_notes = form.schedule_notes.data or None
            dr.carrier = form.carrier.data or None
            dr.checked_by = form.checked_by.data or None
            dr.approved_by = form.approved_by.data or None
            if form.salesperson_id.data:
                dr.salesperson_id = form.salesperson_id.data
            # Rebuild lines through the ORM collection so delete-orphan evicts the old
            # rows; a bulk Query.delete() would leave a stale cached relationship.
            dr.line_items.clear()
            if dr.sales_order_id:
                _parse_dr_lines(dr, request.form.get('lines', '[]'))
            else:                      # DR-NOSO: its lines are entered directly
                _parse_direct_lines(dr, request.form.get('direct_lines', '[]'))
            db.session.commit()
            log_update(module='delivery_receipts', record_id=dr.id,
                       record_identifier=f'{dr.dr_number} - {dr.customer_name}',
                       old_values=old,
                       new_values=model_to_dict(dr, ['dr_number', 'status', 'delivery_date']))
            flash(f'Delivery Receipt "{dr.dr_number}" updated.', 'success')
            return redirect(url_for('delivery_receipts.view', id=dr.id))
        except ValueError as e:
            db.session.rollback(); flash(str(e), 'error')
        except Exception:
            db.session.rollback(); flash('An error occurred updating the Delivery Receipt.', 'error')

    if request.method == 'GET':
        form.salesperson_id.data = dr.salesperson_id or 0
    return _render_form(dr, form, eligible)


# -- lifecycle transitions -----------------------------------------------------

@delivery_receipts_bp.route('/delivery-receipts/<int:id>/approve', methods=['POST'])
@login_required
def approve(id):
    dr = _dr_or_404(id)
    if not _approve_role_gate():
        return redirect(url_for('delivery_receipts.view', id=id))
    if dr.status != 'draft':
        flash('Only a draft Delivery Receipt can be approved.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    # Guard: committing these lines must not exceed each SO line's OPEN qty.
    # `open` excludes THIS dr so a re-check stays idempotent.
    for li in dr.line_items:
        if li.sales_order_item_id is None:
            continue                   # DR-NOSO: no order line, so no ordered quantity to cap
        open_qty = so_line_open_qty(li.sales_order_item, exclude_dr_id=dr.id)
        if Decimal(str(li.delivered_quantity)) > open_qty:
            soi = li.sales_order_item
            prod = soi.product.name if (soi and soi.product) else 'item'
            flash(f'Line {li.line_number}: delivering {li.delivered_quantity} exceeds the open '
                  f'quantity {open_qty} for {prod}.', 'error')
            return redirect(url_for('delivery_receipts.view', id=id))
    dr.status = 'approved'
    dr.approved_by_id = current_user.id
    dr.approved_at = ph_now()
    from app.sales_orders.closing import sync_orders_of_dr, report_status_changes
    so_changes = sync_orders_of_dr(dr)   # SO-CLOSED A: the order closes when every line is done
    db.session.commit()
    log_audit(module='delivery_receipts', action='approve', record_id=dr.id,
              record_identifier=dr.dr_number, notes='Approved')
    flash(f'Delivery Receipt "{dr.dr_number}" approved.', 'success')
    report_status_changes(so_changes, f'DR {dr.dr_number} approved')
    return redirect(url_for('delivery_receipts.view', id=id))


@delivery_receipts_bp.route('/delivery-receipts/<int:id>/deliver', methods=['POST'])
@login_required
def mark_delivered(id):
    dr = _dr_or_404(id)
    gate = _dr_role_gate()
    if gate:
        return gate
    if dr.status != 'approved':
        flash('Only an approved Delivery Receipt can be marked delivered.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    dr.status = 'delivered'
    dr.delivered_by_id = current_user.id
    dr.delivered_at = ph_now()
    from app.delivery_receipts.stock_posting import post_dr_delivery
    from app.posting.control_accounts import ControlAccountError
    try:
        post_dr_delivery(dr, current_user)
    except (ValueError, ControlAccountError) as e:
        db.session.rollback()
        flash(str(e), 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    db.session.commit()
    log_audit(module='delivery_receipts', action='update', record_id=dr.id,
              record_identifier=dr.dr_number, notes='Delivered')
    flash(f'Delivery Receipt "{dr.dr_number}" marked delivered.', 'success')
    warnings = getattr(dr, '_negative_warnings', None) or []
    if warnings:
        flash('Delivered, but these products went to a negative on-hand balance: '
              + ', '.join(warnings) + '.', 'warning')
    return redirect(url_for('delivery_receipts.view', id=id))


@delivery_receipts_bp.route('/delivery-receipts/<int:id>/cancel', methods=['POST'])
@login_required
def cancel(id):
    dr = _dr_or_404(id)
    if not (current_user.has_full_access or current_user.role == 'accountant'):
        flash('Only accountant/admin can cancel a Delivery Receipt.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    if dr.status == 'billed':
        flash('A billed Delivery Receipt cannot be cancelled.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    if dr.status == 'cancelled':
        flash('This Delivery Receipt is already cancelled.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    reason = (request.form.get('cancel_reason') or '').strip()
    if len(reason) < 10:
        flash('A cancellation reason (min 10 chars) is required.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    dr.status = 'cancelled'
    dr.cancelled_by_id = current_user.id
    dr.cancelled_at = ph_now()
    dr.cancel_reason = reason
    from app.delivery_receipts.stock_posting import reverse_dr_delivery
    try:
        reverse_dr_delivery(dr, current_user)
    except ValueError as e:
        db.session.rollback()
        flash(str(e), 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    from app.sales_orders.closing import sync_orders_of_dr, report_status_changes
    so_changes = sync_orders_of_dr(dr)   # SO-CLOSED A: released quantity reopens a closed order
    db.session.commit()   # cancelling drops it out of COMMITTED_STATUSES -> qty released
    log_audit(module='delivery_receipts', action='update', record_id=dr.id,
              record_identifier=dr.dr_number, notes=f'Cancelled: {reason}')
    flash(f'Delivery Receipt "{dr.dr_number}" cancelled.', 'warning')
    report_status_changes(so_changes, f'DR {dr.dr_number} cancelled')
    return redirect(url_for('delivery_receipts.view', id=id))


# -- print ---------------------------------------------------------------------

@delivery_receipts_bp.route('/delivery-receipts/<int:id>/print')
@login_required
def print_dr(id):
    """Print a Delivery Receipt -- the form is chosen by the `dr_print_form` company
    setting (current = standard printable form · preprinted = data-only overlay for
    RIC's physical pre-printed stock · hidden = printing disabled). Mirrors the
    SI/SO/APV/CRV/CDV/JV pattern."""
    from app.settings import AppSettings
    dr = _dr_or_404(id)
    dr_print_form = AppSettings.get_setting('dr_print_form', 'current')
    if dr_print_form == 'hidden':
        flash('Delivery Receipt printing is not enabled.', 'error')
        return redirect(url_for('delivery_receipts.view', id=id))
    company = {'name': AppSettings.get_setting('company_name', ''),
               'address': AppSettings.get_setting('company_address', ''),
               'tin': AppSettings.get_setting('company_tin', '')}
    if dr_print_form == 'preprinted':
        return render_template(
            'delivery_receipts/print_preprinted.html', dr=dr, company=company,
            dr_customer=(db.session.get(Customer, dr.customer_id) if not dr.sales_order_id else None),
            printed_at=ph_now(), layout=get_layout(dr.branch_id),
            can_edit_layout=current_user.can_edit_print_layout,
            col_labels=COLUMN_LABELS, font_groups=FONT_GROUPS,
            paper_sizes=PAPER_SIZES, paper_labels=PAPER_LABELS,
            date_formats=DATE_FORMATS, field_labels=FIELD_LABELS,
            signatory_ids=TEXT_KEYS, multiline_keys=MULTILINE_FIELD_KEYS,
            packing_notes_text=cap_note_lines(dr.packing_notes),
            schedule_notes_text=cap_note_lines(dr.schedule_notes),
            remarks_text=cap_note_lines(dr.remarks),
            date_labels={k: date(2026, 6, 17).strftime(v) for k, v in DATE_FORMATS.items()})
    return render_template('delivery_receipts/print.html', dr=dr, company=company,
                           printed_at=ph_now())


@delivery_receipts_bp.route('/delivery-receipts/print-layout', methods=['POST'])
@login_required
def save_dr_print_layout():
    """Persist the pre-printed layout JSON (full-access: admin or Chief Accountant)."""
    if not current_user.can_edit_print_layout:
        abort(403)
    data = request.get_json(silent=True) or {}
    # The layout is per-branch; the print page requires the selected branch to equal
    # the document's branch, so the session branch is the document's branch.
    clean = save_layout(data, current_user.username, session.get('selected_branch_id'))
    return jsonify(ok=True, layout=clean)
