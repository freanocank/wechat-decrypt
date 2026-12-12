"""Database discovery, query execution, and Name2Id mapping."""
import csv
import sys
import glob
import hashlib
import io
import os
from pathlib import Path
import sqlite3
import subprocess

import account_scope
import config
import crypto


def get_account_files_dir() -> str:
    """Locate attachments in the original account, rather than a DB-only mirror."""
    storage = find_data_dir()
    if config.DB_BACKEND != 'sqlite3':
        return os.path.dirname(storage)
    account = os.path.basename(os.path.dirname(storage))
    root = Path(config.WECHAT_DATA_GLOB).parent.parent
    matches = [os.path.dirname(path) for path in account_scope.storage_roots(root, account=account)]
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


def _readonly_uri(db_path: str) -> str:
    if os.name == "nt":
        account_scope.require_scope(db_path)
    return Path(db_path).resolve().as_uri() + "?mode=ro"


def _exec_sqlite3(db_path: str, sql: str) -> list[sqlite3.Row]:
    uri = _readonly_uri(db_path)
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
    uri = _readonly_uri(db_path)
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


_data_dir_cache: tuple[tuple[str, str, str | None], str] | None = None


def _data_dir_signature() -> tuple[str, str, str | None]:
    root = (
        config.DECRYPTED_DIR
        if config.DB_BACKEND == "sqlite3"
        else config.WECHAT_DATA_GLOB
    )
    return config.DB_BACKEND, root, account_scope.selected_account()


def _message_db_candidates(data_dir: str) -> list[str]:
    return sorted(glob.glob(os.path.join(data_dir, "message", "message_[0-9].db")))


def find_data_dir() -> str:
    """Resolve one selected account or the only available one. Never choose by recency."""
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
    matches = [str(path) for path in account_scope.choose_account(glob.glob(config.WECHAT_DATA_GLOB))]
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
    """Refuse an ambiguous or redirected local mirror."""
    roots = account_scope.storage_roots(config.DECRYPTED_DIR)
    if roots:
        account_scope.reject_redirects(roots[0])
        if _message_db_candidates(roots[0]):
            return roots[0]
    raise FileNotFoundError("未找到所选账号的本地消息快照，请核对账号和数据根目录。")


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


def reset_caches() -> None:
    """Clear path and database discovery caches."""
    global _data_dir_cache, _message_dbs_cache, _contact_db_path
    _data_dir_cache = None
    _message_dbs_cache = None
    _contact_db_path = None


def get_media_dbs() -> list[str]:
    """Resolve numbered voice shards afresh for the selected account."""
    root = Path(find_data_dir()) / "message"
    if root.is_symlink():
        raise PermissionError("Redirected media directory")
    shards = []
    for path in root.glob("media_*.db"):
        suffix = path.stem[6:]
        if not suffix.isascii() or not suffix.isdigit() or not path.is_file():
            continue
        account_scope.require_scope(path)
        shards.append((int(suffix), str(path)))
    return [path for _, path in sorted(shards)]


def get_media_db() -> str:
    """Compatibility helper for callers expecting one media database."""
    shards = get_media_dbs()
    if not shards:
        raise FileNotFoundError("未找到语音数据库")
    return shards[0]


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
