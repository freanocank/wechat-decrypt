"""Decode WeChat V2 images using account-local kvcomm key metadata on macOS."""
import hashlib
from pathlib import Path
import re
import struct

from cryptography.hazmat.primitives.ciphers import Cipher
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.ciphers.modes import ECB

MAGIC = b'\x07\x08V2\x08\x07'
HEADER_BYTES = 15


def candidate_codes(account):
    """Return numeric account codes from key_*.statistic filenames, never file contents."""
    root = Path(account).parent.parent / 'app_data' / 'net' / 'kvcomm'
    if not root.is_dir():
        return []
    codes = set()
    for path in root.glob('key_*.statistic'):
        match = re.match(r'^key_+(\d+)(?:_|\.)', path.name)
        if match and match.group(1) != '0':
            codes.add(match.group(1))
    return sorted(codes)


def _decrypt_with_code(data, wxid, code):
    if len(data) < HEADER_BYTES or not data.startswith(MAGIC):
        raise ValueError('not V2 image data')
    aes_size, xor_size = struct.unpack_from('<II', data, 6)
    aligned = (aes_size // 16 + 1) * 16
    middle_size = len(data) - HEADER_BYTES - aligned - xor_size
    if not aes_size or middle_size < 0:
        raise ValueError('invalid V2 image lengths')
    key = hashlib.md5(f'{code}{wxid}'.encode()).hexdigest()[:16].encode('ascii')
    cipher = Cipher(AES(key), ECB())
    encrypted = data[HEADER_BYTES:HEADER_BYTES + aligned]
    decryptor = cipher.decryptor()
    padded = decryptor.update(encrypted) + decryptor.finalize()
    if len(padded) != aligned:
        raise ValueError('invalid V2 AES output')
    padding = padded[-1]
    if not 1 <= padding <= 16 or padded[-padding:] != bytes([padding]) * padding:
        raise ValueError('invalid V2 padding')
    head = padded[:aes_size]
    middle_start = HEADER_BYTES + aligned
    middle = data[middle_start:middle_start + middle_size]
    xor_key = int(code) & 0xFF
    tail = bytes(byte ^ xor_key for byte in data[middle_start + middle_size:])
    return head + middle + tail


def _signature(data):
    if data.startswith(b'wxgf'):
        return '.wxgf'
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return '.gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return '.webp'
    return None


def decrypt(data, wxid, account, codes=None):
    """Return (plaintext, suffix) only after a candidate produces a known image signature."""
    candidates = candidate_codes(account) if codes is None else codes
    if not candidates:
        raise ValueError('v2_key_unavailable')
    for code in candidates:
        try:
            plaintext = _decrypt_with_code(data, wxid, code)
        except (ValueError, OverflowError):
            continue
        suffix = _signature(plaintext)
        if suffix:
            return plaintext, suffix
    raise ValueError('v2_decode_failed')
