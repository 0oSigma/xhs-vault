"""Offline unit tests for xhs-vault v0.6.0 (zero network calls)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
import pytest
import yaml

from xhs_vault.chat_cli import normalize_dm, normalize_group, resolve_group_ref
from xhs_vault.chat_decoder import (
    decode_message,
    extract_shared_notes,
    parse_since_to_ms,
    render_shared_notes_markdown,
    render_transcript_markdown,
)
from xhs_vault.cli import (
    BOARD_ID_RE,
    MAX_BOARD_NAME_LEN,
    _build_rollback_actions,
    _collect_candidates_from_snapshot,
    _merge_watermark_ids,
    _normalize_board,
    _normalize_note,
    _normalize_note_detail,
    _privacy_label,
    _resolve_board_ref,
    _validate_plan,
)
from xhs_vault.client import BoardClient, VaultClient, _infer_media_ext, sign_request
from xhs_vault.cookies import (
    cookies_to_string,
    load_saved_cookies,
    load_watermark,
    parse_cookie_input,
    save_chat_watermark,
    save_cookies,
    save_watermark,
)
from xhs_vault.exporter import (
    DEFAULT_DAILY_FEED_BUDGET,
    DEFAULT_SAFE_EXPORT_LIMIT,
    export_note,
    export_note_index_only,
    extract_note_media,
    get_daily_feed_count,
    increment_daily_feed_count,
    is_note_exported,
    is_note_index_only,
    load_export_index,
    normalize_comments,
    rebuild_indexes,
    render_note_markdown,
    sanitize_filename,
    save_export_index,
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


def test_sanitize_filename():
    assert sanitize_filename('A/B:C*D?"E<F>G|H') == "A B C D E F G H"
    assert sanitize_filename("   ...   ", fallback="untitled") == "untitled"
    assert len(sanitize_filename("超长标题" * 20, max_len=20)) <= 20


def test_infer_media_ext():
    assert _infer_media_ext("image/webp; charset=utf-8", "https://cdn.example/x", ".bin") == ".webp"
    assert _infer_media_ext("image/jpeg", "https://cdn.example/x", ".bin") == ".jpg"
    assert _infer_media_ext("video/mp4", "https://cdn.example/x", ".bin") == ".mp4"
    assert _infer_media_ext("application/octet-stream", "https://cdn.example/clip.mov?q=1", ".bin") == ".mov"
    assert _infer_media_ext("", "https://cdn.example/noext", ".jpg") == ".jpg"


def test_extract_note_media_images_live_and_video():
    raw_detail = {
        "items": [
            {
                "id": "000000000000000000000001",
                "note_card": {
                    "note_id": "000000000000000000000001",
                    "title": "实测：多图与视频导出",
                    "desc": "完整正文内容 #效率",
                    "type": "video",
                    "time": 1766000000000,
                    "tag_list": [{"name": "AI工具"}, {"name": "归档"}],
                    "user": {"nickname": "测试作者", "user_id": "333333333333333333333333"},
                    "interact_info": {
                        "liked_count": "120",
                        "collected_count": "88",
                        "comment_count": "9",
                    },
                    "image_list": [
                        {
                            "width": 1080,
                            "height": 1440,
                            "url_default": "https://cdn.example/default.webp",
                            "info_list": [
                                {"image_scene": "WB_PRV", "url": "https://cdn.example/prv.webp"},
                                {"image_scene": "WB_DFT", "url": "https://cdn.example/dft.webp"},
                            ],
                            "live_photo": True,
                            "stream": {
                                "EF4": [
                                    {
                                        "master_url": "https://cdn.example/live_ef4.mp4",
                                        "backup_urls": ["https://cdn.example/live_bak.mp4"],
                                    }
                                ]
                            },
                        }
                    ],
                    "video": {
                        "capa": {"duration": 42},
                        "media": {
                            "stream": {
                                "EF5": [
                                    {
                                        "quality_type": "HD",
                                        "width": 720,
                                        "height": 1280,
                                        "size": 1000,
                                        "master_url": "https://cdn.example/ef5.mp4",
                                    }
                                ],
                                "EF4": [
                                    {
                                        "quality_type": "HD",
                                        "width": 1080,
                                        "height": 1920,
                                        "size": 5000,
                                        "master_url": "https://cdn.example/ef4_hd.mp4",
                                        "backup_urls": ["https://cdn.example/ef4_bak.mp4"],
                                    }
                                ],
                            }
                        },
                        "consumer": {"origin_video_key": "origin/sample.mp4"},
                    },
                },
            }
        ]
    }
    res = extract_note_media(raw_detail)
    assert res["meta"]["title"] == "实测：多图与视频导出"
    assert res["meta"]["tags"] == ["AI工具", "归档"]
    assert len(res["images"]) == 1
    assert res["images"][0]["urls"][0] == "https://cdn.example/dft.webp"
    assert res["images"][0]["live_photo"] is True
    assert res["images"][0]["live_urls"][0] == "https://cdn.example/live_ef4.mp4"
    assert res["video"] is not None
    # EF4 preferred ahead of EF5 for maximum playback compatibility
    assert res["video"]["urls"][0] == "https://cdn.example/ef4_hd.mp4"
    assert "https://cdn.example/ef4_bak.mp4" in res["video"]["urls"]
    assert "https://sns-video-bd.xhscdn.com/origin/sample.mp4" in res["video"]["urls"]


def test_normalize_comments_and_render_markdown():
    raw_comments = [
        {
            "id": "c1",
            "content": "项目地址在这里",
            "like_count": "25",
            "create_time": 1766000000000,
            "user_info": {"nickname": "测试作者", "user_id": "u_author"},
            "sub_comments": [
                {
                    "id": "c1_1",
                    "content": "感谢分享！",
                    "like_count": "2",
                    "create_time": 1766000100000,
                    "user_info": {"nickname": "读者A", "user_id": "u_reader"},
                }
            ],
        }
    ]
    cmts = normalize_comments(raw_comments, note_author_id="u_author")
    assert cmts[0]["is_author"] is True
    assert cmts[0]["replies"][0]["is_author"] is False

    md = render_note_markdown(
        {
            "note_id": "000000000000000000000001",
            "title": "标题: 带冒号与引号\"测试\"",
            "desc": "正文第一段",
            "type": "video",
            "author": "测试作者",
            "author_id": "u_author",
            "publish_date": "2025-12-17",
            "tags": ["AI工具"],
            "likes": "99",
            "collected_count": "50",
            "comment_count": "1",
            "url": "https://www.xiaohongshu.com/explore/000000000000000000000001",
        },
        album_names=["AI工具"],
        image_files=["images/01.webp"],
        live_files=[(1, "images/01_live.mp4")],
        video_file="video.mp4",
        comments=cmts,
    )
    # Frontmatter must parse cleanly as YAML even with colons/quotes in title
    fm_block = md.split("---")[1]
    parsed_fm = yaml.safe_load(fm_block)
    assert parsed_fm["title"] == '标题: 带冒号与引号"测试"'
    assert parsed_fm["albums"] == ["AI工具"]
    assert "![图 1](images/01.webp)" in md
    assert "images/01_live.mp4" in md
    assert '<video src="video.mp4" controls' in md
    assert "`[作者]`" in md


def test_export_note_and_rebuild_indexes_offline(tmp_path: Path):
    class FakeExportClient(BoardClient):
        def __init__(self) -> None:
            pass

        def get_note_detail(self, note_id: str, *, xsec_token: str = "", xsec_source: str = "pc_board") -> dict[str, Any]:
            return {
                "items": [
                    {
                        "id": note_id,
                        "note_card": {
                            "note_id": note_id,
                            "title": "离线归档样例",
                            "desc": "这是正文内容。",
                            "type": "video",
                            "time": 1766000000000,
                            "tag_list": [{"name": "归档"}],
                            "user": {"nickname": "博主", "user_id": "u1"},
                            "interact_info": {"liked_count": "10", "collected_count": "5", "comment_count": "1"},
                            "image_list": [
                                {
                                    "url_default": "https://cdn.example/cover.webp",
                                    "live_photo": True,
                                    "stream": {"EF4": [{"master_url": "https://cdn.example/live.mp4"}]},
                                }
                            ],
                            "video": {
                                "media": {"stream": {"EF4": [{"master_url": "https://cdn.example/v.mp4"}]}},
                            },
                        },
                    }
                ]
            }

        def list_note_comments(self, note_id: str, *, xsec_token: str = "", max_pages: int = 2) -> list[dict[str, Any]]:
            return [{"id": "c1", "content": "置顶补充", "like_count": "8", "user_info": {"nickname": "博主", "user_id": "u1"}}]

        def download_media(self, urls: list[str], dest_base: Path, *, fallback_ext: str = ".bin", timeout: float = 120.0) -> tuple[Path, int]:
            dest_base.parent.mkdir(parents=True, exist_ok=True)
            ext = ".webp" if urls[0].endswith(".webp") else ".mp4"
            p = dest_base.with_suffix(ext)
            data = b"mock-media-bytes"
            p.write_bytes(data)
            return p, len(data)

    client = FakeExportClient()
    rec = export_note(
        client,
        note_id="000000000000000000000001",
        out_dir=tmp_path,
        album_name="学习资料",
        with_comments=True,
    )
    assert rec["images_count"] == 1
    assert rec["live_photos_count"] == 1
    assert rec["has_video"] is True
    assert rec["comments_count"] == 1
    assert (tmp_path / rec["note_md"]).is_file()
    assert (tmp_path / rec["dir"] / "metadata.json").is_file()
    assert (tmp_path / rec["dir"] / "video.mp4").is_file()
    assert (tmp_path / rec["dir"] / "images" / "01.webp").is_file()
    assert (tmp_path / rec["dir"] / "images" / "01_live.mp4").is_file()

    idx = load_export_index(tmp_path)
    idx["notes"][rec["note_id"]] = rec
    save_export_index(tmp_path, idx)
    assert is_note_exported(tmp_path, load_export_index(tmp_path), rec["note_id"]) is True

    rebuild_indexes(tmp_path, idx)
    assert (tmp_path / "INDEX.md").is_file()
    assert (tmp_path / "学习资料" / "INDEX.md").is_file()
    assert "离线归档样例" in (tmp_path / "学习资料" / "INDEX.md").read_text(encoding="utf-8")


def test_collect_candidates_from_snapshot():
    inv = {
        "boards": [
            {"id": "111111111111111111111111", "name": "美食", "note_ids": ["n1"]},
            {"id": "222222222222222222222222", "name": "效率", "note_ids": ["n2"]},
        ],
        "favorites": [
            {"note_id": "n1", "xsec_token": "t1"},
            {"note_id": "n2", "xsec_token": "t2"},
            {"note_id": "n3", "xsec_token": "t3"},
        ],
        "uncategorized_favorites": [{"note_id": "n3", "xsec_token": "t3"}],
    }
    all_cands = _collect_candidates_from_snapshot(inv, board_filters=(), include_uncategorized=True)
    assert [(c["note_id"], c["album"]) for c in all_cands] == [("n1", "美食"), ("n2", "效率"), ("n3", "_未归类")]
    only_food = _collect_candidates_from_snapshot(inv, board_filters=("美食",), include_uncategorized=True)
    assert [(c["note_id"], c["album"], c["xsec_token"]) for c in only_food] == [("n1", "美食", "t1")]


def test_chat_watermark_and_cookie_fallback_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    uid = "000000000000000000000099"

    # Cookie fallback from legacy ~/.xhs-boards
    boards_dir = tmp_path / ".xhs-boards"
    boards_dir.mkdir()
    (boards_dir / "cookies.json").write_text(
        json.dumps({"a1": "legacy_boards_a1", "web_session": "legacy_sess"}), encoding="utf-8"
    )
    assert load_saved_cookies() == {"a1": "legacy_boards_a1", "web_session": "legacy_sess"}

    # Monotonic chat store_id watermark
    save_chat_watermark(uid, "group:1001", 500)
    save_chat_watermark(uid, "group:1001", 420)
    assert load_watermark(uid)["chat_store_ids"]["group:1001"] == 500
    save_chat_watermark(uid, "group:1001", 610)
    assert load_watermark(uid)["chat_store_ids"]["group:1001"] == 610


def test_chat_decode_all_types_greeting_discover_and_long_cards():
    members = {"u1": "成员甲", "u2": "成员乙"}
    long_desc = "第一行标题摘要\n\n" + ("超长正文内容" * 30)
    raw_msgs = [
        {
            "id": "m1",
            "store_id": 10,
            "created_at": 1766500000000,
            "sender_id": "u1",
            "content": json.dumps(
                {
                    "content_type": 0,
                    "content": "看看这篇 https://www.xiaohongshu.com/explore/000000000000000000000002",
                    "nickname": "成员甲",
                }
            ),
        },
        {
            "id": "m2",
            "store_id": 11,
            "created_at": 1766500060000,
            "sender_id": "u2",
            "content": json.dumps(
                {
                    "content_type": 3,
                    "content": json.dumps(
                        {
                            "id": "",
                            "title": "",
                            "desc": long_desc,
                            "link": "xhsdiscover://item/discovery.000000000000000000000001?type=normal&anchorCommentId=abc",
                            "noteType": "normal",
                            "user": {"nickname": "作者A"},
                        }
                    ),
                }
            ),
        },
        {
            "id": "m3",
            "store_id": 12,
            "created_at": 1766500120000,
            "sender_id": "u1",
            "content": json.dumps(
                {
                    "content_type": 1,
                    "content": json.dumps(
                        {
                            "subType": "greeting",
                            "image": "https://cdn.example/greet.png",
                            "emojiKey": "[我来了R]",
                        }
                    ),
                }
            ),
        },
        {
            "id": "m4",
            "store_id": 13,
            "created_at": 1766500180000,
            "sender_id": "u1",
            "content": json.dumps({"content_type": 10, "content": json.dumps({"content": "成员丙加入了群聊"})}),
        },
        {
            "id": "m5",
            "store_id": 14,
            "created_at": 1766500240000,
            "sender_id": "u2",
            "revoked": True,
            "content": json.dumps({"content_type": 0, "content": ""}),
        },
    ]

    decoded = [decode_message(m, member_names=members, self_user_id="u1") for m in raw_msgs]
    assert decoded[0]["kind"] == "text" and decoded[0]["is_self"] is True
    # xhsdiscover:// canonicalized to standard explore URL and long desc trimmed to first line
    assert decoded[1]["kind"] == "note_card"
    assert decoded[1]["shared_note"]["note_id"] == "000000000000000000000001"
    assert decoded[1]["shared_note"]["url"] == "https://www.xiaohongshu.com/explore/000000000000000000000001"
    assert decoded[1]["shared_note"]["title"] == "第一行标题摘要"
    # greeting emoji decoded cleanly instead of raw JSON
    assert decoded[2]["kind"] == "sticker"
    assert decoded[2]["text"] == "[表情] [我来了R]"
    assert decoded[3]["kind"] == "system" and decoded[3]["is_system"] is True
    assert decoded[4]["kind"] == "revoked" and decoded[4]["text"] == "[已撤回消息]"

    notes = extract_shared_notes(decoded)
    assert {n["note_id"] for n in notes} == {"000000000000000000000001", "000000000000000000000002"}

    md = render_transcript_markdown(chat_kind="group", chat_id="1001", chat_name="测试群: A/B", messages=decoded)
    fm = yaml.safe_load(md.split("---")[1])
    assert fm["chat_name"] == "测试群: A/B"
    assert fm["message_count"] == 5
    sn_md = render_shared_notes_markdown("测试群", notes)
    assert "第一行标题摘要" in sn_md


def test_chat_paginate_backward_and_watermark_stop():
    pages = [
        {"out_message_list": [{"id": "m100", "store_id": 100, "created_at": 2000}, {"id": "m99", "store_id": 99, "created_at": 1900}]},
        {"out_message_list": [{"id": "m98", "store_id": 98, "created_at": 1800}, {"id": "m97", "store_id": 97, "created_at": 1700}]},
    ]
    seen_last_ids: list[int] = []

    class FakeVaultClient(VaultClient):
        def __init__(self) -> None:
            pass

        def _api_get(self, uri: str, params: dict[str, Any] | None = None, *, referer: str | None = None) -> Any:
            idx = len(seen_last_ids)
            seen_last_ids.append(int((params or {})["last_id"]))
            return pages[idx]

    client = FakeVaultClient()
    msgs, hit_wm, max_seen = client.list_group_messages(
        "1001", max_store_id=100, stop_store_id=97, limit=10, max_pages=5
    )
    assert seen_last_ids == [100, 98]
    assert hit_wm is True
    assert max_seen == 100
    assert [m["store_id"] for m in msgs] == [100, 99, 98]


def test_chat_group_dm_normalization_and_signing():
    g = normalize_group({"group_id": "100001", "max_store_id": 50, "info": {"group_name": "学习交流群", "user_num": 120}})
    assert g["name"] == "学习交流群"
    assert resolve_group_ref("学习", [g])["group_id"] == "100001"
    d = normalize_dm({"chat_user_id": "u99", "max_store_id": 12, "info": {"nickname": "测试好友"}})
    assert d["nickname"] == "测试好友"
    assert parse_since_to_ms("2026-12-01") > 0
    headers = sign_request("GET", "/api/im/web/chats/group", {"a1": "test_a1_1234567890abcdef"}, params={"limit": 10})
    assert "x-s" in headers and "x-t" in headers


def test_normalize_note_extracts_cover_url():
    raw = {
        "note_id": "222222222222222222222222",
        "display_title": "带封面测试",
        "type": "normal",
        "cover": {
            "url_pre": "https://cdn.example/prv.webp",
            "info_list": [
                {"image_scene": "WB_PRV", "url": "https://cdn.example/prv2.webp"},
                {"image_scene": "WB_DFT", "url": "https://cdn.example/dft.webp"},
            ],
        },
    }
    n = _normalize_note(raw)
    assert n["cover_url"] == "https://cdn.example/dft.webp"


def test_index_only_export_and_automatic_upgrade_to_full(tmp_path: Path):
    detail_calls = 0

    class FakeUpgradeClient(BoardClient):
        def __init__(self) -> None:
            pass

        def get_note_detail(self, note_id: str, *, xsec_token: str = "", xsec_source: str = "pc_board") -> dict[str, Any]:
            nonlocal detail_calls
            detail_calls += 1
            return {
                "items": [
                    {
                        "id": note_id,
                        "note_card": {
                            "note_id": note_id,
                            "title": "升级测试",
                            "desc": "完整正文内容",
                            "type": "normal",
                            "time": 1766000000000,
                            "tag_list": [{"name": "效率"}],
                            "user": {"nickname": "作者", "user_id": "u1"},
                            "interact_info": {"liked_count": "10", "collected_count": "5", "comment_count": "0"},
                            "image_list": [{"url_default": "https://cdn.example/full.webp"}],
                        },
                    }
                ]
            }

        def download_media(self, urls: list[str], dest_base: Path, *, fallback_ext: str = ".bin", timeout: float = 120.0) -> tuple[Path, int]:
            dest_base.parent.mkdir(parents=True, exist_ok=True)
            p = dest_base.with_suffix(".webp")
            p.write_bytes(b"img-bytes")
            return p, 9

    client = FakeUpgradeClient()
    nid = "000000000000000000000001"
    stub_rec = export_note_index_only(
        client,
        note_id=nid,
        out_dir=tmp_path,
        album_name="学习资料",
        fallback_note={"note_id": nid, "title": "升级测试", "author": "作者", "cover_url": "https://cdn.example/cover.webp"},
    )
    assert detail_calls == 0  # Zero /feed API calls!
    assert stub_rec["index_only"] is True
    assert stub_rec["images_count"] == 1
    old_dir = tmp_path / stub_rec["dir"]
    assert old_dir.is_dir()

    idx = load_export_index(tmp_path)
    idx["notes"][nid] = stub_rec
    save_export_index(tmp_path, idx)
    reloaded = load_export_index(tmp_path)
    # Skipped in --index-only mode, but NOT skipped in full mode (ready for upgrade!)
    assert is_note_exported(tmp_path, reloaded, nid, allow_index_only=True) is True
    assert is_note_exported(tmp_path, reloaded, nid, allow_index_only=False) is False
    assert is_note_index_only(tmp_path, reloaded, nid) is True

    full_rec = export_note(
        client,
        note_id=nid,
        out_dir=tmp_path,
        album_name="学习资料",
        previous_record=stub_rec,
    )
    assert detail_calls == 1
    assert full_rec["index_only"] is False
    assert (tmp_path / full_rec["note_md"]).is_file()
    # Old undated_* stub directory cleanly replaced by dated full directory
    assert not old_dir.exists()


def test_daily_feed_budget_and_cli_dry_run_guardrails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from click.testing import CliRunner
    from xhs_vault import cli as cli_mod

    # Build a synthetic 100-note inventory snapshot
    note_ids = [f"{i:024x}" for i in range(1, 101)]
    snap_path = tmp_path / "snap.json"
    snap_path.write_text(
        json.dumps(
            {
                "boards": [{"id": "111111111111111111111111", "name": "干货", "note_ids": note_ids}],
                "favorites": [{"note_id": nid, "title": f"笔记{i}"} for i, nid in enumerate(note_ids, 1)],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    archive_dir = tmp_path / "archive"

    class DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(cli_mod, "_open_client", lambda delay=1.1: DummyClient())
    runner = CliRunner()

    # 1. Default full export caps at DEFAULT_SAFE_EXPORT_LIMIT (40)
    r1 = runner.invoke(cli_mod.cli, ["export", "--from-snapshot", str(snap_path), "--out", str(archive_dir), "--dry-run", "--json"])
    assert r1.exit_code == 0, r1.output
    d1 = json.loads(r1.output)["data"]
    assert d1["mode"] == "full"
    assert d1["to_export"] == DEFAULT_SAFE_EXPORT_LIMIT
    assert d1["remaining_after_this_run"] == 100 - DEFAULT_SAFE_EXPORT_LIMIT
    assert d1["daily_budget"] == DEFAULT_DAILY_FEED_BUDGET
    assert d1["stopped_by_daily_budget"] is False

    # 2. Simulate 70 feed requests already used today -> daily budget (80) caps run at 10!
    idx = load_export_index(archive_dir)
    assert get_daily_feed_count(idx) == 0
    assert increment_daily_feed_count(idx, 70) == 70
    save_export_index(archive_dir, idx)

    r2 = runner.invoke(cli_mod.cli, ["export", "--from-snapshot", str(snap_path), "--out", str(archive_dir), "--dry-run", "--json"])
    assert r2.exit_code == 0, r2.output
    d2 = json.loads(r2.output)["data"]
    assert d2["daily_used_today"] == 70
    assert d2["to_export"] == 10
    assert d2["stopped_by_daily_budget"] is True

    # 3. --index-only makes 0 /feed requests -> allows all 100 notes regardless of daily feed budget
    r3 = runner.invoke(cli_mod.cli, ["export", "--from-snapshot", str(snap_path), "--out", str(archive_dir), "--index-only", "--dry-run", "--json"])
    assert r3.exit_code == 0, r3.output
    d3 = json.loads(r3.output)["data"]
    assert d3["mode"] == "index_only"
    assert d3["to_export"] == 100
    assert d3["daily_budget"] == 0
    assert d3["stopped_by_daily_budget"] is False
