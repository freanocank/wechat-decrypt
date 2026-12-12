"""Offline media selection and streaming HTML for standalone chat exporters."""

import base64
import hashlib
import json
import math
import os
import stat
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import quote

MEDIA_MODES = {"none": (), "images": ("image",), "videos": ("video",), "all": ("image", "video")}
MIME = {".jpg": "image/jpeg", ".gif": "image/gif", ".png": "image/png", ".webp": "image/webp",
        ".mp4": "video/mp4", ".webm": "video/webm"}


def add_media_options(parser):
    parser.add_argument("--media", choices=MEDIA_MODES, help="自动关联本地媒体，可选 none、images、videos、all（图片和视频）")
    parser.add_argument("--media-map", type=Path, help="将指定 ID 映射到已保存图片或视频的本地 JSON 文件")
    parser.add_argument("--media-sender", action="append", help="精确匹配发送人名称或 ID，可重复")
    parser.add_argument("--media-id", action="append", help="仅包含指定消息或附件的媒体，可重复")
    parser.add_argument("--media-start", help="仅筛选媒体，起始日期 YYYY-MM-DD")
    parser.add_argument("--media-end", help="仅筛选媒体，结束日期 YYYY-MM-DD，含当天")
    parser.add_argument("--media-max-mb", type=float, help="单个原文件大小上限，单位 MiB")
    parser.add_argument("--single-file", action="store_true", help="将选中的媒体直接写入 HTML，无需资源目录")


def _date(value):
    if value is not None and (len(value) != 10 or date.fromisoformat(value).isoformat() != value):
        raise ValueError("媒体日期需使用 YYYY-MM-DD")
    return value


class MediaSelection:
    def __init__(self, mode=None, *, senders=(), ids=(), start=None, end=None, max_mb=None, single_file=False):
        if mode is not None and mode not in MEDIA_MODES:
            raise ValueError("无效的媒体模式")
        self.mode = mode
        self.senders = frozenset(senders or ())
        self.ids = frozenset(ids or ())
        if any(not value.strip() for value in self.senders | self.ids):
            raise ValueError("媒体发送人和消息 ID 不能为空")
        self.start, self.end = _date(start), _date(end)
        if start and end and start > end:
            raise ValueError("媒体起始日期不能晚于结束日期")
        if max_mb is not None and not (math.isfinite(max_mb) and 1 <= max_mb * 1048576 < math.inf):
            raise ValueError("媒体大小上限必须为正数且至少为 1 字节")
        self.max_bytes = int(max_mb * 1048576) if max_mb is not None else None
        self.single_file = single_file

    @classmethod
    def from_args(cls, args):
        selection = cls(args.media, senders=args.media_sender, ids=args.media_id, start=args.media_start,
                        end=args.media_end, max_mb=args.media_max_mb, single_file=args.single_file)
        if args.media_map is None and args.media is None and any((
                selection.senders, selection.ids, selection.start, selection.end, selection.max_bytes)):
            raise ValueError("筛选媒体时请指定 --media 或 --media-map")
        if args.with_media and (args.media is not None or args.media_map is not None or args.single_file):
            raise ValueError("旧版 --with-media 需单独使用。导出图片和视频请使用 --media all")
        if args.media == "none" and args.media_map is not None:
            raise ValueError("--media none 不能同时指定 --media-map")
        return selection

    def allows(self, kind):
        return kind in MEDIA_MODES[self.mode or "all"]

    def matches(self, sender, sender_id, sent_at, *ids):
        day = sent_at[:10]
        if self.senders and sender not in self.senders and (sender_id is None or str(sender_id) not in self.senders):
            return False
        if self.ids and self.ids.isdisjoint(str(value) for value in ids):
            return False
        if (self.start or self.end) and len(day) != 10:
            return False
        return not ((self.start and day < self.start) or (self.end and day > self.end))


def _unique_json_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("媒体映射包含重复的 ID")
    return data


def load_media_map(path):
    if path is None:
        return {}
    path = Path(path).expanduser()
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_json_object)
    if not isinstance(data, dict) or any(not key.strip() for key in data):
        raise ValueError("媒体映射必须是 ID 到媒体路径的 JSON 对象")
    mapping = {}
    for slot_id, paths in data.items():
        paths = paths if isinstance(paths, list) else [paths]
        if not paths or any(not isinstance(item, str) or not item.strip() for item in paths):
            raise ValueError("媒体映射需要有效 ID 和非空的路径字符串或路径数组")
        mapping[slot_id] = tuple(dict.fromkeys(path.parent / Path(item).expanduser() for item in paths))
    return mapping


def media_suffix(header):
    for magic, suffix in ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"),
                          (b"GIF87a", ".gif"), (b"GIF89a", ".gif")):
        if header.startswith(magic):
            return suffix
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return ".webp"
    if header.startswith(b"\x1a\x45\xdf\xa3") and b"\x42\x82\x84webm" in header:
        return ".webm"
    if header[4:8] == b"ftyp" and header[8:12] in (
        b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash",
    ):
        return ".mp4"
    return None


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def stage_media(source, directory, token, kind, selection, *, expected_md5=None):
    """Validate a selected local asset and stage a private copy with a neutral filename."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if not stat.S_ISREG(source.lstat().st_mode):
            return {"status": "unreadable", "reason": "not_regular_file"}
        fd = os.open(source, flags)
    except FileNotFoundError:
        return {"status": "missing", "reason": "mapped_file_missing"}
    except (OSError, ValueError):
        return {"status": "unreadable", "reason": "mapped_file_unreadable"}
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return {"status": "unreadable", "reason": "not_regular_file"}
        if selection.max_bytes is not None and info.st_size > selection.max_bytes:
            return {"status": "excluded", "reason": "size_limit"}
        suffix = media_suffix(handle.read(512))
        if not suffix or (kind and not MIME[suffix].startswith(kind + "/")):
            return {"status": "unreadable", "reason": f"unsupported_{kind or 'media'}_format"}
        kind = MIME[suffix].split("/")[0]
        if not selection.allows(kind):
            return {"status": "excluded", "reason": "media_type"}
        handle.seek(0)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / (hashlib.sha256(token.encode()).hexdigest()[:32] + suffix)
        digest = hashlib.md5(usedforsecurity=False) if expected_md5 else None
        remaining = info.st_size
        dest_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        complete = False
        try:
            with os.fdopen(dest_fd, "wb") as dest:
                while remaining:
                    chunk = handle.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        break
                    if digest:
                        digest.update(chunk)
                    dest.write(chunk)
                    remaining -= len(chunk)
            if remaining or _signature(info) != _signature(os.fstat(fd)):
                return {"status": "unreadable", "reason": "resource_changed"}
            if digest and digest.hexdigest() != expected_md5:
                return {"status": "unreadable", "reason": "digest_mismatch"}
            complete = True
        finally:
            if not complete:
                target.unlink(missing_ok=True)
    return {"status": "resolved", "kind": kind, "path": (Path(directory.name) / target.name).as_posix()}


def media_markup(kind, relative, inline_root=None):
    """Stream data URLs in multiples of three bytes so padding only occurs once."""
    video = kind == "video"
    url = escape(quote(relative, safe="/"), quote=True)
    if not video and inline_root is None:
        yield f'<a href="{url}">'
    if video:
        yield '<video controls playsinline preload="metadata" aria-label="聊天视频" src="'
    else:
        yield '<img alt="聊天图片" loading="lazy" src="'
    if inline_root is None:
        yield url
    else:
        path = inline_root / relative
        if path.is_symlink() or path.resolve().parent.parent != inline_root.resolve():
            raise ValueError("无效的媒体暂存路径")
        yield f"data:{MIME[path.suffix]};base64,"
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(3 * 65536), b""):
                yield base64.b64encode(chunk).decode("ascii")
    if video:
        yield '">当前浏览器不支持播放此视频。</video>'
    else:
        yield '">' if inline_root is not None else '"></a>'
