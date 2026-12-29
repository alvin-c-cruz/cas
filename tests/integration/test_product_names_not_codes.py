"""CODE-2 (shared part): the product NAME, never the retired product code, on every screen, message and file
name; product pickers sorted by name.

Owner, 20 Dec 2026 (in the root, relayed): "drop the CODE column from CAS prints and the codes." and "CAS-CODE-2: C".
Work order app-docs/bug-reports/2026-12-20-drop-product-codes.md. Codes were retired from the forms on 8-9 Sep 2026
(prodcode_0001); these were the places still showing them: the SO amendment refusal, the sales memo picker, the
product picker order, and the manufacturing and inventory screens and reports.
"""
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app import db
from app.products.models import Product

pytestmark = [pytest.mark.integration]

APP = Path(__file__).resolve().parents[2] / 'app'


def test_an_so_amendment_refusal_names_the_line_by_its_product_name():
    from app.amendments.validation import _line_label
    line = NS(line_number=2, product=NS(code='SNK-001', name='SAMPLE SNACK SLICES 100g'))
    assert _line_label(line) == 'SAMPLE SNACK SLICES 100g'
    assert _line_label(NS(line_number=3, product=None)) == 'line 3'


def test_the_product_pickers_list_products_by_name(db_session):
    from app.utils.cache_helpers import get_active_products, clear_product_cache
    db.session.add_all([Product(code='A-0001', name='ZESTY FRUIT JUICE', is_active=True),
                        Product(code='Z-0001', name='APPLE CHIPS', is_active=True),
                        Product(code=None, name='SAMPLE JUICE 250ML', is_active=True)])
    db.session.commit()
    clear_product_cache()
    names = [p.name for p in get_active_products()]
    clear_product_cache()
    assert names == sorted(names) and names[0] == 'APPLE CHIPS'


def test_the_sales_memo_picker_shows_the_name_only():
    js = (APP / 'static' / 'js' / 'sales_memos_form.js').read_text(encoding='utf-8')
    assert 'r.product_code' not in js


def test_a_report_file_is_named_after_the_product():
    from app.reports.views import _file_part
    assert _file_part("SAMPLE'S PREMIUM SNACK 100G X 50 POUCHES") == 'SAMPLE_S_PREMIUM_SNACK_100G_X_50_POUCHES'
    assert _file_part('') == 'product'


# A product's code read for display anywhere in a template or in a view's label, message or file name. Comments and
# the data payloads (to_dict keys, removed with the column) are not display.
_DISPLAY = re.compile(r'(?<![\w.])(?:[\w.]*product|p|b\.product|bom\.product)\.code\b(?!_)')


def _code_lines(path):
    text = path.read_text(encoding='utf-8')
    text = re.sub(r'\{#.*?#\}', '', text, flags=re.S)
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(('#', '//', '*')) or "'product_code'" in line or "'component_code'" in line \
                or "'output_product_code'" in line or "row['product_code']" in line or "'code': p.code" in line:
            continue
        if _DISPLAY.search(line) and 'customer_code' not in line:
            out.append(f'{path.relative_to(APP)}:{n}: {stripped[:120]}')
    return out


def test_no_screen_label_or_message_shows_a_product_code():
    hits = []
    for path in list(APP.rglob('*.html')) + list(APP.rglob('*.py')) + list((APP / 'static' / 'js').rglob('*.js')):
        if 'products' in path.parts and path.name == 'models.py':
            continue          # the column itself, until it is dropped
        hits += _code_lines(path)
    assert hits == []
