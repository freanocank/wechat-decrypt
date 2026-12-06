import struct
from types import SimpleNamespace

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


def _wxgf_payload():
    header = bytearray(200)
    header[:4] = b'wxgf'
    header[7:9] = (1).to_bytes(2, 'big')
    header[9:11] = (1).to_bytes(2, 'big')
    stream = b''.join(b'\x00\x00\x00\x01' + bytes([value << 1]) + b'payload'
                      for value in (32, 33, 34, 19))
    return bytes(header) + stream


def test_wxgf_v2_image_exports_local_png_preview(indexed, monkeypatch):
    import wxgf
    wxid = 'wxid_test001'
    row, _ = indexed.add(content=_encrypt(_wxgf_payload(), wxid))
    kvcomm = indexed.source.parent.parent / 'app_data' / 'net' / 'kvcomm'
    kvcomm.mkdir(parents=True)
    (kvcomm / f'key__{CODE}_local.statistic').write_bytes(b'filename-only metadata')
    monkeypatch.setattr(wxgf.shutil, 'which', lambda name: '/ffmpeg')

    def convert(args, **kwargs):
        from pathlib import Path
        Path(args[-1]).write_bytes(PNG)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(wxgf.subprocess, 'run', convert)
    manifest = media_manifest.export_images(
        [row], indexed.conversation, indexed.table, indexed.output / 'wxgf.txt',
        indexed.storage, indexed.source, v2_wxid=wxid,
    )
    entry = manifest['entries'][0]
    assert entry['status'] == 'resolved'
    assert (indexed.output / entry['files'][0]['path']).read_bytes() == PNG


def test_wxgf_rejects_data_without_hevc_parameter_sets():
    import wxgf
    with pytest.raises(ValueError, match='wxgf_decode_failed'):
        wxgf.decode(b'wxgf' + bytes(100))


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
