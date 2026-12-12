"""Synthetic tests for account, path and tool-disclosure boundaries."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import SAMPLE_TABLE, SAMPLE_WXID, own_test_files

import account_scope
import db

ROOT = Path(__file__).resolve().parents[1]


def test_no_implicit_account_selection_or_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("WECHAT_ACCOUNT", raising=False)
    for name in ("first", "second"):
        (tmp_path / name / "db_storage").mkdir(parents=True)
    own_test_files(tmp_path, *tmp_path.glob("*"), *tmp_path.glob("*/db_storage"))
    with pytest.raises(PermissionError):
        account_scope.storage_roots(tmp_path)
    monkeypatch.setenv("WECHAT_ACCOUNT", "absent")
    assert account_scope.storage_roots(tmp_path) == []
    monkeypatch.setenv("WECHAT_ACCOUNT", "second")
    assert account_scope.storage_roots(tmp_path) == [str(tmp_path / "second" / "db_storage")]


@pytest.mark.parametrize("name", ["", "..", "*", "../other", "a/b", r"a\b", "suffix.", "a:b", "[123]"])
def test_nonliteral_account_names_denied(monkeypatch, name):
    monkeypatch.setenv("WECHAT_ACCOUNT", name)
    with pytest.raises(ValueError):
        account_scope.selected_account()


def test_changing_selected_account_invalidates_the_previous_selection(win_backend, monkeypatch):
    monkeypatch.delenv("WECHAT_ACCOUNT", raising=False)
    original = Path(db.find_data_dir())
    other = original.parent.parent / "other" / "db_storage"
    (other / "message").mkdir(parents=True)
    (other / "message" / "message_1.db").touch()
    own_test_files(other.parent, other, other / "message" / "message_1.db")
    monkeypatch.setenv("WECHAT_ACCOUNT", "other")
    assert db.find_data_dir() == str(other)
    monkeypatch.setenv("WECHAT_ACCOUNT", "not-present")
    with pytest.raises(FileNotFoundError):
        db.find_data_dir()


def test_same_owner_can_switch_between_two_local_mirrors(win_backend, monkeypatch, tmp_path):
    """The same chat and local ID in two accounts must return the selected account's data."""
    import contacts

    monkeypatch.setattr(contacts.config, "CONTACTS_FILE", str(tmp_path / "no-overrides.json"))
    first = next(Path(win_backend).iterdir())
    second = first.with_name("wxid_test002_b3c5")
    shutil.copytree(first, second)
    store = second / "db_storage"
    own_test_files(second, store, *store.rglob("*.db"))
    with closing(sqlite3.connect(store / "message" / "message_0.db")) as conn, conn:
        conn.execute(f"UPDATE {SAMPLE_TABLE} SET message_content='second' WHERE local_id=1")
    with closing(sqlite3.connect(store / "contact" / "contact.db")) as conn, conn:
        conn.execute("UPDATE contact SET remark='other name'")

    for account, text, remark in [(first, "hello", "备注名"), (second, "second", "other name"),
                                  (first, "hello", "备注名")]:
        monkeypatch.setenv("WECHAT_ACCOUNT", account.name)
        message_db, = db.get_message_dbs()
        assert db.query_raw(message_db, f"SELECT message_content FROM {SAMPLE_TABLE} WHERE local_id=1") == [text]
        assert contacts.resolve_contact_name(SAMPLE_WXID) == remark
        assert Path(db.get_media_db()).is_relative_to(account)

    monkeypatch.delenv("WECHAT_ACCOUNT")
    with pytest.raises(PermissionError):
        db.get_message_dbs()


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks may require special privileges")
def test_redirected_storage_denied(tmp_path):
    real = tmp_path / "other"
    real.mkdir()
    root = tmp_path / "accounts"
    (root / "one").mkdir(parents=True)
    (root / "one" / "db_storage").symlink_to(real)
    with pytest.raises(PermissionError):
        account_scope.storage_roots(root)


def test_mcp_off_or_invalid_registers_nothing():
    code = "import asyncio,json,server; print(json.dumps([t.name for t in asyncio.run(server.mcp.list_tools())]))"
    for mode in ("off", "typo"):
        result = subprocess.check_output([sys.executable, "-c", code], cwd=ROOT,
                                         env={**os.environ, "WECHAT_MCP_MODE": mode})
        assert json.loads(result) == []


def test_windows_safety_guards_are_present():
    folder = ROOT / "scripts" / "windows"
    source = (folder / "extract_raw_key.py").read_text()
    assert "taskkill" not in source.casefold()
    assert "c:\\users" not in source.casefold()
    assert "selected_account(required=True)" in source
    assert "require_scope(dbs[0], process_id=pid, live=True)" in source
    gate = (folder / "scope.ps1").read_text()
    for token in ("GetOwnerSid", "ReturnValue -ne 0", "SessionId -ne", "IsInRole", "ReparsePoint"):
        assert token in gate


def test_read_only_mirror_override_pins_existing_root(monkeypatch, tmp_path):
    root = tmp_path / "prior" / "decrypted"
    storage = root / "one" / "db_storage"
    storage.mkdir(parents=True)
    own_test_files(root, storage.parent, storage)
    monkeypatch.setenv("WECHAT_ACCOUNT", "one")
    monkeypatch.setenv("WECHAT_DECRYPTED_DIR", str(root))
    assert account_scope.storage_roots(account_scope.mirror_root(tmp_path)) == [str(storage)]
    monkeypatch.setenv("WECHAT_DECRYPTED_DIR", "")
    with pytest.raises(PermissionError):
        account_scope.mirror_root(tmp_path)


def test_contact_cache_is_account_scoped(monkeypatch, tmp_path):
    import contacts
    monkeypatch.setattr(contacts.config, "CONTACTS_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr(db, "load_contacts_from_db", lambda: {os.environ["WECHAT_ACCOUNT"]: {}})
    contacts.invalidate_cache()
    for name in ("first", "second"):
        monkeypatch.setenv("WECHAT_ACCOUNT", name)
        assert set(contacts._build_merged()) == {name}
    contacts.invalidate_cache()


def test_same_contact_and_voice_id_do_not_cross_selected_accounts(monkeypatch, tmp_path):
    import transcribe_db

    import contacts

    monkeypatch.setattr(contacts.config, "CONTACTS_FILE", str(tmp_path / "contacts.json"))
    monkeypatch.setattr(transcribe_db, "VOICE_CACHE", str(tmp_path / "voice_cache.json"))
    monkeypatch.setattr(transcribe_db, "SKILL_DIR", str(tmp_path))
    monkeypatch.setattr(db, "load_contacts_from_db", lambda: {"same": {"remark": "database"}})
    monkeypatch.delenv("WECHAT_ACCOUNT", raising=False)
    (tmp_path / "contacts.json").write_text('{"same":{"remark":"legacy"}}')
    transcribe_db._save_voice_cache({"123": "legacy"})

    for account in ("first", "second"):
        monkeypatch.setenv("WECHAT_ACCOUNT", account)
        folder = tmp_path / ".private" / account
        folder.mkdir(parents=True)
        own_test_files(folder.parent, folder)
        assert transcribe_db._load_voice_cache() == {}
        assert contacts.resolve_contact_name("same") == "database"
        contact_file = folder / "contacts.json"
        contact_file.write_text(json.dumps({"same": {"remark": account}}))
        transcribe_db._save_voice_cache({"123": account})
        own_test_files(contact_file, folder / "voice_cache.json")

    for account in ("first", "second", "first", None):
        if account:
            monkeypatch.setenv("WECHAT_ACCOUNT", account)
        else:
            monkeypatch.delenv("WECHAT_ACCOUNT")
        assert contacts.resolve_contact_name("same") == (account or "legacy")
        assert transcribe_db._load_voice_cache() == {"123": account or "legacy"}
    contacts.invalidate_cache()


@pytest.mark.skipif(os.name == "nt", reason="directory links may need privileges on Windows")
def test_explicit_account_cache_stays_local_and_private(monkeypatch, tmp_path):
    base = tmp_path / "voice_cache.json"
    monkeypatch.setenv("WECHAT_ACCOUNT", "first")
    target = account_scope.private_state_file(base)
    assert not target.parent.exists()
    assert account_scope.private_state_file(base, create=True) == target
    assert target.parent.stat().st_mode & 0o077 == 0

    monkeypatch.setenv("WECHAT_ACCOUNT", "second")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (target.parent.parent / "second").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(PermissionError):
        account_scope.private_state_file(base, create=True)
    assert not list(elsewhere.iterdir())


def test_subject_identity_rejects_invalid_ids():
    for subject in (None, True, "1", 0, -1):
        with pytest.raises(PermissionError):
            account_scope._require_same_subject(subject)
    if os.name == "nt":
        account_scope._require_same_subject(os.getpid())
        with pytest.raises(PermissionError):
            account_scope._require_same_subject(2147483646)
