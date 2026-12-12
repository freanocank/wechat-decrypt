#!/usr/bin/env python3
"""Decrypt EVERY WeChat db under db_storage into the plaintext DECRYPTED_DIR (Windows sqlite3 backend).

After extract_raw_key.py yields the raw key, this rebuilds a full plaintext mirror so server.py /
export_chat.py / transcribe_db.py (config.DB_BACKEND='sqlite3') can read it like Mac reads the
encrypted store directly. Preserves the {wxid}_{device}/db_storage/... layout that db.py expects.

Pure pycryptodome (the VM has no `cryptography`). No secrets are accepted on the command line.
"""
import sys, os, glob, hashlib, tempfile
import hmac, struct

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
from crypto_backend import aes_cbc_decrypt as _aes_cbc_dec
from wal_snapshot import read_snapshot

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, SKILL_DIR)
import account_scope

DECRYPTED_DIR = os.path.join(SKILL_DIR, "decrypted")
PAGE, RESERVE, SALT_SZ = 4096, 80, 16


def decrypt_db(raw: bytes, src: str, dst: str) -> bool:
    """Decrypt one SQLCipher v4 db to plaintext sqlite. Returns False if key/format mismatch."""
    try:
        data = read_snapshot(src)
    except ValueError:
        return False
    if len(data) < PAGE or len(data) % PAGE:
        return False
    salt = data[:SALT_SZ]
    enc = hashlib.pbkdf2_hmac("sha512", raw, salt, 256000, 32)
    mac_salt = bytes(value ^ 0x3A for value in salt)
    mac_key = hashlib.pbkdf2_hmac('sha512', enc, mac_salt, 2, 32)
    for number in range(1, len(data) // PAGE + 1):
        page = data[(number - 1) * PAGE:number * PAGE]
        offset = SALT_SZ if number == 1 else 0
        expected = hmac.new(mac_key, page[offset:PAGE - 64] + struct.pack('<I', number), hashlib.sha512).digest()
        if not hmac.compare_digest(expected, page[PAGE - 64:PAGE]):
            return False
    rstart = PAGE - RESERVE
    # verify page 1 header before committing
    iv0 = data[rstart:rstart + 16]
    pt0 = _aes_cbc_dec(enc, iv0, data[SALT_SZ:rstart])
    if not (pt0[0] == 0x10 and pt0[1] == 0x00 and pt0[4] == 0x50 and pt0[5] == 0x40 and pt0[7] == 0x20):
        return False
    out = bytearray(b"SQLite format 3\x00")
    out += pt0 + data[rstart:PAGE]
    for i in range(1, len(data) // PAGE):
        page = data[i * PAGE:(i + 1) * PAGE]
        iv = page[rstart:rstart + 16]
        out += _aes_cbc_dec(enc, iv, page[:rstart]) + page[rstart:]
    parent = os.path.dirname(dst)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    fd, tmp_path = tempfile.mkstemp(prefix=os.path.basename(dst) + ".", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, dst)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return True


def find_storage_roots():
    return account_scope.storage_roots()


def main():
    if len(sys.argv) > 1:
        raise SystemExit("Sensitive values are not accepted on the command line.")
    if "WECHAT_DECRYPTED_DIR" in os.environ:
        raise SystemExit("WECHAT_DECRYPTED_DIR selects a read-only mirror. Refresh is disabled.")
    account_scope.selected_account(required=True)
    src_roots = find_storage_roots()
    if not src_roots:
        print("ERR: no encrypted db_storage found; set WECHAT_DATA_ROOT to the xwechat_files directory if moved"); sys.exit(1)
    src_root, = src_roots
    account_scope.reject_redirects(src_root)
    key_path = os.path.join(SKILL_DIR, "key_windows.txt")
    account_scope.require_scope(key_path)
    with open(key_path, encoding="ascii") as f:
        raw_hex = f.read().strip()
    try:
        raw = bytes.fromhex(raw_hex)
    except ValueError as exc:
        raise SystemExit("Invalid local configuration") from exc
    if len(raw) != 32 or len(raw_hex) != 64:
        raise SystemExit("Invalid local configuration")
    account = os.path.basename(os.path.dirname(src_root))  # {wxid}_{device}
    dst_root = os.path.join(DECRYPTED_DIR, account, "db_storage")

    if os.path.exists(DECRYPTED_DIR):
        account_scope.require_scope(DECRYPTED_DIR)
        account_scope.reject_redirects(DECRYPTED_DIR)

    ok = skip = 0
    for src in sorted(glob.glob(os.path.join(src_root, "**", "*.db"), recursive=True)):
        rel = os.path.relpath(src, src_root)
        dst = os.path.join(dst_root, rel)
        try:
            if decrypt_db(raw, src, dst):
                ok += 1; print("OK  ", rel)
            else:
                skip += 1; print("skip", rel, "(key/format mismatch or empty)")
        except Exception as e:
            skip += 1; print("ERR ", rel, e)
    print(f"\n{ok} decrypted, {skip} skipped -> {dst_root}")
    if ok:
        print(">>> plaintext store ready; server.py / export_chat.py can now read it <<<")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
