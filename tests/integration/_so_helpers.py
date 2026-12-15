"""Shared test helpers for Sales Order integration tests.

Leading underscore keeps pytest from collecting this module as a test module.
Moved verbatim out of test_sales_orders_crud.py (Task 4) so test_so_amendment.py
can reuse them without duplication.
"""
import pytest
from decimal import Decimal


@pytest.fixture(autouse=True)
def sales_orders_module_enabled(db_session):
    """Enable the optional sales_orders module for all SO tests.

    Also enables job_order_slips: print_job_order's endpoint prefix is registered
    under the job_order_slips module key (Task 5), not sales_orders, so the
    company-level module_enabled() gate -- which applies to every role including
    admin -- would otherwise 404 this file's print_job_order tests.
    """
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    AppSettings.set_setting('module_enabled:sales_orders', '1')
    AppSettings.set_setting('module_enabled:job_order_slips', '1')
    db_session.commit()
    clear_module_config_cache()
    yield
    clear_module_config_cache()


# ── helpers ──────────────────────────────────────────────────────────────────

def _login(client, user):
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
    # Flask-Login caches the loaded user on flask.g for the life of the app
    # context. The `app` fixture keeps ONE app context open for the whole test
    # function, and Flask's test client reuses that same context per request
    # rather than pushing a fresh one -- so g._login_user (and therefore
    # current_user) would otherwise stay stale across a mid-test user switch
    # (log in as accountant, do something, log in as staff: current_user would
    # still resolve to accountant on the next request). Bust the cache here so
    # every _login() call is guaranteed to take effect on the very next request.
    import flask
    flask.g.pop('_login_user', None)


def _select_branch(client, branch_id):
    with client.session_transaction() as sess:
        sess['selected_branch_id'] = branch_id


def _customer(db_session):
    from app.customers.models import Customer
    c = Customer(code='ACME01', name='Acme', is_active=True)
    db_session.add(c)
    db_session.commit()
    return c


def _product(db_session, code='WIDGET', name='Widget'):
    from app.units_of_measure.models import UnitOfMeasure
    from app.products.models import Product
    uom = UnitOfMeasure.query.filter_by(code='pcs').first()
    if uom is None:
        uom = UnitOfMeasure(code='pcs', name='Pieces', is_active=True)
        db_session.add(uom); db_session.commit()
    # Kept in its own unit (pcs, 1 per unit): no Sales Order line is saved for a product without
    # an inventory unit (SO-INV-SAME, owner 3 Dec 2026, "SO-INV-1 A").
    p = Product(code=code, name=name, default_unit_of_measure_id=uom.id,
                default_unit_price=Decimal('100.00'), is_active=True,
                inventory_unit_id=uom.id, inventory_qty_per_unit=Decimal('1'))
    db_session.add(p); db_session.commit()
    return p


def _enable_products(db_session):
    from app.settings import AppSettings
    from app.utils.cache_helpers import clear_module_config_cache
    AppSettings.set_setting('module_enabled:units_of_measure', '1')
    AppSettings.set_setting('module_enabled:products', '1')
    db_session.commit()
    clear_module_config_cache()


def _print_columns(table_html):
    """The line table's columns, left to right, as a reader sees them under a header of
    up to two rows: a top-row cell with colspan="n" is a group banner, and its n columns
    are the next n cells of the second row; any other top-row cell spans both rows and is
    a column of its own. A single-row header reads as itself."""
    import re as _re
    thead = _re.search(r'<thead>(.*?)</thead>', table_html, _re.S)
    assert thead, 'no <thead> in the table'
    rows = [_re.findall(r'<th\b([^>]*)>(.*?)</th>', tr, _re.S)
            for tr in _re.findall(r'<tr[^>]*>(.*?)</tr>', thead.group(1), _re.S)]

    def text(h):
        return _re.sub(r'<[^>]+>', '', h).strip()

    second = iter(rows[1] if len(rows) > 1 else [])
    out = []
    for attrs, label in rows[0]:
        span = _re.search(r'colspan="(\d+)"', attrs)
        if span:
            out.extend(text(next(second)[1]) for _ in range(int(span.group(1))))
        else:
            out.append(text(label))
    assert next(second, None) is None, 'second header row has cells no banner accounts for'
    return out
