#!/usr/bin/env python3
"""导出微信聊天记录。

Usage:
    python3 export_chat.py <contact>                              # 全部历史
    python3 export_chat.py <contact> --year 2026 [-o ~/Desktop/out.txt]
    python3 export_chat.py <contact> --start 2026-01-01 --end 2026-06-03
"""

import sys
import os
import argparse
import json
import platform
from datetime import datetime, timedelta
from pathlib import Path

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, SKILL_DIR)

import appmsg  # noqa: E402
import chat_archive  # noqa: E402
import contacts  # noqa: E402
import db  # noqa: E402
import message  # noqa: E402
from media_selection import MediaSelection, add_media_options, load_media_map  # noqa: E402

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _hf_hub_cache() -> str:
    if os.environ.get("HF_HUB_CACHE"):
        return os.path.expanduser(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return os.path.join(os.path.expanduser(os.environ["HF_HOME"]), "hub")
    return os.path.expanduser("~/.cache/huggingface/hub")


def model_cached(system: str | None = None) -> bool:
    """Return whether the platform's large-v3 model is already local."""
    system = system or platform.system()
    folder = (
        "models--mlx-community--whisper-large-v3-mlx"
        if system == "Darwin"
        else "models--Systran--faster-whisper-large-v3"
    )
    return os.path.isdir(os.path.join(_hf_hub_cache(), folder))


def _open_private_text(path: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "w", encoding="utf-8")


def _get_my_rowid(db_path: str) -> int | None:
    """Return my Name2Id rowid for this specific DB, or None if not found."""
    my_wxid = db.get_my_wxid()
    rows = db.query(db_path, f"SELECT rowid FROM Name2Id WHERE user_name='{my_wxid}';")
    if rows:
        try:
            return int(rows[0].get("rowid", ""))
        except (ValueError, TypeError):
            pass
    return None


def fetch(table, db_paths, since_dt, until_dt):
    since = int(since_dt.timestamp())
    until = int(until_dt.timestamp())
    rows = []
    n = len(db_paths)
    for i, db_path in enumerate(db_paths, 1):
        tag = os.path.basename(db_path)
        tables = db.query_raw(db_path, "SELECT name FROM sqlite_master WHERE type='table';")
        if table not in {t.strip() for t in tables}:
            print(f"[{i}/{n}] {tag}: 无此会话", file=sys.stderr)
            continue
        my_rowid = _get_my_rowid(db_path)
        is_me_expr = f"CASE WHEN m.real_sender_id={my_rowid} THEN '1' ELSE '0' END" \
                     if my_rowid is not None else "'0'"
        # Resolve sender wxid via this DB's own Name2Id (rowid is DB-local,
        # never share across DBs — see is_me / cross-DB rowid collision).
        batch = db.query(
            db_path,
            f"SELECT m.local_id, m.server_id, m.create_time, m.local_type, m.real_sender_id, "
            f"hex(m.message_content) as msg_hex, "
            f"{is_me_expr} as is_me, "
            f"n.user_name as sender_wxid "
            f"FROM {table} m "
            f"LEFT JOIN Name2Id n ON n.rowid = m.real_sender_id "
            f"WHERE m.create_time >= {since} AND m.create_time < {until} "
            f"ORDER BY m.create_time ASC;",
        )
        for r in batch:
            r["_db"] = db_path
        rows.extend(batch)
        print(f"[{i}/{n}] {tag}: {len(batch)} 条", file=sys.stderr)
    return rows


def _decode_msg(hex_str: str) -> str:
    return message.decode_message_hex(hex_str)


def format_row(row, voice_map=None, is_group=False, my_name="我", peer_name="对方"):
    ts = message.format_time(row.get("create_time", "0"))
    type_key = message.normalize_type(row.get("local_type", ""))
    hex_str = row.get("msg_hex") or ""

    # Determine speaker label (is_me + sender_wxid resolved per-DB in fetch())
    if row.get("is_me") == "1":
        direction = f"[{my_name}]"
    elif is_group:
        wxid = row.get("sender_wxid") or ""
        direction = f"[{contacts.resolve_nickname(wxid)}]" if wxid else "[对方]"
    else:
        direction = f"[{peer_name}]"

    if type_key in ("10000", "10002"):
        try:
            content = _decode_msg(hex_str)
        except Exception:
            content = ""
        system = message.parse_system_message(
            content,
            default_event="recall" if type_key == "10002" else "",
        )
        suffix = f" {system['text']}" if system["text"] else ""
        return f"[{ts}] [系统·{system['label']}]{suffix}"
    if type_key == "3":
        return f"[{ts}] {direction} [Image]"
    if type_key in appmsg.DIRECT_TYPES:
        try:
            content = _decode_msg(hex_str)
        except (ValueError, RuntimeError, OSError):
            content = ""
        direct = appmsg.parse_direct_message(type_key, content)
        label = {"34": "Audio", "43": "Video", "47": "Sticker"}.get(type_key, direct["label"])
        result = f"[{ts}] {direction} [{label}] {direct['summary']}".rstrip()
        sid = str(row.get("server_id", ""))
        if type_key == "34" and voice_map and sid in voice_map:
            result += f" → {voice_map[sid]}"
        return result

    if type_key == "49":
        try:
            xml = _decode_msg(hex_str)
            parsed = appmsg.parse_app_message(xml, row.get("local_type", ""))
            details = parsed["summary"].replace("\n", " ")
            for item in parsed.get("forwarded_items", []):
                details += "\n    " + appmsg.format_forwarded_item(item).replace("\n", "\n    ")
            suffix = f" {details}" if details else ""
            return f"[{ts}] {direction} [{parsed['label']}]{suffix}"
        except Exception:
            return f"[{ts}] {direction} [分享卡片]"

    try:
        text = _decode_msg(hex_str)
    except Exception:
        text = ""
    return f"[{ts}] {direction} {text.replace(chr(10), ' ')}"


def transcribe_voices(voice_rows):
    server_ids = [r.get("server_id", "") for r in voice_rows
                  if r.get("server_id") and r.get("server_id") != "0"]
    if not server_ids:
        return {}
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    try:
        import transcribe_db
        return transcribe_db.transcribe_server_ids(server_ids)
    except Exception as e:
        print(f"语音转写失败（{e}），语音标注为 [Audio]", file=sys.stderr)
        return {}


def main():
    parser = argparse.ArgumentParser(description="导出微信聊天记录")
    parser.add_argument("contact", help="联系人名称/备注/wxid")
    parser.add_argument("--year", type=int, help="导出整年")
    parser.add_argument("--start", help="开始日期 YYYY-MM-DD（默认不限）")
    parser.add_argument("--end", help="结束日期 YYYY-MM-DD，含当天（默认今天）")
    parser.add_argument("-o", "--output", help="输出路径，默认 ~/Desktop/<contact>_<range>.txt")
    add_media_options(parser)
    parser.add_argument("--transcribe", action="store_true", help="强制转写语音（即使模型未安装也尝试，触发首次下载）")
    parser.add_argument("--no-transcribe", action="store_true", help="禁用语音转写（即使模型已安装也保留 [Audio]）")
    parser.add_argument("--voice-map", help="复用已有转写 JSON（server_id→文本），跳过重新转写")
    parser.add_argument("--with-media", action="store_true", help="导出图片媒体清单及可读取的本地图片，给聊天记录添加相对链接")
    parser.add_argument("--format", choices=["txt", "markdown", "html", "rich-html", "json"],
                        help="rich-html 按日期分组展示引用和转发，json 输出结构化记录。默认按 .md/.html 扩展名判断，其余为 TXT")
    args = parser.parse_args()

    try:
        selection = MediaSelection.from_args(args)
    except ValueError as error:
        parser.error(str(error))
    structured = (args.format in {"json", "rich-html"} or args.media_map is not None
                  or args.media is not None or args.single_file)
    if structured:
        suffix = Path(args.output or "").suffix.lower()
        structured_format = args.format or ("html" if suffix in {".html", ".htm"} else None)
        if structured_format == "rich-html":
            structured_format = "html"
        if structured_format not in {"json", "html"}:
            parser.error("媒体筛选仅用于 JSON 或 HTML 导出")
        if args.single_file and structured_format != "html":
            parser.error("--single-file 仅用于 HTML")
        if args.with_media:
            parser.error("--with-media 仅用于按本地索引关联的 TXT、Markdown 或 HTML 导出")
        allowed = {".json"} if structured_format == "json" else {".html", ".htm"}
        if suffix not in allowed:
            parser.error(f"{structured_format} 结构化导出需要指定相应扩展名的 --output")
        output = Path(args.output).expanduser()
        if not output.parent.is_dir():
            parser.error("输出目录不存在")
        media_map_file = args.media_map.expanduser() if args.media_map is not None else None
        if media_map_file is not None and output.resolve() == media_map_file.resolve():
            parser.error("导出和媒体映射必须使用不同文件")
        try:
            media_map = load_media_map(media_map_file)
            if any(output.resolve() == path.resolve() for paths in media_map.values() for path in paths):
                parser.error("导出不能覆盖媒体原件")
        except (OSError, ValueError) as error:
            parser.error(f"媒体映射不可用：{error}")

    if not message.has_zstd_decoder():
        print(
            "⚠️  zstd 不可用：压缩消息（引用/链接/部分文本）将全部退化为 [Link]。\n"
            f"    当前解释器: {sys.executable}\n"
            "    安装依赖：\n"
            f"      {sys.executable} -m pip install zstandard",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.year:
        start_dt = datetime(args.year, 1, 1)
        end_dt = datetime(args.year + 1, 1, 1)
    else:
        start_dt = datetime.strptime(args.start, "%Y-%m-%d") if args.start \
                   else datetime(2010, 1, 1)
        end_dt = (datetime.strptime(args.end, "%Y-%m-%d") if args.end
                  else datetime.now()) + timedelta(days=1)
    if structured and start_dt >= end_dt:
        parser.error("开始日期必须早于结束边界")

    name2id = db.get_name2id()
    matched = contacts.find_contact(args.contact, name2id)
    if not matched:
        print(f"未找到匹配 '{args.contact}' 的联系人", file=sys.stderr)
        sys.exit(1)
    if len(matched) > 1:
        print(f"匹配不唯一 ({len(matched)} 个)，请使用具体 wxid 选择:", file=sys.stderr)
        for _, wxid, display in matched[:10]:
            print(f"  {display} (wxid: {wxid})", file=sys.stderr)
        sys.exit(1)

    table, wxid, display = matched[0]
    is_group = "@chatroom" in wxid or "@openim" in wxid
    db_paths = db.get_message_dbs()

    account = db.get_my_wxid()
    my_name = contacts.resolve_nickname(account)
    peer_name = contacts.resolve_nickname(wxid) if not is_group else "对方"

    all_rows = fetch(table, db_paths, start_dt, end_dt)

    seen = set()
    deduped = []
    for r in all_rows:
        key = (r.get("_db"), r.get("local_id"))
        if key[1] and key not in seen:
            seen.add(key)
            deduped.append(r)
    deduped.sort(key=lambda r: int(r.get("create_time", "0") or "0"))

    voice_map = {}
    voice_rows = [r for r in deduped if message.normalize_type(r.get("local_type", "")) == "34"]
    if voice_rows:
        print(f"\n检测到 {len(voice_rows)} 条语音消息", file=sys.stderr)
        if args.voice_map:
            with open(os.path.expanduser(args.voice_map), encoding="utf-8") as f:
                voice_map = json.load(f)
            print(f"复用转写缓存 {len(voice_map)} 条", file=sys.stderr)
        elif args.no_transcribe:
            print("--no-transcribe：跳过转写，语音保留 [Audio]", file=sys.stderr)
        elif args.transcribe or model_cached():
            # 默认：模型已安装即自动转写（--transcribe 强制，--no-transcribe 关闭）
            why = "--transcribe 指定" if args.transcribe else "检测到转写模型，默认开启转写"
            print(f"{why}，从 VoiceInfo 直取并用 whisper 转写...", file=sys.stderr)
            voice_map = transcribe_voices(voice_rows)
        else:
            print(
                "⚠️  未检测到语音转写模型（whisper-large-v3-mlx，约 3GB）。\n"
                "    本次保留 [Audio]。装好后导出会自动转写；\n"
                "    立即安装并转写：重跑并加 --transcribe（首次自动下载模型）。",
                file=sys.stderr,
            )

    if structured:
        archive = chat_archive.build_archive(
            all_rows, account=account, conversation=wxid, display=display,
            since=start_dt, until=end_dt, voice_map=voice_map,
        )
        try:
            chat_archive.write_archive(archive, output, structured_format, media_map, selection=selection,
                                       raw_rows=all_rows, conversation=wxid)
        except (OSError, ValueError) as error:
            parser.error(f"无法生成导出文件：{error}")
        print(f"\n导出完成: {output} ({len(archive['messages'])} 条)", file=sys.stderr)
        return

    if args.output:
        out = os.path.expanduser(args.output)
    else:
        slug = args.contact.replace("/", "_").replace(" ", "_")
        if args.year:
            label = str(args.year)
        elif args.start or args.end:
            label = f"{args.start or 'begin'}_{args.end or 'now'}"
        else:
            label = "all"
        extension = {'markdown': 'md', 'html': 'html'}.get(args.format, 'txt')
        out = os.path.expanduser(f"~/Desktop/{slug}_{label}.{extension}")

    import transcript_render
    output_format = args.format or {'.md': 'markdown', '.html': 'html', '.htm': 'html'}.get(Path(out).suffix.lower(), 'txt')
    assets = {}
    if args.with_media:
        import media_manifest
        manifest = media_manifest.export_images(deduped, wxid, table, out)
        manifest_path = str(Path(out).with_suffix('.media.json'))
        media_manifest.write_manifest(manifest_path, manifest)
        assets = {(e['message']['shard'], str(e['message']['local_id'])): e for e in manifest['entries']}
        print(f"媒体清单: {manifest_path}", file=sys.stderr)
        if manifest.get('assets_directory'):
            print(f"媒体目录: {Path(out).parent / manifest['assets_directory']}", file=sys.stderr)
        counts = {status: sum(e['status'] == status for e in manifest['entries'])
                  for status in ('resolved', 'not_found', 'encrypted_unsupported')}
        print(f"图片：已关联 {counts['resolved']}，未找到 {counts['not_found']}，"
              f"仍加密 {counts['encrypted_unsupported']}", file=sys.stderr)
    header = (f"=== 与 {display} 的对话 ===\n"
              f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
              f"消息范围: {start_dt.strftime('%Y-%m-%d')} ~ {(end_dt - timedelta(days=1)).strftime('%Y-%m-%d')}\n"
              f"共 {len(deduped)} 条消息\n")
    def rendered_messages():
        for row in deduped:
            key = ('message/' + Path(row['_db']).name, str(row['local_id']))
            yield format_row(row, voice_map, is_group, my_name, peer_name), assets.get(key)
    with _open_private_text(out) as f:
        f.writelines(transcript_render.render(header, rendered_messages(), output_format))

    print(f"\n导出完成: {out} ({len(deduped)} 条)", file=sys.stderr)


if __name__ == "__main__":
    main()
