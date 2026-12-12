from datetime import datetime
from html import escape
import json
from pathlib import Path
import sqlite3
import sys
import time

import pytest

import appmsg
import chat_archive
from conftest import SAMPLE_TABLE, SAMPLE_WXID
import db
import export_chat
import query


CONTACT = '<msg username="wxid_private" nickname="测试 &amp; 复核" bigheadimgurl="private-token"/>'
LOCATION = '<msg><location poiname="南区一号楼" label="示例路 21 号" x="31.11" y="121.11"/></msg>'
CALL = '<voipmsg><VoIPBubbleMsg><msg>通话时长 01:23</msg><roomid>private-token</roomid></VoIPBubbleMsg></voipmsg>'
VOICE = '<msg><voicemsg length="67890" voicelength="1630" aeskey="private-token"/></msg>'
VIDEO = '<msg><videomsg playlength="37" cdnvideourl="private-token"/></msg>'
STICKER = '<msg><emoji desc="已收到" cdnurl="private-token"/></msg>'
FILE = ('<msg><appmsg><type>6</type><title>计划.xlsx</title>'
        '<appattach><fileext>xlsx</fileext><totallen>2048</totallen>'
        '<attachid>private-token</attachid></appattach></appmsg></msg>')


def _row(code, xml):
    encoded = xml.encode().hex()
    return {"local_type": code, "server_id": 1, "message_hex": encoded,
            "msg_hex": encoded, "create_time": 1700000000}


@pytest.mark.parametrize(("code", "xml", "kind", "expected", "metadata"), [
    (42, CONTACT, "contact", "测试 & 复核", {"nickname": "测试 & 复核"}),
    ((2 << 32) | 48, LOCATION, "location", "南区一号楼 · 示例路 21 号", {"name": "南区一号楼", "address": "示例路 21 号"}),
    (50, CALL, "call", "通话时长 01:23", {"status": "通话时长 01:23"}),
    (50, "对方已取消", "call", "对方已取消", {"status": "对方已取消"}),
    (34, VOICE, "audio", "1.63 秒", {"duration_ms": 1630}),
    (43, VIDEO, "video", "37 秒", {"duration_ms": 37000}),
    (47, STICKER, "sticker", "已收到", {"description": "已收到"}),
])
def test_read_export_and_archive_agree_on_visible_details(code, xml, kind, expected, metadata):
    row = _row(code, "wxid_test:\n" + xml if xml.startswith("<") else xml)
    result = query._fmt_msg(row)
    line = export_chat.format_row(row)
    assert expected in result["content"] and expected in line
    assert expected in query._searchable_text(row)
    archive = chat_archive._record("example", _row(code, xml), "example", {"1": "文字稿"}, False)
    assert archive["type"] == kind
    assert result["details"] == archive["details"] == metadata
    if kind == "audio":
        assert archive["body"] == "文字稿"
        assert "文字稿" in export_chat.format_row(row, voice_map={"1": "文字稿"})
    if kind == "call":
        assert result["event"] == archive["event"] == "call"
    page = chat_archive._render_message(archive)
    assert escape(expected) in page
    rendered = json.dumps([result, line, archive, page], ensure_ascii=False)
    assert all(marker not in rendered for marker in ("private-token", "wxid_private", "31.11", "<voipmsg"))


@pytest.mark.parametrize("code", [34, 42, 43, 47, 48, 50])
def test_broken_or_unknown_xml_degrades_to_a_typed_label(code):
    row = _row(code, '<msg><bad secret="private-token">')
    assert "private-token" not in export_chat.format_row(row)
    assert "private-token" not in query._fmt_msg(row)["content"]
    archived = chat_archive._record("", row, "demo", {}, False)
    assert archived["type"] != "unknown"
    assert "private-token" not in chat_archive._render_message(archived)


@pytest.mark.parametrize(("code", "content", "visible"), [
    (3, '<msg><img aeskey="private-token"/></msg>', "[图片]"),
    (48, LOCATION, "南区一号楼"),
    (49, FILE, "[文件] 计划.xlsx"),
    (50, CALL, "通话时长 01:23"),
    (1, "1 < 2\n<msg>原文</msg>", "1 < 2\n<msg>原文</msg>"),
])
def test_nontext_quotes_keep_reply_separate_and_hide_transport_xml(code, content, visible):
    xml = ('<msg><appmsg><type>57</type><title>明白</title><refermsg>'
           f'<type>{code}</type><fromusr>wxid_private</fromusr><displayname>同事</displayname>'
           f'<content>{escape(content)}</content></refermsg></appmsg></msg>')
    result = chat_archive._record("", _row(49, xml), "demo", {}, False)
    assert result["body"] == "明白"
    assert result["quote"]["sender_name"] == "同事"
    assert visible in result["quote"]["body"]
    assert "private-token" not in query._fmt_msg(_row(49, xml))["content"]
    assert "private-token" not in str(result)


def _forwarded():
    record = (
        '<recordinfo><datalist><dataitem datatype="3"><sourcename>甲</sourcename></dataitem>'
        '<dataitem datatype="4"><datatitle>录像</datatitle></dataitem>'
        '<dataitem datatype="5"><weburlitem><title>说明</title><link>https://example.org/guide</link></weburlitem></dataitem>'
        '<dataitem datatype="6"><locitem><poiname>楼下</poiname><label>东门</label></locitem></dataitem>'
        '<dataitem datatype="8"><datatitle>转发文件.pdf</datatitle><datasize>4096</datasize>'
        '<cdndatakey>private-token</cdndatakey></dataitem>'
        '<dataitem datatype="98"><unknown>private-token</unknown></dataitem>'
        '<dataitem datatype="2"><sourcename>乙</sourcename></dataitem></datalist></recordinfo>'
    )
    return f'<msg><appmsg><type>19</type><title>工作记录</title><recorditem>{escape(record)}</recorditem></appmsg></msg>'


def test_immediate_forwarded_items_keep_original_image_slot_and_file_details():
    row = _row(49, _forwarded())
    result = chat_archive._record("", row, "demo", {}, False)
    items = result["forwarded_items"]
    assert [item["type"] for item in items] == ["audio", "video", "link", "location", "file", "unknown", "image"]
    assert result["attachments"][0]["record_index"] == 7
    assert "4.0 KB" in items[4]["body"]
    assert "[未解析的转发条目]" in chat_archive._render_message(result)
    assert items == appmsg.read_forwarded_items(_forwarded())
    for output in [query._fmt_msg(row)["content"], export_chat.format_row(row), chat_archive._render_message(result)]:
        assert all(s in output for s in ("转发文件.pdf", "https://example.org/guide", "东门", "录像", "[语音]"))
        assert "private-token" not in output
    file_record = chat_archive._record("", _row(49, FILE), "demo", {}, False)
    assert file_record["details"] == {"file_name": "计划.xlsx", "file_ext": "xlsx", "file_size": 2048}
    assert "2.0 KB" in file_record["body"] and "private-token" not in str(file_record)


def test_full_cli_routes_and_event_filter_on_synthetic_chat(win_backend, monkeypatch, tmp_path):
    monkeypatch.setattr(export_chat.message, "has_zstd_decoder", lambda: True)
    now = int(time.time()) - 60
    samples = [(42, CONTACT), (48, LOCATION), (50, CALL), (43, VIDEO), (34, VOICE),
               (47, STICKER), (49, _forwarded()), (49, FILE), (42, '<msg nickname="&lt;script&gt;"/>')]
    with sqlite3.connect(Path(db.find_data_dir()) / "message" / "message_0.db") as con:
        con.executemany(
            f"INSERT INTO {SAMPLE_TABLE} VALUES (?, ?, ?, ?, 1, ?)",
            [(n, n + 1000, now + n, code, body) for n, (code, body) in enumerate(samples, start=10)],
        )
    db.reset_caches()
    assert query.search("名片", days=1)["count"] == 2
    assert query.search("南区一号楼", days=1)["count"] == 1
    assert query.search("转发文件.pdf", days=1)["count"] == 1
    assert query.system_events(event="通话", days=1)["by_event"] == {"call": 1}
    assert "通话时长" in query._human("summary", query.summary(days=1))
    for fmt, suffix in [("txt", "txt"), ("markdown", "md"), ("html", "html"), ("rich-html", "html"), ("json", "json")]:
        path = tmp_path / f"result-{fmt}.{suffix}"
        monkeypatch.setattr(sys, "argv", [
            "export_chat.py", SAMPLE_WXID, "--no-transcribe", "--start", str(datetime.fromtimestamp(now).date()),
            "--end", str(datetime.fromtimestamp(now + 60).date()), "--format", fmt, "-o", str(path),
        ])
        export_chat.main()
        text = path.read_text(encoding="utf-8")
        assert "南区一号楼" in text and "转发文件" in text and "通话时长" in text
        assert "private-token" not in text and "wxid_private" not in text
        if suffix == "html":
            assert "<script>" not in text and "&lt;script&gt;" in text
        if fmt == "rich-html":
            assert "图片清单" in text and "暂无语音转写" in text
            assert text.count("<article ") == len(samples)
        if fmt == "json":
            assert len(json.loads(text)["messages"]) == len(samples)
