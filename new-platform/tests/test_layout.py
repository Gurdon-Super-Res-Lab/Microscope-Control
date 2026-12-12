import json

import pytest

from microscope_core.data.layout import LayoutError, load_active_user

USER = {"id": "8d1c", "code": "ab123", "name": "Test User"}


def test_reads_login_window_format(tmp_path):
    (tmp_path / "active_user.json").write_text(json.dumps(
        {"user": USER, "lab_group": "Lab", "logged_in_at": "2026-12-12T19:00:00+00:00"}))
    assert load_active_user(tmp_path) == USER


@pytest.mark.parametrize("content", [None, {}, {"user": None}, {"user": {"code": "ab123"}}])
def test_refuses_without_a_user(tmp_path, content):
    if content is not None:
        (tmp_path / "active_user.json").write_text(json.dumps(content))
    with pytest.raises(LayoutError):
        load_active_user(tmp_path)
