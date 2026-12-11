"""Milestone 1 smoke tests: every page renders with no data loaded."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
PAGES = ["positions", "history", "analysis", "settings"]


def test_app_starts_without_errors():
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "Positions"


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_empty_state(page):
    at = AppTest.from_string(
        f"from pages import {page}\n{page}.render()", default_timeout=30
    ).run()
    assert not at.exception
    assert "upload a positions file" in at.info[0].value.lower()
