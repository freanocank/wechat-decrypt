import struct

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.ciphers.modes import ECB

import image_v2
import media_manifest
from test_media_manifest import PNG, indexed  # noqa: F401

CODE = '1234567890'


def _encrypt(plaintext, wxid, code=CODE):
    head = plaintext[:32]
    middle = plaintext[32:-16]
    tail = plaintext[-16:]
    padding = 16 - len(head) % 16
    key = __import__('hashlib').md5(f'{code}{wxid}'.encode()).hexdigest()[:16].encode('ascii')
    encryptor = Cipher(AES(key), ECB()).encryptor()
    encrypted = encryptor.update(head + bytes([padding]) * padding) + encryptor.finalize()
    xor_key = int(code) & 0xFF
    return (
        image_v2.MAGIC + struct.pack('<II', len(head), len(tail)) + bytes([padding])
        + encrypted + middle + bytes(byte ^ xor_key for byte in tail)
    )


def test_explicit_candidate_decrypts_and_verifies_signature():
    wxid = 'wxid_test001'
    encrypted = _encrypt(PNG, wxid)
    plaintext, suffix = image_v2.decrypt(encrypted, wxid, 'unused', codes=[CODE])
    assert plaintext == PNG
    assert suffix == '.png'


def test_wrong_candidate_is_not_accepted():
    wxid = 'wxid_test001'
    encrypted = _encrypt(PNG, wxid)
    with pytest.raises(ValueError, match='v2_decode_failed'):
        image_v2.decrypt(encrypted, wxid, 'unused', codes=['987654321'])


def test_no_key_metadata_remains_explicit(tmp_path):
    with pytest.raises(ValueError, match='v2_key_unavailable'):
        image_v2.decrypt(b'anything', 'wxid_example', tmp_path)


def test_index_export_uses_validated_account_key(indexed):
    wxid = 'wxid_test001'
    encrypted = _encrypt(PNG, wxid)
    row, _ = indexed.add(content=encrypted)
    kvcomm = indexed.source.parent.parent / 'app_data' / 'net' / 'kvcomm'
    kvcomm.mkdir(parents=True)
    (kvcomm / f'key__{CODE}_local.statistic').write_bytes(b'filename-only metadata')
    manifest = indexed.export([row])
    # The legacy helper intentionally leaves V2 encrypted without an explicit account key.
    assert manifest['entries'][0]['status'] == 'encrypted_unsupported'
    manifest = media_manifest.export_images(
        [row], indexed.conversation, indexed.table, indexed.output / 'v2.txt',
        indexed.storage, indexed.source, v2_wxid=wxid,
    )
    entry = manifest['entries'][0]
    assert entry['status'] == 'resolved'
    assert (indexed.output / entry['files'][0]['path']).read_bytes() == PNG
    assert CODE not in str(manifest)
