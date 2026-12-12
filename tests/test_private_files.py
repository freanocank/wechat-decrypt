"""Use an isolated index and invented data. No commits or user files are involved."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "tools" / "check_private_files.py"


class PrivateFilesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True)

    def check(self, *args):
        return subprocess.run([sys.executable, str(CHECK), *args], cwd=self.root, env=self.env, capture_output=True, check=False)

    def test_research_markdown_is_not_a_chat_export(self):
        (self.root / ".gitignore").write_bytes((CHECK.parents[1] / ".gitignore").read_bytes())
        note = self.root / "docs" / "聊天消息格式.md"
        note.parent.mkdir()
        note.write_text("# 消息格式\n\n版本差异和字段说明。\n", encoding="utf-8")
        self.git("add", "--", note.relative_to(self.root))
        self.assertEqual(self.check("--staged").returncode, 0)

        for example in ("=== 与 示例 的对话 ===\n导出时间: 2026-01-01\n",
                        "示例\n\n**\\[2026-01-01 12:34:56\\] 示例 \\[文本\\]**\n\nsample\n"):
            note.write_text(example, encoding="utf-8")
            self.git("add", "--", note.relative_to(self.root))
            self.assertEqual(self.check("--staged").returncode, 1)

    def test_article_and_log_examples_are_not_private_transcripts(self):
        for sample in ("<!doctype html><html><article>Release notes</article></html>",
                       "Build log\n\n[2026-01-01 12:34:56] Tests passed\n"):
            (self.root / "guide.data").write_text(sample, encoding="utf-8")
            self.git("add", "--", "guide.data")
            self.assertEqual(self.check("--staged").returncode, 0)

    def test_force_added_private_paths_blocked_even_with_empty_contents(self):
        for name in ("local/key.txt", "部门聊天记录.html", "renamed.db-wal", "x.media-a1.json", "a.assets-id/image.jpg",
                     "decrypted/notes.txt", "session.sqlite3-shm", "config.json", "docs/部门聊天记录.md",
                     "项目群聊天.md", "docs/部门聊天导出.md"):
            with self.subTest(path=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"")
                self.git("add", "-f", "--", name)
                self.assertEqual(self.check("--staged").returncode, 1)
                self.git("rm", "-fq", "--", name)

    def test_detects_renamed_staged_content_without_printing_or_reading_worktree_copy(self):
        path = self.root / "ordinary.data"
        for raw in (b"SQLite format 3\0synthetic-record", b"b" * 64,
                    b"Example\r\n\r\n[2026-01-01 12:34:56] Example User [text]\r\nsynthetic-record\r\n",
                    b"\xef\xbb\xbftime,conversation,conv_id,sender,sender_id,type,type_code,content,table,local_id,server_id\nsynthetic-record",
                    "时间,会话,会话ID,发送者,发送者ID,类型,type码,正文,来源表,本地消息ID,服务端消息ID\nsynthetic-record".encode(),
                    b'<!doctype html><html><video src="data:video/mp4;base64,synthetic-record">',
                    b'{"schema_version":1,"conversation":{},"messages":["synthetic-record"]}'):
            path.write_bytes(raw)
            self.git("add", "-f", "--", path.name)
            path.write_text("safe text")
            result = self.check("--staged")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(b"synthetic-record", result.stderr + result.stdout)
            self.assertNotIn(b"b" * 64, result.stderr + result.stdout)
        self.git("add", "--", path.name)
        path.write_bytes(b"SQLite format 3\0synthetic-record")
        self.assertEqual(self.check("--staged").returncode, 0)
        self.assertEqual(self.check().returncode, 0)
