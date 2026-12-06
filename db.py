"""Database discovery, query execution, and Name2Id mapping."""
import csv
import sys
import glob
import hashlib
import io
import os
from pathlib import Path
import re
import sqlite3
import subprocess

import config
import crypto


def get_account_files_dir() -> str:
    """Locate attachments in the original account, rather than a DB-only mirror."""
    storage = find_data_dir()
    if config.DB_BACKEND != 'sqlite3':
        return os.path.dirname(storage)
    account = os.path.basename(os.path.dirname(storage))
    matches = [os.path.dirname(path) for path in glob.glob(config.WECHAT_DATA_GLOB)
               if os.path.basename(os.path.dirname(path)) == account]
    if len(matches) != 1:
        raise FileNotFoundError('Original attachment directory could not be uniquely located for the selected account')
    return matches[0]


def _set_csv_field_size_limit() -> int:
    limit = sys.maxsize
    while True:
        try:
            csv.field_size_limit(limit)
            return limit
        except OverflowError:
            limit //= 10


_set_csv_field_size_limit()


def _exec_sqlite3(db_path: str, sql: str) -> list[sqlite3.Row]:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only = ON;")
        return con.execute(sql).fetchall()
    finally:
        con.close()


def iter_query(db_path: str, sql: str, batch_size: int = 500):
    """Stream SQLite rows from one read-only cursor; always close on early exit."""
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError('batch_size must be a positive integer')
    if config.DB_BACKEND != 'sqlite3':
        raise ValueError('iter_query requires the sqlite3 backend')
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA query_only = ON;')
        cursor = con.execute(sql)
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                return
            for row in rows:
                yield dict(row)
    finally:
        con.close()


def _run_sqlcipher(db_path: str, sql: str, timeout: int) -> str:
    result = subprocess.run(
        [config.SQLCIPHER_PATH, "-readonly", db_path],
        input=sql.encode(),
        capture_output=True,
        timeout=timeout,
    )
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    if result.returncode != 0 or "error" in stderr.lower():
        detail = stderr or stdout or f"exit code {result.returncode}"
        raise RuntimeError(
            f"SQLCipher 查询失败 ({os.path.basename(db_path)}): {detail[:500]}"
        )
    return stdout


def preamble(key: str, db_path: str | None = None) -> str:
    """Build SQLCipher PRAGMA preamble for a database."""
    derived = crypto.derive_key(key, db_path) if db_path else key
    return (
        f"PRAGMA key = \"x'{derived}'\";\n"
        "PRAGMA kdf_iter = 1;\n"
        "PRAGMA cipher_compatibility = 4;\n"
        "PRAGMA cipher_page_size = 4096;\n"
    )


def test_key(key: str, db_path: str) -> bool:
    """Test if a database is readable (sqlcipher: key works / sqlite3: plaintext opens)."""
    if config.DB_BACKEND == "sqlite3":
        try:
            _exec_sqlite3(db_path, "SELECT count(*) FROM sqlite_master;")
            return True
        except Exception:
            return False
    cmd = (
        preamble(key, db_path)
        + "SELECT count(*) FROM sqlite_master;\n"
    )
    try:
        stdout = _run_sqlcipher(db_path, cmd, timeout=5)
        lines = [l.strip() for l in stdout.split("\n") if l.strip() and l.strip() != "ok"]
        return any(l.isdigit() and int(l) > 0 for l in lines)
    except Exception:
        return False


def query(db_path: str, sql: str) -> list[dict]:
    """Execute SQL query and return list of dicts."""
    if config.DB_BACKEND == "sqlite3":
        return [dict(r) for r in _exec_sqlite3(db_path, sql)]
    key = crypto.load_key()
    cmd = preamble(key, db_path) + ".headers on\n.mode csv\n" + sql
    text = _run_sqlcipher(db_path, cmd, timeout=30)
    if not text:
        return []
    lines = text.split("\n")
    while lines and lines[0].strip() == "ok":
        lines.pop(0)
    if len(lines) < 2:
        return []
    return list(csv.DictReader(io.StringIO("\n".join(lines))))


def query_raw(db_path: str, sql: str) -> list[str]:
    """Execute SQL and return raw output lines."""
    if config.DB_BACKEND == "sqlite3":
        rows = _exec_sqlite3(db_path, sql)
        return ["|".join("" if c is None else str(c) for c in tuple(r)) for r in rows]
    key = crypto.load_key()
    cmd = preamble(key, db_path) + sql
    text = _run_sqlcipher(db_path, cmd, timeout=30)
    return [l for l in text.split("\n") if l.strip() and l.strip() != "ok"]


def get_my_wxid() -> str:
    """Extract the account wxid from the data directory path."""
    data_dir = find_data_dir()
    # path: .../xwechat_files/<wxid>_<device>/db_storage
    account = os.path.basename(os.path.dirname(data_dir))
    # strip trailing device suffix (e.g. _a254)
    import re as _re
    return _re.sub(r'_[^_]+$', '', account)


_data_dir_cache: tuple[tuple[str, str], str] | None = None


def _data_dir_signature() -> tuple[str, str]:
    root = (
        config.DECRYPTED_DIR
        if config.DB_BACKEND == "sqlite3"
        else config.WECHAT_DATA_GLOB
    )
    return config.DB_BACKEND, root


def _message_db_candidates(data_dir: str) -> list[str]:
    return sorted(glob.glob(os.path.join(data_dir, "message", "message_[0-9].db")))


def find_data_dir() -> str:
    """Find the WeChat db_storage directory (most recent with valid key). Cached per process."""
    global _data_dir_cache
    signature = _data_dir_signature()
    if _data_dir_cache:
        cached_signature, cached_path = _data_dir_cache
        if cached_signature == signature and os.path.isdir(cached_path):
            return cached_path
    if config.DB_BACKEND == "sqlite3":
        path = _find_decrypted_data_dir()
        _data_dir_cache = signature, path
        return path
    matches = sorted(glob.glob(config.WECHAT_DATA_GLOB), key=os.path.getmtime, reverse=True)
    if not matches:
        raise FileNotFoundError(f"未找到 WeChat 数据目录: {config.WECHAT_DATA_GLOB}")
    key = crypto.load_key()
    for match in matches:
        if any(test_key(key, msg_db) for msg_db in _message_db_candidates(match)):
            _data_dir_cache = signature, match
            return match
    _data_dir_cache = signature, matches[0]
    return matches[0]


def _find_decrypted_data_dir() -> str:
    """Locate the db_storage root inside the decrypted output.

    Assumes layout .../db_storage/message/message_N.db (two levels up from the hit).
    Picks the account with the most-recent active message shard.
    """
    hits = glob.glob(
        os.path.join(config.DECRYPTED_DIR, "**", "message", "message_[0-9].db"),
        recursive=True,
    )
    if not hits:
        raise FileNotFoundError(
            f"未找到解密后的 message_N.db，先运行 scripts/windows/extract_raw_key.py 提 key，"
            f"再 scripts/windows/decrypt_all.py 解密。查找根: {config.DECRYPTED_DIR}"
        )
    hits.sort(key=os.path.getmtime, reverse=True)
    return os.path.dirname(os.path.dirname(hits[0]))


_message_dbs_cache: tuple[str, list[str]] | None = None


def get_message_dbs() -> list[str]:
    """Get paths to all message database files that our key can access. Cached per process."""
    global _message_dbs_cache
    data_dir = find_data_dir()
    if _message_dbs_cache is not None:
        cached_dir, cached_dbs = _message_dbs_cache
        if cached_dir == data_dir and all(os.path.isfile(path) for path in cached_dbs):
            return cached_dbs
    dbs = _message_db_candidates(data_dir)
    if config.DB_BACKEND == "sqlite3":
        valid = [db for db in dbs if test_key("", db)]
    else:
        key = crypto.load_key()
        valid = [db for db in dbs if test_key(key, db)]
    _message_dbs_cache = data_dir, valid
    return valid


def get_name2id() -> dict[str, str]:
    """Build mapping from Msg_ table name to username/wxid.

    Merge Name2Id across ALL message DBs: after a WCDB factory rebuild the newest
    active shard (e.g. message_5) holds sessions absent from message_0/1, so reading
    only the first DB would miss them. Mapping is table->user_name (md5 of wxid),
    rowid-independent, so cross-DB merge is safe.
    """
    mapping = {}
    for dbp in get_message_dbs():
        try:
            rows = query(dbp, "SELECT user_name FROM Name2Id;")
        except Exception:
            continue
        for row in rows:
            un = row.get("user_name", "")
            if un:
                mapping[f"Msg_{hashlib.md5(un.encode()).hexdigest()}"] = un
    return mapping


_contact_db_path: str | None = None


def get_contact_db_path() -> str:
    """Find the contact.db path under the active db_storage directory."""
    global _contact_db_path
    data_dir = find_data_dir()
    path = os.path.join(data_dir, "contact", "contact.db")
    if _contact_db_path == path and os.path.exists(path):
        return path
    if os.path.exists(path):
        _contact_db_path = path
        return path
    raise FileNotFoundError("未找到 contact.db")


_media_db_path: str | None = None


def reset_caches() -> None:
    """Clear path and database discovery caches."""
    global _data_dir_cache, _message_dbs_cache, _contact_db_path, _media_db_path
    _data_dir_cache = None
    _message_dbs_cache = None
    _contact_db_path = None
    _media_db_path = None


def get_media_dbs() -> list[str]:
    """Find every numbered media shard under the active db_storage."""
    paths = glob.glob(os.path.join(find_data_dir(), "message", "media_*.db"))
    numbered = [path for path in paths if re.fullmatch(r"media_\d+\.db", os.path.basename(path))]
    return sorted(numbered, key=lambda path: int(re.fullmatch(r"media_(\d+)\.db", os.path.basename(path)).group(1)))


def get_media_db() -> str:
    """Return the first media shard for callers using the legacy singular API."""
    global _media_db_path
    if _media_db_path and os.path.exists(_media_db_path):
        return _media_db_path
    paths = get_media_dbs()
    if paths:
        _media_db_path = paths[0]
        return paths[0]
    raise FileNotFoundError("未找到 media_*.db")


def load_contacts_from_db() -> dict[str, dict]:
    """Load all contacts from contact.db.

    Returns {username: {alias, nick_name, remark, local_type}} dict.
    Fields may be empty strings. Contact.db is authoritative for current nicknames.
    """
    path = get_contact_db_path()
    rows = query(
        path,
        "SELECT username, alias, nick_name, remark, local_type FROM contact;",
    )
    result = {}
    for r in rows:
        un = r.get("username", "")
        if un:
            result[un] = {
                "alias": (r.get("alias") or "").strip(),
                "nick_name": (r.get("nick_name") or "").strip(),
                "remark": (r.get("remark") or "").strip(),
                "local_type": r.get("local_type", "0"),
            }
    return result
