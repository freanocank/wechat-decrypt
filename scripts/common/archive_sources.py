"""Match scoped, directly sent media to readable local files. Never guess by time."""

import os
from collections import defaultdict
from pathlib import Path

import appmsg
import db
import message
from media_manifest import ImageIndex, image_source
from media_selection import stage_media


def _videos(account, wanted):
    """Index only requested names and exact sizes, then verify every candidate by digest."""
    by_name, by_size = defaultdict(list), defaultdict(list)
    names = {digest for digest, _ in wanted}
    sizes = {size for _, size in wanted if size > 0}
    root = account / "msg" / "video"
    if root.is_symlink() or not root.resolve().is_relative_to(account.resolve()):
        return by_name, by_size
    for parent, directories, files in os.walk(root):
        directories[:] = [d for d in directories if not (Path(parent) / d).is_symlink()]
        for filename in files:
            path = Path(parent) / filename
            if path.suffix.lower() not in (".mp4", ".m4v", ".webm") or path.is_symlink():
                continue
            try:
                if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                    continue
                name, size = path.stem.lower(), path.stat().st_size
            except OSError:
                continue
            if name in names:
                by_name[name].append(path)
            if size in sizes:
                by_size[size].append(path)
    return by_name, by_size


def _stage_candidates(paths, slot, directory, selection, *, digest=None):
    outcome = {"status": "missing", "reason": "resource_not_cached"}
    for path in dict.fromkeys(paths):
        outcome = stage_media(path, directory, slot["id"], slot["kind"], selection, expected_md5=digest)
        if outcome["status"] in ("resolved", "excluded"):
            break
    slot.update(outcome)


def stage_direct_media(requests, conversation, directory, selection):
    """Only selected, unmapped direct attachments reach this function."""
    try:
        account = Path(db.get_account_files_dir())
    except FileNotFoundError:
        for _, slot in requests:
            slot.update(status="missing", reason="original_account_missing")
        return
    images = [(source, slot) for source, slot in requests if slot["kind"] == "image"]
    if images:
        index = ImageIndex(Path(db.find_data_dir()), conversation, [source for source, _ in images])
        for source, slot in images:
            links, reason = index.resolve(source)
            if reason:
                slot.update(status="ambiguous" if reason.startswith("ambiguous") else "missing", reason=reason)
                continue
            # Use one readable variant per message, preferring the original over a thumbnail.
            candidates = []
            for link in links:
                path, _ = image_source(link, account)
                if path is not None:
                    candidates.append(path)
            candidates.sort(key=lambda path: (path.stem.endswith("_t"), len(path.stem), path.name))
            _stage_candidates(candidates, slot, directory, selection)

    videos = []
    for source, slot in requests:
        if slot["kind"] != "video":
            continue
        try:
            body = message.decode_message_hex(source.get("msg_hex"), strip_sender_prefix=False)
            reference = appmsg.video_reference(body)
        except (ValueError, RuntimeError, OSError):
            reference = None
        if not reference:
            slot.update(status="missing", reason="no_video_reference")
        elif selection.max_bytes and reference[1] > selection.max_bytes:
            slot.update(status="excluded", reason="size_limit")
        else:
            videos.append((reference, slot))
    if videos:
        by_name, by_size = _videos(account, [reference for reference, _ in videos])
        for (digest, size), slot in videos:
            _stage_candidates(by_name[digest] + by_size[size], slot, directory, selection, digest=digest)
