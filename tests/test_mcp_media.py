import asyncio
import os
from pathlib import Path
import sqlite3
import stat
import time

import pytest

from conftest import SAMPLE_TABLE, SAMPLE_WXID
from test_media_manifest import PNG, indexed  # noqa: F401


def _insert(win_backend, local_id, server_id, local_type, stamp, content=b''):
    path = Path(win_backend) / 'wxid_test001_a2f4' / 'db_storage' / 'message' / 'message_0.db'
    with sqlite3.connect(path) as connection:
        connection.execute(
            f'INSERT INTO {SAMPLE_TABLE} VALUES (?,?,?,?,?,?)',
            (local_id, server_id, stamp, local_type, 1, content),
        )


def test_voice_uses_bounded_recent_rows_and_silent_transcription(win_backend, monkeypatch):
    import contacts, db, mcp_media, transcribe_db
    now = int(time.time())
    _insert(win_backend, 20, 2000, 34, now - 20)
    _insert(win_backend, 21, 2001, 34, now - 10)
    _insert(win_backend, 22, 2002, 1, now - 5, b'not voice')
    contacts.invalidate_cache()
    db.reset_caches()
    monkeypatch.setattr(mcp_media, '_voice_ready', lambda: (True, None))
    called = {}

    def transcribe(server_ids, progress=True):
        called.update({'server_ids': server_ids, 'progress': progress})
        return {'2000': '较早的转写', '2001': '较新的转写'}

    monkeypatch.setattr(transcribe_db, 'transcribe_server_ids', transcribe)
    result = mcp_media.voice_transcripts(SAMPLE_WXID, days=1, limit=2)
    assert result['count'] == 2
    assert result['transcribed'] == 2
    assert called == {'server_ids': ['2001', '2000'], 'progress': False}
    assert [item['server_id'] for item in result['messages']] == ['2000', '2001']
    assert [item['transcript'] for item in result['messages']] == ['较早的转写', '较新的转写']


def test_voice_does_not_call_model_when_backend_or_model_is_missing(win_backend, monkeypatch):
    import contacts, db, mcp_media, transcribe_db
    _insert(win_backend, 20, 2000, 34, int(time.time()))
    contacts.invalidate_cache()
    db.reset_caches()
    monkeypatch.setattr(mcp_media, '_voice_ready', lambda: (False, 'voice_model_not_cached'))
    monkeypatch.setattr(transcribe_db, 'transcribe_server_ids', lambda *args, **kwargs: pytest.fail('must not transcribe'))
    result = mcp_media.voice_transcripts(SAMPLE_WXID)
    assert result['error'] == 'voice_model_not_cached'
    assert result['messages'] == []


def test_ambiguous_contact_is_never_guessed(monkeypatch):
    import mcp_media
    matches = [('Msg_a', 'wxid_a', 'A'), ('Msg_b', 'wxid_b', 'B')]
    monkeypatch.setattr(mcp_media.contacts, 'find_contact', lambda *args: matches)
    assert mcp_media.voice_transcripts('duplicate')['error'] == 'contact_ambiguous'
    assert mcp_media.image_messages('duplicate')['summary']['error'] == 'contact_ambiguous'


def test_image_tool_resolves_actual_index_and_returns_bytes(indexed):
    import contacts, db, mcp_media
    stamp = int(time.time())
    row, _ = indexed.add(local_id=100, server_id=9000, stamp=stamp)
    path = Path(row['_db'])
    with sqlite3.connect(path) as connection:
        connection.execute(f'DELETE FROM {SAMPLE_TABLE}')
        connection.execute(
            f'INSERT INTO {SAMPLE_TABLE} VALUES (?,?,?,?,?,?)',
            (100, 9000, stamp, 3, 1, bytes.fromhex(row['msg_hex'])),
        )
    contacts.invalidate_cache()
    db.reset_caches()
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=3)
    assert result['summary']['count'] == 1
    assert result['summary']['image_count'] == 1
    assert result['summary']['messages'][0]['status'] == 'resolved'
    assert result['images'] == [{'data': PNG, 'format': 'png'}]
    assert 'path' not in str(result['summary'])


def test_image_tool_recovers_resource_when_message_row_is_missing(indexed):
    import contacts, db, mcp_media
    indexed.add(local_id=100, server_id=9000, stamp=int(time.time()))
    contacts.invalidate_cache()
    db.reset_caches()
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=3)
    assert result['summary']['count'] == 1
    assert result['summary']['image_count'] == 1
    message = result['summary']['messages'][0]
    assert message['status'] == 'resolved'
    assert message['message']['source'] == 'resource_index_only'
    assert message['message']['warning'] == 'message_row_missing'
    assert result['images'] == [{'data': PNG, 'format': 'png'}]


def test_image_size_cap_returns_metadata_without_image(indexed, monkeypatch):
    import contacts, db, mcp_media
    stamp = int(time.time())
    row, _ = indexed.add(local_id=100, server_id=9000, stamp=stamp)
    with sqlite3.connect(row['_db']) as connection:
        connection.execute(f'DELETE FROM {SAMPLE_TABLE}')
        connection.execute(
            f'INSERT INTO {SAMPLE_TABLE} VALUES (?,?,?,?,?,?)',
            (100, 9000, stamp, 3, 1, bytes.fromhex(row['msg_hex'])),
        )
    contacts.invalidate_cache()
    db.reset_caches()
    monkeypatch.setattr(mcp_media, 'IMAGE_MAX_BYTES', len(PNG) - 1)
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=1)
    assert result['images'] == []
    assert result['summary']['messages'][0]['status'] == 'image_too_large'


def test_received_file_returns_text_and_private_export(monkeypatch, tmp_path):
    import mcp_media
    source = tmp_path / 'msg' / 'file' / '2026-01' / 'report.txt'
    source.parent.mkdir(parents=True)
    source.write_text('synthetic received document', encoding='utf-8')
    monkeypatch.setattr(mcp_media.db, 'get_account_files_dir', lambda: str(tmp_path))
    monkeypatch.setenv('WECHAT_MCP_EXPORT_DIR', str(tmp_path / 'private-export'))
    result = mcp_media.read_received_file('report')
    assert result['status'] == 'ok'
    assert result['content'] == 'synthetic received document'
    exported = Path(result['export_path'])
    assert exported.read_text(encoding='utf-8') == source.read_text(encoding='utf-8')
    assert exported != source
    if os.name != 'nt':
        assert stat.S_IMODE(exported.stat().st_mode) == 0o600
        assert stat.S_IMODE(exported.parent.stat().st_mode) == 0o700


def test_received_file_requires_file_id_for_duplicate_names(monkeypatch, tmp_path):
    import mcp_media
    for folder, content in [('one', 'first'), ('two', 'second')]:
        path = tmp_path / 'msg' / 'file' / folder / 'same.txt'
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding='utf-8')
    monkeypatch.setattr(mcp_media.db, 'get_account_files_dir', lambda: str(tmp_path))
    monkeypatch.setenv('WECHAT_MCP_EXPORT_DIR', str(tmp_path / 'private-export'))
    ambiguous = mcp_media.read_received_file('same')
    assert ambiguous['error'] == 'file_ambiguous'
    assert len(ambiguous['candidates']) == 2
    selected = mcp_media.read_received_file('same.txt', file_id=ambiguous['candidates'][0]['file_id'])
    assert selected['status'] == 'ok'
    assert selected['content'] in ('first', 'second')


def test_received_file_refuses_symlink_and_honors_size_cap(monkeypatch, tmp_path):
    import mcp_media
    root = tmp_path / 'msg' / 'file'
    root.mkdir(parents=True)
    outside = tmp_path / 'outside.txt'
    outside.write_text('outside', encoding='utf-8')
    try:
        (root / 'linked.txt').symlink_to(outside)
    except OSError:
        pytest.skip('Host does not support unprivileged symlinks')
    monkeypatch.setattr(mcp_media.db, 'get_account_files_dir', lambda: str(tmp_path))
    assert mcp_media.read_received_file('linked')['error'] == 'received_file_not_found'
    (root / 'large.txt').write_text('too large', encoding='utf-8')
    monkeypatch.setattr(mcp_media, 'FILE_MAX_BYTES', 3)
    result = mcp_media.read_received_file('large')
    assert result['error'] == 'file_too_large'
    assert 'export_path' not in result


def test_mcp_image_tool_returns_summary_and_image(monkeypatch):
    import mcp_media, server
    monkeypatch.setattr(mcp_media, 'image_messages', lambda *args: {
        'summary': {'count': 1, 'image_count': 1},
        'images': [{'data': PNG, 'format': 'png'}],
    })
    result = server.wechat_read_images('synthetic')
    assert isinstance(result[0], str)
    assert result[1].to_image_content().mimeType == 'image/png'
    assert result[1].to_image_content().data


def test_media_limits_are_validated():
    import mcp_media
    with pytest.raises(ValueError):
        mcp_media.voice_transcripts('contact', limit=21)
    with pytest.raises(ValueError):
        mcp_media.read_received_file('file', limit=20001)


def test_image_content_survives_mcp_protocol_conversion(monkeypatch):
    import mcp_media, server
    from mcp.shared.memory import create_connected_server_and_client_session
    monkeypatch.setattr(mcp_media, 'image_messages', lambda *args: {
        'summary': {'count': 1, 'image_count': 1},
        'images': [{'data': PNG, 'format': 'png'}],
    })

    async def verify():
        async with create_connected_server_and_client_session(server.mcp) as client:
            result = await client.call_tool('wechat_read_images', {'contact': 'synthetic'})
            assert not result.isError
            assert result.content[0].type == 'text'
            assert result.content[1].type == 'image'
            assert result.content[1].mimeType == 'image/png'
            assert result.content[1].data

    asyncio.run(verify())
