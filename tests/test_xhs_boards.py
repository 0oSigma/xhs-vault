"""Offline unit tests for xhs-boards v0.3.0 (zero network calls)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
import pytest

from xhs_boards.cli import (
    BOARD_ID_RE,
    MAX_BOARD_NAME_LEN,
    _build_rollback_actions,
    _merge_watermark_ids,
    _normalize_board,
    _normalize_note,
    _normalize_note_detail,
    _privacy_label,
    _resolve_board_ref,
    _validate_plan,
)
from xhs_boards.client import BoardClient
from xhs_boards.cookies import (
    cookies_to_string,
    load_saved_cookies,
    load_watermark,
    parse_cookie_input,
    save_cookies,
    save_watermark,
)


def test_privacy_label():
    assert _privacy_label(1) == "私密"
    assert _privacy_label(0) == "公开"
    assert _privacy_label(None) == "公开"


def test_board_id_regex():
    assert BOARD_ID_RE.match("0123456789abcdef01234567")
    assert not BOARD_ID_RE.match("short")
    assert not BOARD_ID_RE.match("0123456789abcdef0123456g")


def test_normalize_board():
    raw = {
        "id": "111111111111111111111111",
        "name": "美食清单",
        "privacy": 1,
        "total": 12,
        "desc": "探店合集",
    }
    b = _normalize_board(raw)
    assert b["id"] == "111111111111111111111111"
    assert b["name"] == "美食清单"
    assert b["privacy_label"] == "私密"
    assert b["total"] == 12
    assert b["url"].endswith("/board/111111111111111111111111")


def test_normalize_note():
    raw = {
        "note_id": "222222222222222222222222",
        "display_title": "测试笔记",
        "type": "normal",
        "user": {"nickname": "测试作者", "user_id": "333333333333333333333333"},
        "interact_info": {"liked_count": "99"},
        "xsec_token": "tok123",
    }
    n = _normalize_note(raw, xsec_source="pc_like")
    assert n["note_id"] == "222222222222222222222222"
    assert n["title"] == "测试笔记"
    assert n["author"] == "测试作者"
    assert "xsec_token=tok123" in n["url"]
    assert "xsec_source=pc_like" in n["url"]


def test_normalize_note_detail():
    raw = {
        "items": [
            {
                "id": "222222222222222222222222",
                "note_card": {
                    "title": "标题",
                    "desc": "详细正文内容 #工具",
                    "type": "normal",
                    "tag_list": [{"name": "AI"}, {"name": "效率"}],
                    "user": {"nickname": "作者A", "user_id": "333333333333333333333333"},
                    "interact_info": {
                        "liked_count": "123",
                        "collected_count": "45",
                        "comment_count": "6",
                        "liked": True,
                        "collected": False,
                    },
                },
            }
        ]
    }
    d = _normalize_note_detail(raw)
    assert d["title"] == "标题"
    assert d["desc"] == "详细正文内容 #工具"
    assert d["tags"] == ["AI", "效率"]
    assert d["liked"] is True
    assert d["collected"] is False


def test_resolve_board_ref_unique_and_duplicate():
    boards = [
        {"id": "111111111111111111111111", "name": "读书", "privacy_label": "公开", "total": 5},
        {"id": "222222222222222222222222", "name": "读书", "privacy_label": "私密", "total": 20},
        {"id": "333333333333333333333333", "name": "美食", "privacy_label": "私密", "total": 8},
    ]
    assert _resolve_board_ref("美食", boards)["id"] == "333333333333333333333333"
    assert _resolve_board_ref("222222222222222222222222", boards)["total"] == 20
    with pytest.raises(click.ClickException, match="Ambiguous album name"):
        _resolve_board_ref("读书", boards)
    with pytest.raises(click.ClickException, match="Album not found"):
        _resolve_board_ref("不存在", boards)


def test_validate_plan_supports_promote_likes_and_rejects_bad_names():
    boards = [
        {"id": "111111111111111111111111", "name": "美食", "privacy_label": "私密", "total": 8},
    ]
    valid_plan = {
        "create_boards": [{"name": "AI工具", "desc": "效率", "privacy": 1}],
        "moves": [{"note_id": "000000000000000000000001", "target_board": "美食"}],
        "promote_likes": [{"note_id": "000000000000000000000002", "target_board": "AI工具"}],
        "unfavorites": [{"note_id": "000000000000000000000003"}],
        "unlikes": [{"note_id": "000000000000000000000004"}],
    }
    creates, moves, promotes, unfavs, unlikes, planned = _validate_plan(valid_plan, boards)
    assert len(creates) == 1
    assert len(moves) == 1
    assert len(promotes) == 1
    assert len(unfavs) == 1
    assert len(unlikes) == 1
    assert planned == {"AI工具"}

    bad_name_plan = {"create_boards": [{"name": "这个专辑名称明显超过了十二个字限制"}]}
    with pytest.raises(click.ClickException, match="Invalid new album name"):
        _validate_plan(bad_name_plan, boards)

    bad_promote_plan = {"promote_likes": [{"note_id": "000000000000000000000002", "target_board": "不存在"}]}
    with pytest.raises(click.ClickException, match="Album not found"):
        _validate_plan(bad_promote_plan, boards)


def test_parse_cookie_input_all_formats():
    # 1. Raw Cookie header with prefix and quotes
    c1 = parse_cookie_input('Cookie: "a1=abc123; web_session=sess456; webId=wid789"')
    assert c1 == {"a1": "abc123", "web_session": "sess456", "webId": "wid789"}

    # 2. JSON dict
    c2 = parse_cookie_input('{"a1": "dict_a1", "web_session": "dict_sess", "saved_at": 123}')
    assert c2 == {"a1": "dict_a1", "web_session": "dict_sess"}

    # 3. Cookie-Editor JSON array (filters unrelated domains)
    c3 = parse_cookie_input(
        json.dumps([
            {"name": "a1", "value": "ed_a1", "domain": ".xiaohongshu.com"},
            {"name": "web_session", "value": "ed_sess", "domain": "www.xiaohongshu.com"},
            {"name": "other", "value": "skip", "domain": ".example.com"},
        ])
    )
    assert c3 == {"a1": "ed_a1", "web_session": "ed_sess"}

    # 4. Missing a1 raises ValueError
    with pytest.raises(ValueError, match="a1"):
        parse_cookie_input("foo=bar; baz=qux")


def test_cookie_storage_and_compat_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert load_saved_cookies() is None

    compat_dir = tmp_path / ".xiaohongshu-cli"
    compat_dir.mkdir()
    (compat_dir / "cookies.json").write_text(
        json.dumps({"a1": "compat_a1", "web_session": "compat_sess", "saved_at": 1.0}),
        encoding="utf-8",
    )
    assert load_saved_cookies() == {"a1": "compat_a1", "web_session": "compat_sess"}

    save_cookies({"a1": "own_a1", "web_session": "own_sess"})
    loaded2 = load_saved_cookies()
    assert loaded2 == {"a1": "own_a1", "web_session": "own_sess"}
    assert "a1=own_a1" in cookies_to_string(loaded2)


def test_watermark_persistence_and_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    uid = "000000000000000000000099"

    assert load_watermark(uid) == {}
    save_watermark(uid, {"known_favorite_ids": ["n2", "n1"], "board_totals": {"b1": 10}})
    wm = load_watermark(uid)
    assert wm["known_favorite_ids"] == ["n2", "n1"]
    assert wm["board_totals"] == {"b1": 10}
    assert "updated_at" in wm

    merged = _merge_watermark_ids(["n4", "n3", "n2"], ["n2", "n1"], limit=4)
    assert merged == ["n4", "n3", "n2", "n1"]


def test_paginate_early_stops_on_watermark():
    pages = [
        {"notes": [{"note_id": "new2"}, {"note_id": "new1"}, {"note_id": "old1"}], "has_more": True, "cursor": "c1"},
        {"notes": [{"note_id": "old2"}], "has_more": False, "cursor": ""},
    ]
    calls = 0

    class FakeClient(BoardClient):
        def __init__(self) -> None:
            pass

        def _api_get(self, uri: str, params: dict[str, Any] | None = None) -> Any:
            nonlocal calls
            res = pages[calls]
            calls += 1
            return res

    client = FakeClient()
    notes, has_more, cursor, hit_wm = client._paginate_user_notes(
        "/api/sns/web/v2/note/collect/page",
        "uid1",
        stop_ids={"old1", "old0"},
    )
    assert calls == 1  # Stopped immediately on page 1!
    assert hit_wm is True
    assert [n["note_id"] for n in notes] == ["new2", "new1"]


def test_build_rollback_actions_lifo():
    state = {
        "history": [
            {"op": "create_board", "board_id": "b_new", "name": "AI工具", "privacy": 1},
            {"op": "move", "note_id": "n1", "source_board_id": "b_old", "target_board_id": "b_new"},
            {"op": "move", "note_id": "n2", "source_board_id": None, "target_board_id": "b_new"},
            {"op": "promote_like", "note_id": "n3", "target_board_id": "b_new"},
            {"op": "unfavorite", "note_id": "n4", "source_board_id": "b_old"},
            {"op": "unlike", "note_id": "n5"},
        ]
    }
    # Without --delete-created-boards
    actions = _build_rollback_actions(state, delete_created_boards=False)
    assert [a["action"] for a in actions] == [
        "relike",
        "refavorite",
        "unfavorite_promoted",
        "unassign_board",
        "move_back",
    ]
    assert actions[1]["restore_board_id"] == "b_old"
    assert actions[4]["from_board_id"] == "b_new"
    assert actions[4]["to_board_id"] == "b_old"

    # With --delete-created-boards (board deletion comes LAST after all notes are moved out!)
    actions_del = _build_rollback_actions(state, delete_created_boards=True)
    assert actions_del[-1]["action"] == "delete_empty_board"
    assert actions_del[-1]["board_id"] == "b_new"


def test_max_board_name_len_constant():
    assert MAX_BOARD_NAME_LEN == 12
