"""BUG-SO-DETAIL-DUPLICATE-CONFIRMMODAL-ID (triage 2026-08-18, leftover fixed 24 Dec 2026).

A draft Sales Order's detail page rendered TWO elements with ``id="confirmModal"``:

* ``sales_orders/detail.html`` -- the SO's own "Confirm this Sales Order?" dialog
  (its Confirm Order / Keep Draft buttons open and close it by that id), and
* ``base.html`` -- the site-wide confirm dialog that ``window.showConfirm()`` (and
  so every ``form[data-confirm]``) opens, carrying ``#confirmMessage``,
  ``#confirmYes`` and ``#confirmNo``.

``getElementById`` returns the FIRST match, and the content block comes before
base's dialog, so on that page ``showConfirm()`` would have shown the SO's
"Confirm Order" dialog -- not the message it was asked to show -- while wiring its
Yes/No to base's hidden buttons. The SO dialog now has its own id.

Every assertion is on a GET render of a DRAFT order (the only status that renders
the SO dialog), with a positive control that the page really is that order.
"""
import json
import re
from html.parser import HTMLParser

import pytest

from app.sales_orders.models import SalesOrder

from tests.integration._so_helpers import (
    sales_orders_module_enabled, _login, _select_branch,
    _customer, _product, _enable_products,
)

pytestmark = [pytest.mark.integration, pytest.mark.sales_orders]


# --- fixtures ---------------------------------------------------------------

@pytest.fixture
def branch(db_session):
    from app.branches.models import Branch
    b = Branch.query.first()
    if b is None:
        b = Branch(code='CORP', name='CORP')
        db_session.add(b)
        db_session.commit()
    return b


@pytest.fixture
def staff_user(db_session, branch):
    """A branch-scoped staff user: one of the roles the SO confirm dialog renders for.
    set_branches() matters: a non-admin with no branch is logged out before any view runs."""
    from app.users.models import User
    u = User(username='staff1', email='staff1@example.com', full_name='Staff One',
             role='staff', is_active=True, branch_id=branch.id)
    u.set_password('uitest-Pass123!')
    u.set_book_permissions({'sales_orders': True})
    db_session.add(u)
    db_session.flush()
    u.set_branches([branch])
    db_session.commit()
    return u


@pytest.fixture
def draft_so(client, db_session, staff_user, branch):
    _enable_products(db_session)
    customer = _customer(db_session)
    product = _product(db_session)
    _login(client, staff_user)
    _select_branch(client, branch.id)
    lines = json.dumps([{'line_number': 1, 'product_id': product.id,
                         'quantity': '10', 'unit_price': '4.20',
                         'amount': '42.00'}])
    client.post('/sales-orders/create', data={
        'so_number': '2026120024', 'order_date': '2026-12-24',
        'customer_id': str(customer.id), 'payment_terms': 'Net 30',
        'notes': '', 'line_items': lines}, follow_redirects=True)
    so = SalesOrder.query.filter_by(so_number='2026120024').one()
    assert so.status == 'draft'
    return so


# --- a minimal element index (no bs4 in this venv) -------------------------

_VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link',
         'meta', 'source', 'track', 'wbr'}


class _Index(HTMLParser):
    """Records every element's attributes and, per id, the ids and text nested in it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []          # (tag, attrs-dict)
        self._open = []             # stack of (tag, record) for open elements
        self.inner = {}             # id -> {'ids': [...], 'text': str}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.elements.append((tag, a))
        for _t, rec in self._open:
            if rec is not None and a.get('id'):
                rec['ids'].append(a['id'])
        rec = None
        if a.get('id'):
            rec = {'ids': [], 'text': ''}
            # A duplicate id keeps BOTH records, so a test can tell them apart.
            self.inner.setdefault(a['id'], []).append(rec)
        if tag not in _VOID:
            self._open.append((tag, rec))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self._open:
            self._open.pop()

    def handle_endtag(self, tag):
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                del self._open[i:]
                break

    def handle_data(self, data):
        for _t, rec in self._open:
            if rec is not None:
                rec['text'] += data


def _render(client, so):
    resp = client.get(f'/sales-orders/{so.id}')
    assert resp.status_code == 200
    html = resp.data.decode()
    assert so.so_number in html                    # positive control: the order's own page
    assert 'Confirm this Sales Order?' in html     # and the draft-only SO dialog rendered
    idx = _Index()
    idx.feed(html)
    return html, idx


def _ids(idx):
    return [a['id'] for _t, a in idx.elements if a.get('id')]


_OPENS = re.compile(r"getElementById\('([^']+)'\)\.style\.display\s*=\s*'flex'")
_CLOSES = re.compile(r"getElementById\('([^']+)'\)\.style\.display\s*=\s*'none'")


# --- tests -------------------------------------------------------------------

def test_confirm_modal_id_occurs_once_on_a_draft_so(client, draft_so):
    html, idx = _render(client, draft_so)
    assert _ids(idx).count('confirmModal') == 1, (
        'two elements carry id="confirmModal" on the draft SO page; '
        'getElementById returns the first, so showConfirm() opens the wrong dialog')


def test_no_id_is_duplicated_on_a_draft_so(client, draft_so):
    """Every id on the whole page (base layout included) names exactly one element.
    True at the fix (24 Dec 2026); a new duplicate anywhere on this page fails here."""
    _html, idx = _render(client, draft_so)
    ids = _ids(idx)
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    assert dupes == []


def test_the_site_confirm_modal_is_the_one_show_confirm_wires(client, draft_so):
    """showConfirm() reads #confirmModal and fills #confirmMessage / #confirmYes /
    #confirmNo: the one element with that id must be the dialog holding them."""
    _html, idx = _render(client, draft_so)
    recs = idx.inner.get('confirmModal', [])
    assert len(recs) == 1
    for inner_id in ('confirmMessage', 'confirmYes', 'confirmNo'):
        assert inner_id in recs[0]['ids']
    assert 'Confirm this Sales Order?' not in recs[0]['text']


def test_confirm_order_button_opens_the_so_dialog(client, draft_so):
    """The SO's Confirm Order button opens, and its Keep Draft button closes, an id
    that names exactly one element: the SO's own dialog with the confirm form."""
    html, idx = _render(client, draft_so)
    ids = _ids(idx)
    opener = [a for t, a in idx.elements
              if t == 'button' and 'onclick' in a and _OPENS.search(a['onclick'])
              and not any(m in a['onclick'] for m in ('cancelModal', 'closeLineModal'))]
    assert len(opener) == 1, 'expected exactly one Confirm Order opener on a draft SO'
    target = _OPENS.search(opener[0]['onclick']).group(1)
    assert ids.count(target) == 1, f'#{target} names {ids.count(target)} elements'
    rec = idx.inner[target][0]
    assert 'Confirm this Sales Order?' in rec['text']
    assert 'Keep Draft' in rec['text']

    keep_draft = re.search(r'<button[^>]*onclick="([^"]*)"[^>]*>\s*Keep Draft\s*</button>', html)
    assert keep_draft, 'no Keep Draft button on the draft SO page'
    closes = _CLOSES.search(keep_draft.group(1))
    assert closes and closes.group(1) == target, 'Keep Draft must close the same dialog'

    confirm_forms = [a for t, a in idx.elements
                     if t == 'form' and a.get('action', '').endswith(f'/sales-orders/{draft_so.id}/confirm')]
    assert len(confirm_forms) == 1
