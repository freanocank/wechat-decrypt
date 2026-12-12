"""WeChat voice transcription.

VoiceInfo SILK / OPUS_RAW -> WAV -> local Whisper -> {server_id: text}.
Aligned to messages by server_id == VoiceInfo.svr_id (exact, no playback ordering).
"""
import argparse
import json
import os
import platform
import re
import sys
import tempfile

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SKILL_DIR)
sys.path.insert(0, SCRIPT_DIR)

import voice_decode

import account_scope
import contacts
import db

IS_MACOS = platform.system() == "Darwin"
DEFAULT_MODEL = "mlx-community/whisper-large-v3-mlx" if IS_MACOS else "large-v3"
_fw_model = None
_fw_model_path = None

VOICE_CACHE = os.path.join(SKILL_DIR, "voice_cache.json")


def _load_voice_cache() -> dict[str, str]:
    path = account_scope.private_state_file(VOICE_CACHE)
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_voice_cache(cache: dict[str, str]) -> None:
    tmp_path = ""
    try:
        path = account_scope.private_state_file(VOICE_CACHE, create=True)
        fd, tmp_path = tempfile.mkstemp(prefix="voice_cache.", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _transcribe_wav(wav: str, lang: str = "zh", model: str = DEFAULT_MODEL) -> str:
    """Transcribe one wav with the platform's whisper backend."""
    if IS_MACOS:
        import mlx_whisper
        r = mlx_whisper.transcribe(wav, path_or_hf_repo=model, language=lang)
        return (r.get("text") or "").strip()
    from faster_whisper import WhisperModel
    global _fw_model, _fw_model_path
    if _fw_model is None or _fw_model_path != model:
        _fw_model = WhisperModel(model, device="cpu", compute_type="int8",
                                 local_files_only=os.path.isabs(model))
        _fw_model_path = model
    segments, _ = _fw_model.transcribe(wav, language=lang)
    return "".join(s.text.strip() for s in segments)


def _voice_ids(server_ids):
    return list(dict.fromkeys(str(s) for s in server_ids if re.fullmatch(r"-?[1-9][0-9]{0,18}", str(s))
                              and -(2**63) <= int(s) < 2**63))


def _fetch_blobs(server_ids: list[str], *, bounded: bool = False) -> dict[str, bytes]:
    sids = _voice_ids(server_ids)
    out: dict[str, bytes] = {}
    if not sids:
        return out
    size_filter = " AND length(voice_data) <= 4194304" if bounded else ""
    for media in db.get_media_dbs():
        if not db.query(media, "SELECT name FROM sqlite_master WHERE type='table' AND name='VoiceInfo';"):
            continue
        for i in range(0, len(sids), 400):
            inlist = ",".join(sids[i:i + 400])
            rows = db.query(media, "SELECT svr_id, hex(voice_data) h FROM VoiceInfo "
                            f"WHERE svr_id IN ({inlist}) AND length(voice_data) > 0{size_filter};")
            for row in rows:
                sid = str(row["svr_id"])
                blob = bytes.fromhex(row["h"])
                if sid in out and out[sid] != blob:
                    raise ValueError("Conflicting voice data for the same message")
                out[sid] = blob
    return out


def transcribe_server_ids(server_ids: list[str], model: str = DEFAULT_MODEL,
                          use_cache: bool = True, *, progress: bool = True,
                          bounded: bool = False) -> dict[str, str]:
    sids = _voice_ids(server_ids)
    if not sids:
        return {}
    cache = _load_voice_cache() if use_cache else {}
    result = {s: cache[s] for s in sids if s in cache}
    missing = [s for s in sids if s not in result]
    if result and progress:
        print(f"转写缓存命中 {len(result)} 条", file=sys.stderr)
    if not missing:
        return result
    blobs = _fetch_blobs(missing, bounded=True) if bounded else _fetch_blobs(missing)
    if not blobs:
        return result
    new: dict[str, str] = {}
    total = len(blobs)
    if progress:
        print(f"转写 {total} 条语音...", file=sys.stderr)
    with tempfile.TemporaryDirectory() as td:
        for i, (sid, blob) in enumerate(blobs.items(), 1):
            wav = os.path.join(td, f"{sid}.wav")
            try:
                voice_decode.decode_voice_blob(blob, wav)
                text = _transcribe_wav(wav, lang="zh", model=model)
                if text:
                    new[sid] = text
                if progress:
                    print(f"  [{i}/{total}] 完成", file=sys.stderr)
            except Exception as e:
                if progress:
                    print(f"  [{i}/{total}] 失败 ({type(e).__name__})", file=sys.stderr)
    if use_cache and new:
        cache.update(new)
        _save_voice_cache(cache)
    result.update(new)
    return result


def transcribe_contact(contact: str, model: str = DEFAULT_MODEL, limit: int | None = None) -> dict[str, str]:
    name2id = db.get_name2id()
    matched = contacts.find_contact(contact, name2id)
    if not matched:
        raise SystemExit(f"未找到联系人: {contact}")
    table = matched[0][0]
    sids: list[str] = []
    for dbp in db.get_message_dbs():
        tbls = {t.strip() for t in db.query_raw(dbp, "SELECT name FROM sqlite_master WHERE type='table';")}
        if table not in tbls:
            continue
        rows = db.query(dbp, f"SELECT server_id FROM {table} WHERE local_type=34 AND server_id!=0;")
        sids += [str(r.get("server_id")) for r in rows if r.get("server_id")]
    if limit:
        sids = sids[:limit]
    return transcribe_server_ids(sids, model=model)


def main():
    ap = argparse.ArgumentParser(description="转写微信语音消息（VoiceInfo + mlx-whisper）")
    ap.add_argument("contact", help="联系人名称/备注/wxid")
    ap.add_argument("-o", "--output", help="输出 JSON 路径，默认打印到 stdout")
    ap.add_argument("--limit", type=int, help="只转写前 N 条")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="mlx-whisper 模型 repo")
    a = ap.parse_args()
    m = transcribe_contact(a.contact, model=a.model, limit=a.limit)
    payload = json.dumps(m, ensure_ascii=False, indent=2)
    if a.output:
        out_path = os.path.expanduser(a.output)
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        print(f"完成: {len(m)} 条 -> {out_path}", file=sys.stderr)
    else:
        print(payload)


if __name__ == "__main__":
    main()
