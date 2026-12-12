"""Create a private, offline WeChat export with selected local pictures and videos."""

import json
import shutil
from contextlib import nullcontext
from datetime import datetime
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote
from uuid import uuid4

import appmsg
import contacts
import message
from archive_sources import stage_direct_media
from media_manifest import write_manifest
from media_selection import (
    MediaSelection,
    load_media_map,  # noqa: F401  (public compatibility import)
    media_markup,
    stage_media,
)

_MESSAGES = {
    "1": "text",
    "3": "image",
    **{code: kind for code, (kind, _) in appmsg.DIRECT_TYPES.items()},
    "10000": "system",
    "10002": "system",
}
_LABELS = {
    **{kind: label for kind, label in appmsg.APP_MESSAGE_TYPES.values()},
    **{kind: label for kind, label in appmsg.DIRECT_TYPES.values()},
    "image": "图片", "system": "系统消息", "unknown": "未识别消息", "app_message": "分享卡片",
}
_ATTACHMENT_LABELS = {
    "missing": "未找到图片",
    "ambiguous": "匹配到多个候选图片",
    "unreadable": "无法读取图片",
    "excluded": "未选入图片",
}


def _id(kind, *values):
    encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{kind}_{sha256(encoded).hexdigest()[:32]}"


def _source_id(conversation_id, row):
    server_id = str(row.get("server_id") or "0")
    if server_id != "0":
        return _id("message", conversation_id, "server", server_id)
    shard = Path(row.get("_db") or "").name
    return _id("message", conversation_id, "local", shard, str(row.get("local_id") or ""))


def _iso_time(timestamp):
    return datetime.fromtimestamp(int(timestamp)).astimezone().isoformat(timespec="seconds")


def _visible_name(name, identity=""):
    if not name or name == identity or name.startswith("wxid_") or name.endswith(("@chatroom", "@openim")):
        return ""
    if identity and name == f"群聊({identity.split('@', 1)[0]})":
        return ""
    return name


def _resolved_name(wxid):
    return _visible_name(contacts.resolve_nickname(wxid), wxid) if wxid else ""


def _quote_name(content):
    display, identities = appmsg.read_quote_sender_hints(content)
    if display not in identities and _visible_name(display):
        return display
    for identity in identities:
        if identity.endswith(("@chatroom", "@openim")):
            continue
        name = _resolved_name(identity)
        if name:
            return name
    return "未识别发送者"


def _sender(account, row, kind):
    if kind == "system":
        return {"id": None, "name": "系统"}
    wxid = account if row.get("is_me") == "1" else row.get("sender_wxid")
    if wxid:
        return {"id": _id("sender", account, wxid), "name": _resolved_name(wxid) or "未识别发送者"}
    real_id = str(row.get("real_sender_id") or "")
    shard = Path(row.get("_db") or "").name
    sender_id = _id("sender", account, "local", shard, real_id) if real_id else None
    return {"id": sender_id, "name": "未识别发送者"}


def _attachment(message_id, source, item=None, *, kind="image"):
    record_index = item["record_index"] if item is not None else None
    slot_id = _id("attachment", message_id, source, record_index)
    attachment = {"id": slot_id, "kind": kind, "source": source, "status": "missing"}
    if item is not None:
        attachment.update({field: item[field] for field in ("record_index", "sender_name", "source_time")})
    return attachment


def build_archive(rows, *, account, conversation, display, since, until, voice_map):
    conversation_id = _id("conversation", account, conversation)
    is_group = conversation.endswith(("@chatroom", "@openim"))
    conversation_name = _visible_name(display, conversation) or ("未命名群聊" if is_group else "未命名会话")
    archive = {
        "schema_version": 1,
        "conversation": {"id": conversation_id, "name": conversation_name},
        "range": {"start": _iso_time(since.timestamp()), "end_exclusive": _iso_time(until.timestamp())},
        "messages": [],
    }
    seen = set()
    identified = [(_source_id(conversation_id, row), row) for row in rows]
    identified.sort(key=lambda pair: (int(pair[1]["create_time"]), pair[0]))
    for message_id, row in identified:
        if message_id in seen:
            continue
        seen.add(message_id)
        archive["messages"].append(_record(account, row, message_id, voice_map, is_group))
    return archive


def _record(account, row, message_id, voice_map, is_group):
    raw_type = row.get("local_type")
    type_code = message.normalize_type(raw_type)
    kind = _MESSAGES.get(type_code, "unknown")
    result = {
        "id": message_id,
        "sent_at": _iso_time(row["create_time"]),
        "sender": _sender(account, row, kind),
        "type": kind,
        "body": "",
        "attachments": [],
    }
    if kind == "image":
        result["attachments"].append(_attachment(message_id, "direct"))
        return result
    if kind == "video":
        result["attachments"].append(_attachment(message_id, "direct", kind="video"))
    if kind == "audio":
        result["body"] = voice_map.get(str(row.get("server_id")), "")
    if kind == "unknown" and type_code != "49":
        return result

    try:
        body = message.decode_message_hex(row.get("msg_hex"), strip_sender_prefix=False)
    except (ValueError, RuntimeError, OSError):
        result["content_status"] = "unreadable"
        return result
    source_sender = row.get("sender_wxid")
    if is_group and source_sender:
        for separator in (":\r\n", ":\n", ": "):
            prefix = source_sender + separator
            if body.startswith(prefix):
                body = body[len(prefix):]
                break
    if type_code in appmsg.DIRECT_TYPES:
        direct = appmsg.parse_direct_message(type_code, body)
        if direct["details"]:
            result["details"] = direct["details"]
        if kind not in {"audio", "video"}:
            result["body"] = direct["summary"]
        if kind == "call":
            result["event"] = "call"
    elif kind == "system":
        system = message.parse_system_message(body, default_event="recall" if type_code == "10002" else "")
        result.update(body=system["text"], event=system["event"])
    elif type_code == "49":
        parsed = appmsg.parse_app_message(body, raw_type)
        result.update(type=parsed["kind"], body=parsed["title"] or parsed["description"] or parsed["label"])
        if parsed["kind"] == "quote":
            result["quote"] = {"sender_name": _quote_name(body), "body": parsed["quoted_content"]}
        if parsed["kind"] == "chat_history":
            items = parsed["forwarded_items"]
            for item in items:
                name = item["sender_name"]
                item["sender_name"] = _visible_name(name) or _resolved_name(name)
            result["forwarded_items"] = items
            result["attachments"].extend(
                _attachment(message_id, "forwarded", item, kind=media_kind)
                for media_kind in ("image", "video") for item in items if item["type"] == media_kind
            )
        if parsed["kind"] not in {"quote", "chat_history"}:
            result["body"] = parsed["summary"] or parsed["label"]
        if parsed["kind"] == "file":
            result["details"] = {k: parsed[k] for k in ("file_name", "file_ext", "file_size") if parsed[k]}
            extension = (parsed["file_ext"] or Path(parsed["file_name"] or "").suffix).lstrip(".").lower()
            if extension in {"mp4", "m4v", "webm", "jpg", "jpeg", "png", "gif", "webp"}:
                media_kind = "video" if extension in {"mp4", "m4v", "webm"} else "image"
                result["attachments"].append(_attachment(message_id, "file", kind=media_kind))
    else:
        result["body"] = body
    return result


def _write_private(path, parts):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.writelines(parts)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _prepare_media(archive, media_map, directory, selection, raw_rows, conversation):
    sources = {}
    if selection.mode not in (None, "none"):
        for raw in raw_rows:
            sources.setdefault(_source_id(archive["conversation"]["id"], raw), raw)
    automatic = []
    matched = set()
    for row in archive["messages"]:
        for slot in row["attachments"]:
            slot_id = slot["id"]
            slot.pop("path", None)
            slot.pop("reason", None)
            paths = media_map.get(slot_id, ())
            if paths:
                matched.add(slot_id)
            if not selection.allows(slot["kind"]) or not selection.matches(
                row["sender"]["name"], row["sender"]["id"], row["sent_at"], row["id"], slot_id
            ):
                slot.update(status="excluded", reason="selection")
            elif len(paths) == 1:
                slot.update(stage_media(paths[0], directory, slot_id, slot["kind"], selection))
            elif paths:
                slot.update(status="ambiguous", reason="multiple_mapped_candidates")
            elif slot["source"] == "direct" and row["id"] in sources:
                automatic.append((sources[row["id"]], slot))
            else:
                slot.update(status="missing", reason="no_mapping")
    if automatic:
        stage_direct_media(automatic, conversation, directory, selection)
    archive["assets_directory"] = directory.name if directory.is_dir() and any(directory.iterdir()) else None
    archive["unmatched_mapping_count"] = len(media_map.keys() - matched)


def write_archive(archive, output, export_format, media_map, *, selection=None, raw_rows=(), conversation=None):
    selection = selection or MediaSelection()
    if selection.single_file and export_format != "html":
        raise ValueError("--single-file 仅用于 HTML")
    export_id = uuid4().hex[:12]
    manifest_path = output.with_name(f"{output.stem}.media-{export_id}.json")
    staging = TemporaryDirectory(prefix=".chat-", dir=output.parent) if selection.single_file else nullcontext()
    with staging as temporary:
        root = Path(temporary) if temporary else output.parent
        directory = root / f"{output.stem}.assets-{export_id}"
        published = False
        try:
            _prepare_media(archive, media_map, directory, selection, raw_rows, conversation)
            if export_format == "html" and selection.single_file:
                _write_private(output, _html_parts(archive, None, root))
                archive["assets_directory"] = None
                for row in archive["messages"]:
                    for slot in row["attachments"]:
                        if slot.pop("path", None):
                            slot["embedded"] = True
            elif export_format == "html":
                manifest = {key: value for key, value in archive.items() if key != "messages"}
                manifest["attachments"] = [
                    {"message_id": row["id"], "sent_at": row["sent_at"], **slot}
                    for row in archive["messages"] for slot in row["attachments"]
                ]
                write_manifest(manifest_path, manifest)
                _write_private(output, _html_parts(archive, manifest_path.name))
            else:
                write_manifest(output, archive)
            published = True
        finally:
            if not published:
                manifest_path.unlink(missing_ok=True)
            if not temporary and directory.is_dir() and (not published or not any(directory.iterdir())):
                shutil.rmtree(directory)


def _attachment_parts(attachment, inline_root):
    if attachment["status"] == "resolved":
        yield "<figure>"
        yield from media_markup(attachment["kind"], attachment["path"], inline_root)
        yield "</figure>"
        return
    label = _ATTACHMENT_LABELS[attachment["status"]]
    if attachment["kind"] == "video":
        label = label.replace("图片", "视频")
    if attachment.get("reason") == "size_limit":
        label += " · 超过大小上限"
    if inline_root is None and attachment["status"] != "excluded":
        yield (f'<details class="attachment-status"><summary>{label}</summary>'
               f'<code>{escape(attachment["id"])}</code></details>')
    else:
        yield f'<p class="attachment-status">{label}</p>'


def _message_parts(row, inline_root=None):
    name = escape(row["sender"]["name"])
    sent_at = escape(row["sent_at"])
    clock = escape(row["sent_at"][11:19])
    label = _LABELS.get(row["type"], "")
    duration = row.get("details", {}).get("duration_ms")
    if duration:
        label += f" · {duration / 1000:g} 秒"
    badge = f'<span class="label">{escape(label)}</span>' if label else ""
    yield (f'<article id="{escape(row["id"])}"><header><b>{name}</b>{badge}'
           f'<time datetime="{sent_at}">{clock}</time></header>')
    if row["body"]:
        yield f'<div class="text">{escape(row["body"])}</div>'
    if row.get("quote"):
        quoted = row["quote"]
        yield f'<blockquote class="text">{escape(quoted["sender_name"])}\n{escape(quoted["body"])}</blockquote>'
    if row.get("forwarded_items"):
        slots = {attachment["record_index"]: attachment for attachment in row["attachments"]}
        for item in row["forwarded_items"]:
            attribution = escape(f'{item["sender_name"]} {item["source_time"]}'.strip())
            yield f'<blockquote class="text"><small>{attribution}</small><div>'
            slot = slots.get(item["record_index"])
            if item["type"] != "image":
                yield escape(item["body"] or "[未解析的转发条目]")
            if slot:
                yield from _attachment_parts(slot, inline_root)
            yield "</div></blockquote>"
    else:
        for attachment in row["attachments"]:
            yield from _attachment_parts(attachment, inline_root)
    if row.get("content_status") == "unreadable":
        yield '<div class="status">正文无法读取</div>'
    elif not row["body"] and row["type"] == "audio":
        yield '<div class="status">暂无语音转写</div>'
    elif not row["body"] and not badge and not row.get("quote") and not row.get("forwarded_items"):
        yield '<div class="status">正文暂无可显示内容</div>'
    yield "</article>\n"


def _render_message(row):
    return "".join(_message_parts(row))


def _html_parts(archive, manifest_name, inline_root=None):
    title = escape(archive["conversation"]["name"])
    images = videos = 0
    for row in archive["messages"]:
        for slot in row["attachments"]:
            if slot["status"] == "resolved":
                images += slot["kind"] == "image"
                videos += slot["kind"] == "video"
    counts = f'{len(archive["messages"])} 条消息 · {images} 张图片 · {videos} 段视频'
    if manifest_name:
        counts += f' · <a href="{escape(quote(manifest_name), quote=True)}">图片清单及视频索引</a>'
    yield f'''<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file: data:; media-src 'self' file: data:; style-src 'unsafe-inline'">
<title>{title}</title>
<style>
  body {{ margin: 0; color: #192f2a; background: #f3f6f5; font: 1rem/1.65 system-ui, sans-serif; }}
  main {{ max-width: 45rem; margin: 2rem auto; padding: 0 1rem; overflow-wrap: anywhere; }}
  h1 {{ font-size: clamp(1.45rem,4vw,1.8rem); line-height: 1.35; margin: .3rem 0; }}
  main > p {{ color: #51685f; font-size: .9rem; margin: .5rem 0 1.75rem; }}
  h2 {{ display:flex; align-items:center; gap:.8rem; font-size:.82rem; color:#51685f; margin:1.6rem 0 .6rem; }}
  h2::after {{ content:""; height:1px; flex:1; background:#d2dfda; }}
  a {{ color: #14634e; text-underline-offset: .2em; }}
  article {{ background: white; border: 1px solid #dde5e1; border-radius: .7rem; margin: .55rem 0; padding: .85rem 1.1rem; }}
  header {{ display: flex; align-items: baseline; gap: .6rem; flex-wrap: wrap; font-size: .9rem; }}
  time, h2 {{ font-variant-numeric: tabular-nums; }}
  time {{ margin-left: auto; font-size: .82rem; }}
  time, small, .attachment-status, .status {{ color: #51685f; }}
  .status, .attachment-status {{ font-size: .85rem; margin: .4rem 0 0; }}
  .label {{ color: #116349; background: #e6f5ee; padding: .05rem .48rem; border-radius: .32rem; font-size: .79rem; }}
  .text {{ white-space: pre-wrap; margin-top: .4rem; }}
  blockquote {{ margin: .5rem 0 0; padding: .5rem .85rem; background: #f5f8f7; border-left: .18rem solid #8cb6a7; font-size: .94rem; }}
  figure {{ margin: .6rem 0 .15rem; }}
  img,video {{ display:block; max-width:100%; max-height:72vh; height:auto; border-radius:.45rem; }}
  video {{ width:100%; background:#192f2a; }}
  summary {{ cursor:pointer; }}
  :focus-visible {{ outline:3px solid #14634e; outline-offset:3px; }}
</style>
<main>
<h1>{title}</h1>
<p>{counts}</p>
'''
    day = None
    for row in archive["messages"]:
        if row["sent_at"][:10] != day:
            day = row["sent_at"][:10]
            yield f'<h2>{escape(day)}</h2>'
        yield from _message_parts(row, inline_root)
    yield "</main>\n</html>\n"
