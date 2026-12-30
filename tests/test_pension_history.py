"""A pension's History page shows every figure recorded, the yearly projection too."""

from __future__ import annotations

from datetime import date

import pytest
from test_lost_figures import _fixed_today, open_page, reload  # noqa: F401
from test_stale_edits import save


@pytest.mark.parametrize(
    ("current", "projection", "shown"),
    [
        (None, 850_000, "£8,500 a year"),
        (1_000_000, None, "£10,000"),
        (1_000_000, 850_000, "£10,000 and £8,500 a year"),
        (0, None, "£0"),
    ],
)
def test_each_valuation_and_its_delete_name_the_figures(client, current, projection, shown):
    def fill(document) -> None:
        only = document.snapshots_for(document.wealth_accounts[0].id)[0]
        only.as_of = date(2026, 7, 17)
        only.current_pence, only.yearly_projection_pence = current, projection

    save(fill)
    page = open_page(client, f"/wealth/{reload().wealth_accounts[0].id}/history").text
    assert f"17 Jul 26 {shown} Delete" in page
    assert "Yes, delete 17 Jul 26 " in page
    html = open_page(client, f"/wealth/{reload().wealth_accounts[0].id}/history").response.text
    assert f'aria-label="Yes, delete 17 Jul 26: {shown}"' in html
