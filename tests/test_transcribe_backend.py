import builtins
import importlib
import json
import os
import stat
import sys
import types


def test_import_does_not_require_pilk(monkeypatch):
    original_import = builtins.__import__

    def _import(name, *args, **kwargs):
        if name == "pilk":
            raise ModuleNotFoundError("No module named 'pilk'")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _import)
    sys.modules.pop("transcribe_db", None)
    sys.modules.pop("voice_decode", None)
    module = importlib.import_module("transcribe_db")
    assert callable(module.transcribe_server_ids)


def test_macos_uses_mlx(monkeypatch):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "IS_MACOS", True)
    called = {}
    fake = types.ModuleType("mlx_whisper")
    fake.transcribe = lambda wav, path_or_hf_repo, language: called.update({"mlx": True}) or {"text": "你好"}
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake)
    assert transcribe_db._transcribe_wav("/tmp/x.wav") == "你好"
    assert called.get("mlx") is True


def test_windows_uses_faster_whisper(monkeypatch):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "IS_MACOS", False)
    monkeypatch.setattr(transcribe_db, "_fw_model", None, raising=False)

    class _Seg:
        def __init__(self, t): self.text = t

    class _Model:
        def __init__(self, *a, **k): pass
        def transcribe(self, wav, language): return ([_Seg("你"), _Seg("好")], None)

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = _Model
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    assert transcribe_db._transcribe_wav("/tmp/x.wav") == "你好"


def test_fetch_blobs_handles_int_ids(win_backend):
    import transcribe_db
    out = transcribe_db._fetch_blobs([1002])   # native int, like real Windows query output
    assert "1002" in out                        # str-keyed, blob fetched without TypeError


def test_voice_cache_is_private(monkeypatch, tmp_path):
    import transcribe_db
    monkeypatch.delenv("WECHAT_ACCOUNT", raising=False)
    path = tmp_path / "voice_cache.json"
    monkeypatch.setattr(transcribe_db, "VOICE_CACHE", str(path))
    monkeypatch.setattr(transcribe_db, "SKILL_DIR", str(tmp_path))
    transcribe_db._save_voice_cache({"1": "你好"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"1": "你好"}
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_transcription_progress_omits_private_content(monkeypatch, capsys):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "_fetch_blobs", lambda ids: {"1": b"a", "2": b"b"})
    monkeypatch.setattr(transcribe_db.voice_decode, "decode_voice_blob", lambda blob, wav: None)

    def transcribe(wav, **kwargs):
        if wav.endswith("1.wav"):
            return "synthetic-private-message"
        raise ValueError("synthetic-private-error")

    monkeypatch.setattr(transcribe_db, "_transcribe_wav", transcribe)
    result = transcribe_db.transcribe_server_ids(["1", "2"], use_cache=False)
    assert result == {"1": "synthetic-private-message"}
    progress = capsys.readouterr().err
    assert "synthetic-private" not in progress
    assert "ValueError" in progress


def test_transcription_can_keep_host_logs_silent(monkeypatch, capsys):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "_fetch_blobs", lambda ids: {"1002": b"voice"})
    monkeypatch.setattr(transcribe_db.voice_decode, "decode_voice_blob", lambda blob, wav: None)
    monkeypatch.setattr(transcribe_db, "_transcribe_wav", lambda wav, **kw: "私有转写")
    result = transcribe_db.transcribe_server_ids(["1002"], use_cache=False, progress=False)
    assert result == {"1002": "私有转写"}
    assert capsys.readouterr() == ("", "")
