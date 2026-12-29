"""Product / Item master (Maintenance). Mirrors the Vendor/UOM CRUD pattern."""
from decimal import Decimal

from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify
from flask_login import login_required, current_user
from wtforms.validators import DataRequired, Optional
from app import db
from app.products.models import Product
from app.products.forms import ProductForm
from app.units_of_measure.models import UnitOfMeasure
from app.utils.cache_helpers import (get_active_units, get_active_accounts, clear_product_cache,
                                     get_active_product_categories)
from app.audit.utils import log_create, log_update
from app.users.module_access import module_enabled

products_bp = Blueprint('products', __name__, template_folder='templates')


def _populate_choices(form):
    """Populate FK select choices from cached active records. Category becomes
    required once the product_categories module is enabled -- otherwise it stays
    optional (owner directive 2026-07-25)."""
    units = get_active_units()
    accounts = get_active_accounts()
    form.default_unit_of_measure_id.choices = (
        [('', '— None —')] + [(str(u.id), f'{u.code} — {u.name}') for u in units]
    )
    form.inventory_unit_id.choices = form.default_unit_of_measure_id.choices[:]   # `list` is a view here
    form.case_unit_id.choices = form.default_unit_of_measure_id.choices[:]
    form.case_content_unit_id.choices = form.default_unit_of_measure_id.choices[:]
    form.allowed_unit_ids.choices = [(u.id, f'{u.code} — {u.name}') for u in units]
    form.default_account_id.choices = (
        [('', '— None —')] + [(str(a.id), f'{a.code} — {a.name}') for a in accounts]
    )
    form.category_id.choices = (
        [('', '— None —')] + [(str(c.id), f'{c.code} — {c.name}')
                              for c in get_active_product_categories()]
    )
    if module_enabled('product_categories'):
        form.category_id.validators = [DataRequired(message='Category is required.')]
    else:
        form.category_id.validators = [Optional()]


@products_bp.app_template_global()
def product_quick_add_form():
    """The inline "Add product" box's form on the transaction forms (products/_quick_add_modal.html): the Products
    form itself, with its lists, starting Active (PROD-QA, owner 22 Nov 2026: "the two should be identical"). Its
    fields carry the prefix "pqa-" so they never repeat an id of the page around them; product-quick-add.js takes the
    prefix off before posting to create() below, which the Products page posts to as well."""
    form = ProductForm(prefix='pqa')
    _populate_choices(form)
    form.is_active.data = '1'
    return form


def _int_or_none(v):
    """Convert a SelectField string value to int, or None for the blank sentinel."""
    return int(v) if v not in (None, '', 'None') else None


def _trimmed(d):
    """A stored Numeric(15, 6) without its trailing zeros, for the edit page: 24, not
    24.000000; 0.1, not 0.100000. Formatted as fixed-point -- normalize() alone gives 2.4E+1."""
    if d is None:
        return None
    return Decimal(format(Decimal(d).normalize(), 'f'))


@products_bp.route('/products')
@login_required
def list():
    products = Product.query.order_by(Product.name).all()
    categories = get_active_product_categories()
    return render_template('products/list.html', products=products, categories=categories)


@products_bp.route('/products/create', methods=['GET', 'POST'])
@login_required
def create():
    # staff-or-above (mirrors customers.create): a quotation-delegated staff must be able to
    # inline-add a product from the quote line grid without holding the Products module
    # (BUG-QUOTE-DELEGATE-ADD-PRODUCT, owner directive 2026-07-11 full-parity with customers).
    # viewer stays blocked. products.create is EXEMPT_ENDPOINTS so the module gate lets it through.
    if current_user.role not in ('staff', 'accountant', 'chief_accountant', 'admin'):
        flash('You do not have permission to manage products.', 'error')
        return redirect(url_for('products.list'))
    form = ProductForm()
    _populate_choices(form)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    valid = form.validate_on_submit()
    # The Sales Order's "Add product" box asks for the inventory unit (SO-INV-SAME, owner 3 Dec 2026,
    # "SO-INV-1 A": an SO line is not saved for a product without one). product-quick-add.js sends
    # this flag only from that box; the Products page and the other seven boxes leave both optional.
    if (valid and request.form.get('inventory_unit_required') == '1'
            and (_int_or_none(form.inventory_unit_id.data) is None
                 or form.inventory_qty_per_unit.data is None)):
        form.inventory_unit_id.errors = [*form.inventory_unit_id.errors,   # `list` is a view here
            'A product used on a Sales Order needs its Inventory Unit and Inventory Qty per Unit.']
        valid = False
    if valid:
        p = Product(
            customer_code=(form.customer_code.data or '').strip() or None,
            name=form.name.data.strip(),
            description=(form.description.data or '').strip() or None,
            job_order_name=(form.job_order_name.data or '').strip() or None,
            default_unit_of_measure_id=_int_or_none(form.default_unit_of_measure_id.data),
            default_unit_price=form.default_unit_price.data,
            inventory_unit_id=_int_or_none(form.inventory_unit_id.data),
            inventory_qty_per_unit=form.inventory_qty_per_unit.data,
            case_unit_id=_int_or_none(form.case_unit_id.data),
            case_content_qty=form.case_content_qty.data,
            case_content_unit_id=_int_or_none(form.case_content_unit_id.data),
            pack_text=(form.pack_text.data or '').strip().upper() or None,
            default_account_id=_int_or_none(form.default_account_id.data),
            category_id=_int_or_none(form.category_id.data),
            standard_cost=form.standard_cost.data,
            track_inventory=form.track_inventory.data,
            costing_method=(form.costing_method.data or None),
            reorder_level=form.reorder_level.data,
            is_active=(form.is_active.data == '1'),
            created_by_id=current_user.id,
        )
        db.session.add(p)
        if form.allowed_unit_ids.data:
            p.allowed_units = (UnitOfMeasure.query
                               .filter(UnitOfMeasure.id.in_(form.allowed_unit_ids.data))
                               .all())
        db.session.commit()
        clear_product_cache()
        log_create('products', p.id, p.name, p.to_dict())
        if is_ajax:
            # The whole product, as the transaction forms load their products with the page (to_dict), so a line
            # takes its unit, allowed units, price, account and inventory factor at once (PROD-QA). `label` and
            # `unit_price` are what the forms read before; kept.
            return jsonify(ok=True, product=dict(p.to_dict(), label=p.name,
                                                 unit_price=float(p.default_unit_price or 0)))
        flash('Product created.', 'success')
        return redirect(url_for('products.list'))
    if is_ajax and request.method == 'POST':
        errors = {f.name: f.errors[0] for f in form if f.errors}
        return jsonify(ok=False, errors=errors), 400
    return render_template('products/form.html', form=form, title='Create Product', product=None,
                           category_required=module_enabled('product_categories'))


@products_bp.route('/products/<int:id>/edit', methods=['GET', 'POST'])
@login_required
def edit(id):
    if not (current_user.role == 'accountant' or current_user.has_full_access):
        flash('You do not have permission to manage products.', 'error')
        return redirect(url_for('products.list'))
    p = db.get_or_404(Product, id)
    form = ProductForm(obj=p, editing=p)
    _populate_choices(form)
    if request.method == 'GET':
        form.is_active.data = '1' if p.is_active else '0'
        form.default_unit_of_measure_id.data = str(p.default_unit_of_measure_id or '')
        form.inventory_unit_id.data = str(p.inventory_unit_id or '')
        form.inventory_qty_per_unit.data = _trimmed(p.inventory_qty_per_unit)
        form.case_unit_id.data = str(p.case_unit_id or '')
        form.case_content_qty.data = _trimmed(p.case_content_qty)
        form.case_content_unit_id.data = str(p.case_content_unit_id or '')
        form.default_account_id.data = str(p.default_account_id or '')
        form.category_id.data = str(p.category_id or '')
        form.costing_method.data = p.costing_method or ''
        form.allowed_unit_ids.data = sorted(p.allowed_unit_ids())
    if form.validate_on_submit():
        old = p.to_dict()
        p.customer_code = (form.customer_code.data or '').strip() or None
        p.name = form.name.data.strip()
        p.description = (form.description.data or '').strip() or None
        p.job_order_name = (form.job_order_name.data or '').strip() or None
        p.default_unit_of_measure_id = _int_or_none(form.default_unit_of_measure_id.data)
        p.default_unit_price = form.default_unit_price.data
        p.inventory_unit_id = _int_or_none(form.inventory_unit_id.data)
        p.inventory_qty_per_unit = form.inventory_qty_per_unit.data
        p.case_unit_id = _int_or_none(form.case_unit_id.data)
        p.case_content_qty = form.case_content_qty.data
        p.case_content_unit_id = _int_or_none(form.case_content_unit_id.data)
        p.pack_text = (form.pack_text.data or '').strip().upper() or None
        p.default_account_id = _int_or_none(form.default_account_id.data)
        p.category_id = _int_or_none(form.category_id.data)
        p.standard_cost = form.standard_cost.data
        p.track_inventory = form.track_inventory.data
        p.costing_method = (form.costing_method.data or None)
        p.reorder_level = form.reorder_level.data
        p.is_active = (form.is_active.data == '1')
        p.allowed_units = (UnitOfMeasure.query
                           .filter(UnitOfMeasure.id.in_(form.allowed_unit_ids.data)).all()
                           if form.allowed_unit_ids.data else [])
        db.session.commit()
        clear_product_cache()
        log_update('products', p.id, p.name, old, p.to_dict())
        flash('Product updated.', 'success')
        return redirect(url_for('products.list'))
    return render_template('products/form.html', form=form, title='Edit Product', product=p,
                           category_required=module_enabled('product_categories'))
