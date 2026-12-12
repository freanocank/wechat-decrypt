"""Test only synthetic conversations and local, unencrypted media."""

import base64
import json
import re
import sqlite3
import sys
from datetime import datetime
from hashlib import md5
from html import escape

import chat_archive
import db
import export_chat
import pytest
import test_media_manifest as fixtures
from conftest import SAMPLE_TABLE, SAMPLE_WXID
from media_selection import MediaSelection

indexed = fixtures.indexed
PNG, STAMP = fixtures.PNG, fixtures.STAMP

MP4 = b"\x00\x00\x00\x18ftypisom" + b"movie" * 50000
WEBM = b"\x1a\x45\xdf\xa3\x9f\x42\x82\x84webmforward"
START = datetime(2026, 1, 2).astimezone()
END = datetime(2026, 1, 3).astimezone()


def video_row(content=MP4):
    xml = (f'<msg><videomsg playlength="4" md5="{md5(content).hexdigest()}" length="{len(content)}" '
           'cdnvideourl="private-video-url"/></msg>')
    return {"local_id": 11, "server_id": 1011, "create_time": STAMP + 1, "local_type": 43,
            "msg_hex": xml.encode().hex(), "sender_wxid": SAMPLE_WXID}


def archive(rows):
    return chat_archive.build_archive(rows, account="me", conversation=SAMPLE_WXID, display="测试页",
                                      since=START, until=END, voice_map={})


def page(tmp_path, rows, mode=None, mapping=None, **options):
    output = tmp_path / "demo.html"
    selection = MediaSelection(mode, single_file=True, **options)
    data = archive(rows)
    chat_archive.write_archive(data, output, "html", mapping or {}, selection=selection, raw_rows=rows,
                               conversation=SAMPLE_WXID)
    assert not list(tmp_path.glob("demo.assets-*"))
    assert not list(tmp_path.glob("demo.media-*.json"))
    assert not list(tmp_path.glob(".chat-*"))
    return output.read_text(encoding="utf-8"), data


def test_auto_image_and_video_in_single_html(indexed, tmp_path):
    row, _ = indexed.add()
    video = video_row()
    path = indexed.source / "msg" / "video" / "2026-01"
    path.mkdir(parents=True)
    (path / "different-name.mp4").write_bytes(MP4)
    (path / "irrelevant.mp4").write_bytes(b"other")
    html, data = page(tmp_path, [row, video], "all")
    assert html.count("<video controls") == html.count("<img ") == 1
    assert "4 秒" in html and "autoplay" not in html
    assert not any(value in html for value in ["SECRET", "private-video-url", "different-name", str(tmp_path),
                                               md5(MP4).hexdigest(), ".assets-", ".media-"])
    assert data["assets_directory"] is None
    for item, (mime, raw) in zip(data["messages"], [("image/png", PNG), ("video/mp4", MP4)]):
        slot = item["attachments"][0]
        assert slot["embedded"] and "path" not in slot
        payload = re.search('src="data:' + mime + ';base64,([^"]+)"', html).group(1)
        assert base64.b64decode(payload, validate=True) == raw


def test_video_name_or_size_alone_cannot_match(indexed, tmp_path):
    path = indexed.source / "msg" / "video" / "2026-01"
    path.mkdir(parents=True)
    (path / (md5(MP4).hexdigest() + ".mp4")).write_bytes(MP4[:-1] + b"X")
    html, data = page(tmp_path, [video_row()], "videos")
    assert "<video " not in html and "无法读取视频" in html
    assert data["messages"][0]["attachments"][0]["reason"] == "digest_mismatch"


def test_only_selected_video_in_forwarded_message(win_backend, tmp_path):
    record = ('<recordinfo><datalist><dataitem datatype="2"><sourcename>甲</sourcename></dataitem>'
              '<dataitem datatype="4"><sourcename>乙</sourcename><datatitle>镜头回放</datatitle></dataitem>'
              '<dataitem datatype="1"><datadesc>保留正文</datadesc></dataitem></datalist></recordinfo>')
    body = f'<msg><appmsg><type>19</type><title>转发记录</title><recorditem>{escape(record)}</recorditem></appmsg></msg>'
    row = {**video_row(), "local_type": 49, "msg_hex": body.encode().hex()}
    image, clip = archive([row])["messages"][0]["attachments"]
    assert (image["record_index"], clip["record_index"]) == (1, 2)
    (tmp_path / "file.png").write_bytes(PNG)
    (tmp_path / "file.webm").write_bytes(WEBM)
    files = {clip["id"]: (tmp_path / "file.webm",), image["id"]: (tmp_path / "file.png",)}
    html, _ = page(tmp_path, [row], "all", files, ids=[clip["id"]])
    assert "<img " not in html
    assert html.index("未选入图片") < html.index("镜头回放") < html.index("data:video/webm") < html.index("保留正文")


def test_sender_dates_message_id_and_single_file_size_are_intersected(win_backend, tmp_path):
    item = archive([video_row()])["messages"][0]
    (tmp_path / "manual.mp4").write_bytes(MP4)
    files = {item["attachments"][0]["id"]: (tmp_path / "manual.mp4",)}
    for filters, included in [
        ({"ids": [item["id"]], "senders": [item["sender"]["id"]], "start": "2026-01-02", "end": "2026-01-02"}, True),
        ({"senders": [item["sender"]["name"]], "max_mb": 2}, True), ({"ids": ["other"]}, False),
        ({"start": "2026-01-03"}, False), ({"end": "2026-01-01"}, False),
        ({"senders": ["other"]}, False), ({"max_mb": 0.1}, False),
    ]:
        html, _ = page(tmp_path, [video_row()], mapping=files, **filters)
        assert ("<video " in html) is included
        assert html.count("<article ") == 1
        if filters.get("max_mb") == 0.1:
            assert "超过大小上限" in html


def test_selected_media_cli_modes(indexed, tmp_path, monkeypatch):
    row, _ = indexed.add()
    video = video_row()
    monkeypatch.setattr(export_chat.message, "has_zstd_decoder", lambda: True)
    with sqlite3.connect(indexed.storage / "message" / "message_0.db") as conn:
        conn.executemany(f"INSERT INTO {SAMPLE_TABLE} VALUES (?, ?, ?, ?, 1, ?)",
                         [(r["local_id"], r["server_id"], r["create_time"], r["local_type"],
                           bytes.fromhex(r["msg_hex"]).decode()) for r in (row, video)])
    db.reset_caches()

    def run(name, *args):
        dest = tmp_path / name
        monkeypatch.setattr(sys, "argv", ["export_chat.py", SAMPLE_WXID, "--start", "2026-01-02",
                            "--end", "2026-01-02", "--no-transcribe", "-o", str(dest), *args])
        export_chat.main()
        return dest.read_text(encoding="utf-8")

    doc = json.loads(run("transcript.json", "--format", "json"))
    clip = doc["messages"][1]["attachments"][0]
    assert clip["kind"] == "video"
    (tmp_path / "saved.mp4").write_bytes(MP4)
    mapping = tmp_path / "files.json"
    mapping.write_text(json.dumps({clip["id"]: "saved.mp4"}))
    linked = run("linked.html", "--media-map", str(mapping))
    assert "<video controls" in linked and "<img " not in linked and "data:video/mp4" not in linked
    assert "saved.mp4" not in linked
    assert next(tmp_path.glob("linked.assets-*/*.mp4")).read_bytes() == MP4
    html = run("combined.html", "--media", "all", "--media-map", str(mapping), "--single-file")
    assert "data:video/mp4" in html and "data:image/png" in html
    assert not list(tmp_path.glob("combined.*-*"))
    for mode, expected in [("none", (0, 0)), ("images", (1, 0)), ("videos", (0, 1))]:
        extra = ["--media-map", str(mapping)] if mode == "videos" else []
        html = run("mode.html", "--media", mode, "--single-file", *extra)
        assert (html.count("<img "), html.count("<video ")) == expected
    for args in (["--media", "all", "--media-start", "2026-02-30"], ["--media-sender", "X"],
                 ["--single-file", "--format", "json"], ["--media", "all", "--with-media"]):
        with pytest.raises(SystemExit):
            run("invalid.json", *args)
    assert not (tmp_path / "invalid.json").exists()


def test_failure_preserves_previous_html_and_removes_stage(win_backend, tmp_path, monkeypatch):
    row = video_row()
    video = tmp_path / "clip.mp4"
    video.write_bytes(MP4)
    slot = archive([row])["messages"][0]["attachments"][0]
    output = tmp_path / "demo.html"
    output.write_bytes(b"old")
    before = set(tmp_path.iterdir())

    def interrupted(*args):
        raise OSError("interrupted")

    monkeypatch.setattr(chat_archive, "media_markup", interrupted)
    with pytest.raises(OSError):
        page(tmp_path, [row], mapping={slot["id"]: (video,)})
    assert output.read_bytes() == b"old"
    assert set(tmp_path.iterdir()) == before


def test_missing_or_wrong_kind_never_embeds(win_backend, tmp_path):
    row = video_row()
    slot = archive([row])["messages"][0]["attachments"][0]
    incorrect = tmp_path / "spoofed.mp4"
    incorrect.write_bytes(PNG)
    for paths, state in [((incorrect,), "unreadable"), ((tmp_path / "missing",), "missing"),
                         ((incorrect, tmp_path / "another"), "ambiguous")]:
        html, data = page(tmp_path, [row], mapping={slot["id"]: paths})
        assert "<video " not in html
        assert data["messages"][0]["attachments"][0]["status"] == state


@pytest.mark.parametrize(("name", "kind", "content"), [("演示.MP4", "video", MP4), ("界面.png", "image", PNG)],
                         ids=["mp4", "png"])
def test_saved_file_card_uses_explicit_mapping_only(win_backend, tmp_path, name, kind, content):
    body = f'<msg><appmsg><type>6</type><title>{name}</title></appmsg></msg>'
    row = {**video_row(), "local_type": 49, "msg_hex": body.encode().hex()}
    message = archive([row])["messages"][0]
    slot, = message["attachments"]
    assert slot["kind"] == kind and slot["source"] == "file"
    saved = tmp_path / name
    saved.write_bytes(content)
    html, _ = page(tmp_path, [row], mapping={slot["id"]: (saved,)})
    assert name in html and f"data:{kind}/" in html
