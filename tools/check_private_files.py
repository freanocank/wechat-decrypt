"""Check staged Git blobs, including force-added files. Never display blob contents."""
import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import PurePosixPath

PRIVATE_DIRS = {
    ".codex_tmp", "decrypted", "export", "exports", "outputs", "wechat_media", "db_storage",
    "xwechat_files", "voice_cache", "wxwork_keys", "jobs", ".private", ".local-data",
}
PRIVATE_NAMES = (
    ".env", ".env.*", "key.txt*", "key_windows.txt*", "*_keys.json*", "all_keys.json*",
    "contacts.json*", "config.json", "voice_cache.json*", ".token_cache.json*", "*.db", "*.db-*",
    "*.sqlite", "*.sqlite-*", "*.sqlite3", "*.sqlite3-*", "*.sqlcipher", "*.dmp", "*.pfx",
    "*.media.json", "*.media-*.json", "recon_report*.json", "*-map.json", "chat*.html",
    "chat*.htm", "chat*.json", "chat*.txt", "chat*.csv", "chat.md", "messages.json", "messages.csv",
    "*聊天*.htm", "*聊天*.html", "*聊天*.json", "*聊天*.csv", "*聊天*.txt", "*聊天记录.md", "*聊天导出.md",
    "key.bin", "*.pem", "*.db.bak", "*.log", "*.silk", "内存提取输出*", "解密消息样本*",
)


def restricted_name(path):
    item = PurePosixPath(path.casefold())
    if any(p in PRIVATE_DIRS or ".assets-" in p for p in item.parts):
        return True
    if item.parts[0] != "docs" and fnmatch.fnmatchcase(item.name, "*聊天*.md"):
        return True
    return any(fnmatch.fnmatchcase(item.name, rule) for rule in PRIVATE_NAMES)


def restricted_content(data):
    if data.startswith((b"SQLite format 3\0", b"#!SILK_V3", b"\x02#!SILK_V3")):
        return True
    raw = data.removeprefix(b"\xef\xbb\xbf").strip()
    if len(raw) in (32, 64) and all(c in b"0123456789abcdefABCDEF" for c in raw):
        return True
    if raw.startswith(b"-----BEGIN ") and b"PRIVATE KEY-----" in raw[:100]:
        return True
    head = raw[:65536].lower()
    # Recognize exported transcripts by their headers even if the file was renamed.
    if head.startswith("=== 与 ".encode()) and " 的对话 ===".encode() in head:
        return True
    if head.startswith((b"time,conversation,conv_id,sender,sender_id,type,type_code,content,",
                        "时间,会话,会话id,发送者,发送者id,类型,type码,正文,".encode())):
        return True
    if re.search(rb"\r?\n\r?\n\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] [^\r\n]* \[[^\r\n\]]+\]\r?\n", head):
        return True
    if re.search(rb"(?m)^\*\*\\\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\\\] ", head):
        return True
    if head.startswith((b"<!doctype html", b"<html")):
        return any(mark in head for mark in (
            b"<article><header><b>", b"data:video/", b"data:image/", b"wechat transcript", b".assets-",
            b"media-src ", b"attachment-status",
        ))
    if head.startswith((b"{", b"[")):
        return any(all(k in head for k in group) for group in (
            (b'"schema_version"', b'"conversation"', b'"messages"'),
            (b'"local_id"', b'"conv_id"', b'"sender"'),
            (b'"assets_directory"', b'"attachments"'),
            (b'"entries"', b'"snapshot"', b'"message"'),
            (b'"attachment_', b'":'),
        ))
    return False


def git(*args):
    return subprocess.check_output(["git", *args])


def check_index(staged=False):
    paths = None
    if staged:
        paths = set(git("diff", "--cached", "--no-renames", "--diff-filter=ACMRT", "--name-only", "-z").split(b"\0"))
    blocked = []
    seen = {}
    for record in git("ls-files", "--stage", "-z").split(b"\0"):
        if not record:
            continue
        details, raw_path = record.split(b"\t", 1)
        if paths is not None and raw_path not in paths:
            continue
        path = os.fsdecode(raw_path)
        mode, oid, stage = details.decode("ascii").split()
        if stage != "0" or restricted_name(path):
            blocked.append(path)
            continue
        if mode == "160000":
            continue
        if oid not in seen:
            with subprocess.Popen(["git", "cat-file", "blob", oid], stdout=subprocess.PIPE) as proc:
                seen[oid] = restricted_content(proc.stdout.read(65536))
                while proc.stdout.read(1024 * 1024):
                    pass
                if proc.wait():
                    raise RuntimeError("Could not inspect an indexed blob")
        if seen[oid]:
            blocked.append(path)
    return blocked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true")
    args = parser.parse_args()
    blocked = check_index(args.staged)
    if blocked:
        print("Blocked possible private data. Review locally and unstage these files:", file=sys.stderr)
        if not os.environ.get("CI"):
            for path in blocked:
                print("  " + ascii(path), file=sys.stderr)
        return 1
    print("Private data check passed for " + ("staged changes" if args.staged else "the Git index"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
