"""RICL-W follow-up: the off-page warning counts the "Shift whole page" setting.

The work order (2026-11-23-designer-warns-fields-off-page.md, "Not counted: the page shift") left this for after
SHIFT-SCALE. SHIFT-SCALE (live 24 Nov, b0ae07b4) made the print clip at the paper's edge and move every field by the
shift (`translate: <x>mm <y>mm` on each field inside an `overflow: hidden` canvas). So a field that fits on screen
but is pushed past the edge by the shift is cut off on paper, and the warning must list it.

Figures (CDV pre-printed voucher, default layout, continuous paper 912 px wide, 96 px per inch):
- with the line-item band on, its Amount column ends at 804 + 100 = 904 px: it fits by 8 px;
- a +3 mm shift is 11.34 px, so it ends at 915.3 px: off; +2 mm is 7.56 px, ending at 911.6 px: still on.
"""
import pytest
from playwright.sync_api import expect

from tests.e2e.test_designer_warns_fields_off_page import (static_server, _cdv_page, _marked, _positions,  # noqa: F401
                                                            _enable_line_items)

pytestmark = [pytest.mark.e2e, pytest.mark.cash_disbursements]

AMOUNT_SHIFTED_OFF = '1 field is off the page after the page shift: Amount column — drag it in.'


def test_a_shift_that_pushes_a_column_past_the_edge_lists_it(page, client, db_session, admin_user, main_branch,
                                                             static_server):
    _cdv_page(page, client, db_session, main_branch, static_server, lineItems=_enable_line_items)
    page.click('#editLayoutBtn')
    page.wait_for_timeout(200)
    expect(page.locator('#ppOffPage')).to_be_hidden()                  # 904 px on 912 px: fits
    before = _positions(page)

    page.fill('#ppShiftX', '3')                                         # 915.3 px
    expect(page.locator('#ppOffPage')).to_have_text(AMOUNT_SHIFTED_OFF)
    assert _marked(page) == ['Amount']
    assert _positions(page) == before, 'a field was moved for the user'

    page.fill('#ppShiftX', '2')                                         # 911.6 px: back on
    expect(page.locator('#ppOffPage')).to_be_hidden()
    assert _marked(page) == []


def test_a_saved_shift_opens_with_the_warning(page, client, db_session, admin_user, main_branch, static_server):
    _cdv_page(page, client, db_session, main_branch, static_server, lineItems=_enable_line_items,
              offset={'x': 3, 'y': 0})
    expect(page.locator('#ppOffPage')).to_have_text(AMOUNT_SHIFTED_OFF)   # on opening, before Edit Layout
    assert _marked(page) == ['Amount']


def test_a_shift_left_pushes_the_left_hand_fields_off(page, client, db_session, admin_user, main_branch,
                                                      static_server):
    """The left-hand fields start at x 60 px (15.9 mm): -16 mm leaves them 0.5 px over, inside the 1 px rounding
    slack; -17 mm takes them 4.3 px past the left edge."""
    _cdv_page(page, client, db_session, main_branch, static_server)
    page.click('#editLayoutBtn')
    page.fill('#ppShiftX', '-16')
    page.wait_for_timeout(200)
    expect(page.locator('#ppOffPage')).to_be_hidden()
    page.fill('#ppShiftX', '-17')
    expect(page.locator('#ppOffPage')).to_have_text(
        '6 fields are off the page after the page shift: Cash/Bank Acct, Pay To, TIN, Notes, Prepared by,'
        ' Journal entry — drag them in.')                               # every field at x 60, as read 24 Dec 2026


def test_a_shift_up_pushes_the_top_fields_off(page, client, db_session, admin_user, main_branch, static_server):
    """The top fields (CDV No. and the vendor name, "Pay To") start at y 50 px (13.2 mm): -14 mm takes it 2.9 px past the top edge."""
    _cdv_page(page, client, db_session, main_branch, static_server)
    page.click('#editLayoutBtn')
    page.fill('#ppShiftY', '-13')
    page.wait_for_timeout(200)
    expect(page.locator('#ppOffPage')).to_be_hidden()
    page.fill('#ppShiftY', '-14')
    expect(page.locator('#ppOffPage')).to_have_text(
        '2 fields are off the page after the page shift: CDV No., Pay To — drag them in.')   # the two at y 50
