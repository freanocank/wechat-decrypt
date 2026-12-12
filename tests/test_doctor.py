import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import own_test_files


DOCTOR_PATH = Path(__file__).parents[1] / "scripts" / "common" / "doctor.py"
SPEC = importlib.util.spec_from_file_location("wechat_doctor", DOCTOR_PATH)
doctor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(doctor)


def test_read_key_never_returns_secret(tmp_path):
    path = tmp_path / "key.txt"
    secret = "ab" * 32
    path.write_text(secret, encoding="ascii")
    ok, detail = doctor._read_key(str(path))
    assert ok is True
    assert detail == "present (64 hex chars)"
    assert secret not in detail


def test_key_check_warns_on_broad_posix_permissions(tmp_path):
    if os.name == "nt":
        return
    path = tmp_path / "key.txt"
    path.write_text("ab" * 32, encoding="ascii")
    path.chmod(0o644)
    check = doctor._key_check(str(path), "reference.md", check_permissions=True)
    assert check.status == "warn"
    assert "0644" in check.detail
    assert "ab" * 32 not in check.detail

    path.chmod(0o600)
    check = doctor._key_check(str(path), "reference.md", check_permissions=True)
    assert check.status == "ok"


def test_unsupported_platform_stops_platform_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "_codex_mcp_check", lambda _path: doctor.Check("mcp", "warn", "none"))
    monkeypatch.setattr(doctor, "_skill_discovery_check", lambda _path: doctor.Check("skill", "warn", "none"))
    checks = doctor.collect_checks(system="Linux", skill_dir=str(tmp_path))
    assert [item.name for item in checks] == ["platform", "python", "skill", "mcp"]
    assert checks[0].status == "fail"


def test_voice_backend_is_optional_and_platform_specific(monkeypatch):
    monkeypatch.setattr(doctor, "_has_module", lambda name: name == "mlx_whisper")

    mac = doctor._voice_backend_check("Darwin")
    windows = doctor._voice_backend_check("Windows")

    assert mac.status == "ok"
    assert "mlx-whisper" in mac.detail
    assert windows.status == "warn"
    assert "-WithVoice" in windows.fix


def test_mac_key_database_check_accepts_one_readable_database(monkeypatch, tmp_path):
    data_dir = tmp_path / "account" / "db_storage"
    message_dir = data_dir / "message"
    message_dir.mkdir(parents=True)
    (message_dir / "message_3.db").write_bytes(b"database")
    own_test_files(message_dir / "message_3.db")
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0),
    )

    check = doctor._mac_key_database_check(str(tmp_path), [str(data_dir)])

    assert check.status == "ok"
    assert "1/1 message and 0/0 media" in check.detail


def test_mac_key_database_check_reports_every_unreadable_shard(monkeypatch, tmp_path):
    data_dir = tmp_path / "account" / "db_storage"
    message_dir = data_dir / "message"
    message_dir.mkdir(parents=True)
    for name in ("message_0.db", "message_1.db", "media_0.db"):
        (message_dir / name).write_bytes(b"database")
    own_test_files(*message_dir.iterdir())

    def run(*args, **kwargs):
        return SimpleNamespace(returncode=1 if args[0][-1].endswith("message_1.db") else 0)

    monkeypatch.setattr(doctor.subprocess, "run", run)
    check = doctor._mac_key_database_check(str(tmp_path), [str(data_dir)])
    assert check.status == "fail"
    assert "1/2 message and 1/1 media" in check.detail
    assert "message_1.db" in check.detail
    assert "message_0.db" not in check.detail


def test_mac_shard_check_counts_timeouts_and_multi_digit_shards(monkeypatch, tmp_path):
    storage = tmp_path / "account" / "db_storage"
    folder = storage / "message"
    folder.mkdir(parents=True)
    for name in ("message_12.db", "media_2.db", "media_10.db", "media_old.db",
                 "message_2_backup.db", "message_3.db-wal", "message_resource.db"):
        (folder / name).touch()
    own_test_files(*folder.iterdir())
    seen = []

    def run(cmd, **kwargs):
        seen.append(Path(cmd[-1]).name)
        assert kwargs["stdout"] == kwargs["stderr"] == doctor.subprocess.DEVNULL
        if seen[-1] == "media_2.db":
            raise doctor.subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(doctor.subprocess, "run", run)
    check = doctor._mac_key_database_check(str(tmp_path), [str(storage)])
    assert seen == ["message_12.db", "media_2.db", "media_10.db"]
    assert check.status == "fail"
    assert "1/1 message and 1/2 media" in check.detail
    assert "media_2.db" in check.detail and str(tmp_path) not in check.detail


@pytest.mark.skipif(os.name == "nt", reason="Symlinks can require elevated privileges")
@pytest.mark.parametrize("redirect", ["account", "db_storage", "message", "media_1.db"])
def test_mac_shard_check_rejects_redirects_before_probing(monkeypatch, tmp_path, redirect):
    storage = tmp_path / "account" / "db_storage"
    folder = storage / "message"
    folder.mkdir(parents=True)
    (folder / "message_0.db").touch()
    (folder / "media_1.db").touch()
    path = next(p for p in (storage.parent, storage, folder, folder / "media_1.db") if p.name == redirect)
    other = tmp_path / "other"
    path.rename(other)
    path.symlink_to(other)
    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **kw: pytest.fail("redirected probe"))
    check = doctor._mac_key_database_check(str(tmp_path), [str(storage)])
    assert check.status == "fail" and str(other) not in check.detail


def test_mac_key_database_check_fails_without_message_database(tmp_path):
    check = doctor._mac_key_database_check(str(tmp_path), [str(tmp_path)])

    assert check.status == "fail"


def test_skill_discovery_prefers_current_name_and_accepts_legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    root = tmp_path / ".agents" / "skills"
    old = root / "wechat-decrypt"
    current = root / "wechat-data-export"
    old.mkdir(parents=True)
    assert doctor._skill_discovery_check(str(old)).status == "ok"
    current.mkdir()
    assert doctor._skill_discovery_check(str(current)).status == "ok"
    assert doctor._skill_discovery_check(str(old)).status == "warn"
