import asyncio
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from conftest import SAMPLE_TABLE, SAMPLE_WXID, own_test_files
import received_files
from test_media_manifest import PNG, indexed  # noqa: F401


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    import config, contacts, transcribe_db
    monkeypatch.delenv('WECHAT_ACCOUNT', raising=False)
    monkeypatch.setattr(config, 'CONTACTS_FILE', str(tmp_path / 'contacts.json'))
    monkeypatch.setattr(transcribe_db, 'VOICE_CACHE', str(tmp_path / 'voice_cache.json'))
    contacts.invalidate_cache()
    yield
    contacts.invalidate_cache()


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
    monkeypatch.setattr(mcp_media, '_voice_ready', lambda: ('cached-model', None))
    called = {}

    def transcribe(server_ids, model, progress=True, bounded=False):
        assert bounded
        assert model == 'cached-model'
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
    assert result['messages'][0]['transcript'] == ''


def test_ambiguous_contact_is_never_guessed(win_backend, monkeypatch):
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
    own_test_files(*indexed.source.rglob('*'))
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=3)
    assert result['summary']['count'] == 1
    assert result['summary']['image_count'] == 1
    assert result['summary']['messages'][0]['status'] == 'resolved'
    assert result['images'] == [{'data': PNG, 'format': 'png'}]
    assert 'path' not in str(result['summary'])


def _preview_fixture(indexed, stamp, *, content=b'opaque', insert=True):
    import contacts, db
    row, _ = indexed.add(local_id=100, server_id=9000, stamp=stamp, content=content)
    if insert:
        with sqlite3.connect(row['_db']) as connection:
            connection.execute(f'DELETE FROM {SAMPLE_TABLE}')
            connection.execute(f'INSERT INTO {SAMPLE_TABLE} VALUES (100,9000,?,3,1,?)',
                               (stamp, bytes.fromhex(row['msg_hex'])))
    contacts.invalidate_cache()
    db.reset_caches()
    month = time.strftime('%Y-%m', time.localtime(stamp))
    folder = indexed.source / 'cache' / month / 'Message' / SAMPLE_TABLE[4:] / 'ImageTemp'
    folder.mkdir(parents=True)
    return folder / f'100_{stamp}_hd_temp', folder / f'100_{stamp}_mid_temp_convert'


@pytest.mark.parametrize('variant', ['original', 'hd', 'mid', 'mid_unconverted'])
def test_image_preview_priority_and_source(indexed, monkeypatch, variant):
    import mcp_media, wxgf
    original = PNG + b'original' if variant == 'original' else b'opaque'
    hd, mid = _preview_fixture(indexed, int(time.time()), content=original)
    hd.write_bytes(PNG[:-12] if variant.startswith('mid') else PNG)
    if variant == 'mid_unconverted':
        mid = mid.with_name(mid.name.removesuffix('_convert'))
    mid.write_bytes(b'wxgf synthetic')
    own_test_files(*indexed.source.rglob('*'))

    def decode(data):
        assert variant.startswith('mid') and data == b'wxgf synthetic'
        return PNG

    monkeypatch.setattr(wxgf, 'decode', decode)
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=1)
    assert result['images'] == [{'data': original if variant == 'original' else PNG, 'format': 'png'}]
    item = result['summary']['messages'][0]
    assert item['status'] == 'resolved'
    expected = None if variant == 'original' else 'image_cache_' + variant.split('_')[0]
    assert item['images'][0].get('source') == expected
    assert str(indexed.source) not in str(result['summary'])


@pytest.mark.parametrize('case', ['partial', 'collision', 'wrong_chat', 'wrong_time', 'wrong_id',
                                  'resource_only', 'oversized', 'link'])
def test_image_preview_is_bound_to_one_complete_message(indexed, monkeypatch, case):
    import mcp_media
    stamp = int(time.time())
    hd, _ = _preview_fixture(indexed, stamp, insert=case != 'resource_only')
    expected = 'encrypted_unsupported'
    if case == 'collision':
        indexed.add(local_id=100, server_id=9001, stamp=stamp, identifier='b' * 32)
    elif case == 'wrong_chat':
        hd = hd.parents[2] / ('b' * 32) / 'ImageTemp' / hd.name
        hd.parent.mkdir(parents=True)
    elif case == 'wrong_time':
        hd = hd.with_name(f'100_{stamp-1}_hd_temp')
    elif case == 'wrong_id':
        hd = hd.with_name(f'101_{stamp}_hd_temp')
    elif case == 'partial':
        expected = 'incomplete_cache_image'
    elif case == 'oversized':
        expected = 'image_too_large'
        monkeypatch.setattr(mcp_media, 'IMAGE_MAX_BYTES', len(PNG) - 1)
    if case == 'link':
        if os.name == 'nt':
            pytest.skip('Link creation can require privileges on Windows')
        target = indexed.output / 'outside.png'
        target.write_bytes(PNG)
        hd.symlink_to(target)
    else:
        hd.write_bytes(PNG[:-12] if case == 'partial' else PNG)
    own_test_files(*(p for p in indexed.source.rglob('*') if not p.is_symlink()))
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=1, include_index_only=case == 'resource_only')
    assert result['images'] == []
    assert result['summary']['messages'][0]['status'] == expected


def test_image_tool_recovers_resource_when_message_row_is_missing(indexed):
    import contacts, db, mcp_media
    indexed.add(local_id=100, server_id=9000, stamp=int(time.time()))
    contacts.invalidate_cache()
    db.reset_caches()
    own_test_files(*indexed.source.rglob('*'))
    assert mcp_media.image_messages(SAMPLE_WXID)['images'] == []
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=3, include_index_only=True)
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
    own_test_files(*indexed.source.rglob('*'))
    result = mcp_media.image_messages(SAMPLE_WXID, days=1, limit=1)
    assert result['images'] == []
    assert result['summary']['messages'][0]['status'] == 'image_too_large'


def test_received_file_returns_text_and_private_export(monkeypatch, tmp_path):
    source = tmp_path / 'msg' / 'file' / '2026-01' / 'report.txt'
    source.parent.mkdir(parents=True)
    source.write_text('synthetic received document', encoding='utf-8')
    own_test_files(tmp_path, tmp_path / 'msg', *(p for p in (tmp_path / 'msg').rglob('*') if not p.is_symlink()))
    monkeypatch.setattr(received_files.db, 'get_account_files_dir', lambda: str(tmp_path))
    monkeypatch.setenv('WECHAT_MCP_EXPORT_DIR', str(tmp_path / 'private-export'))
    result = received_files.read_received_file('report', export=True)
    assert result['status'] == 'ok'
    assert result['content'] == 'synthetic received document'
    exported = Path(result['export_path'])
    assert exported.read_text(encoding='utf-8') == source.read_text(encoding='utf-8')
    assert exported != source
    if os.name != 'nt':
        assert stat.S_IMODE(exported.stat().st_mode) == 0o600
        assert stat.S_IMODE(exported.parent.stat().st_mode) == 0o700


def test_received_file_requires_file_id_for_duplicate_names(monkeypatch, tmp_path):
    for folder, content in [('one', 'first'), ('two', 'second')]:
        path = tmp_path / 'msg' / 'file' / folder / 'same.txt'
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding='utf-8')
    own_test_files(tmp_path, tmp_path / 'msg', *(p for p in (tmp_path / 'msg').rglob('*') if not p.is_symlink()))
    monkeypatch.setattr(received_files.db, 'get_account_files_dir', lambda: str(tmp_path))
    monkeypatch.setenv('WECHAT_MCP_EXPORT_DIR', str(tmp_path / 'private-export'))
    ambiguous = received_files.read_received_file('same')
    assert ambiguous['error'] == 'file_ambiguous'
    assert len(ambiguous['candidates']) == 2
    selected = received_files.read_received_file('same.txt', file_id=ambiguous['candidates'][0]['file_id'])
    assert selected['status'] == 'ok'
    assert selected['content'] in ('first', 'second')


def test_received_file_refuses_symlink_and_honors_size_cap(monkeypatch, tmp_path):
    root = tmp_path / 'msg' / 'file'
    root.mkdir(parents=True)
    outside = tmp_path / 'outside.txt'
    outside.write_text('outside', encoding='utf-8')
    try:
        (root / 'linked.txt').symlink_to(outside)
    except OSError:
        pytest.skip('Host does not support unprivileged symlinks')
    own_test_files(tmp_path, tmp_path / 'msg', *(p for p in (tmp_path / 'msg').rglob('*') if not p.is_symlink()))
    monkeypatch.setattr(received_files.db, 'get_account_files_dir', lambda: str(tmp_path))
    assert received_files.read_received_file('linked')['error'] == 'received_file_not_found'
    (root / 'large.txt').write_text('too large', encoding='utf-8')
    own_test_files(root / 'large.txt')
    monkeypatch.setattr(received_files, 'FILE_MAX_BYTES', 3)
    result = received_files.read_received_file('large')
    assert result['error'] == 'file_too_large'
    assert 'export_path' not in result


def test_mcp_image_tool_returns_summary_and_image(monkeypatch):
    import mcp_media, server
    monkeypatch.setattr(mcp_media, 'image_messages', lambda *args: {
        'summary': {'count': 1, 'image_count': 1},
        'images': [{'data': PNG, 'format': 'png'}],
    })
    result = server.wechat_read_images('synthetic')
    assert result[0].type == 'text'
    assert result[1].mimeType == 'image/png'
    assert result[1].data


def test_media_limits_are_validated():
    import mcp_media
    with pytest.raises(ValueError):
        mcp_media.voice_transcripts('contact', limit=21)
    with pytest.raises(ValueError):
        received_files.read_received_file('file', limit=20001)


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


def test_images_and_file_candidates_follow_account_switch(indexed, monkeypatch):
    import shutil
    import db, mcp_media, transcribe_db
    now = int(time.time())
    row, image = indexed.add(stamp=now)
    first = indexed.source
    second = first.with_name('wxid_test002_b3c5')
    mirror_a = indexed.storage.parent
    mirror_b = mirror_a.with_name(second.name)
    with sqlite3.connect(row['_db']) as con:
        con.execute(f'INSERT INTO {SAMPLE_TABLE} VALUES (10,1010,?,3,1,?)', (now, b''))
        con.execute(f'INSERT INTO {SAMPLE_TABLE} VALUES (11,1011,?,34,1,?)', (now, b''))
    shutil.copytree(mirror_a, mirror_b)
    shutil.copytree(first, second)
    own_test_files(mirror_b, *mirror_b.rglob('*'))
    for source in (first, second):
        (source / image.relative_to(first)).write_bytes(PNG + source.name.encode())
        for month in ('2026-01', '2026-02'):
            path = source / 'msg/file' / month / 'same.txt'
            path.parent.mkdir(parents=True)
            path.write_text(source.name)
        own_test_files(source, *source.rglob('*'))
        monkeypatch.setenv('WECHAT_ACCOUNT', source.name)
        state = Path(transcribe_db.VOICE_CACHE).parent / '.private' / source.name
        state.mkdir(parents=True)
        own_test_files(state.parent, state)
        transcribe_db._save_voice_cache({'1011': source.name})
        own_test_files(state / 'voice_cache.json')
    monkeypatch.setattr(mcp_media, '_voice_ready', lambda: pytest.fail('cache hit needs no backend'))
    previous = ''
    for source in (first, second, first):
        monkeypatch.setenv('WECHAT_ACCOUNT', source.name)
        assert Path(db.get_account_files_dir()) == source
        assert mcp_media.image_messages(SAMPLE_WXID)['images'][0]['data'] == PNG + source.name.encode()
        assert mcp_media.voice_transcripts(SAMPLE_WXID)['messages'][0]['transcript'] == source.name
        if previous:
            result = received_files.read_received_file('same.txt', file_id=previous)
            assert result['error'] == 'received_file_not_found'
        candidates = received_files.read_received_file('same.txt')['candidates']
        assert [f['folder'] for f in candidates] == ['2026-01', '2026-02']
        previous = candidates[0]['file_id']
        result = received_files.read_received_file('same.txt', file_id=previous)
        assert result['content'] == source.name
        assert 'export_path' not in result


def test_numbered_media_shards_and_conflicts(win_backend):
    import db, transcribe_db
    folder = Path(db.find_data_dir()) / 'message'
    for suffix in ('2', '10', 'old'):
        path = folder / f'media_{suffix}.db'
        with sqlite3.connect(path) as con:
            con.execute('CREATE TABLE VoiceInfo(svr_id INTEGER, voice_data BLOB)')
            con.execute('INSERT INTO VoiceInfo VALUES (42, ?)', (b'voice',))
        own_test_files(path)
    assert [Path(p).name for p in db.get_media_dbs()] == ['media_0.db', 'media_2.db', 'media_10.db']
    assert transcribe_db._fetch_blobs([42, 'invalid']) == {'42': b'voice'}
    with sqlite3.connect(folder / 'media_10.db') as con:
        con.execute("UPDATE VoiceInfo SET voice_data=X'FF'")
    with pytest.raises(ValueError, match='Conflicting'):
        transcribe_db._fetch_blobs([42])


def test_model_must_have_local_files(tmp_path, monkeypatch):
    import mcp_media
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path))
    monkeypatch.setattr(mcp_media.importlib.util, 'find_spec', lambda name: True)
    mac = mcp_media.sys.platform == 'darwin'
    name = 'mlx-community--whisper-large-v3-turbo' if mac else 'Systran--faster-whisper-large-v3'
    snapshot = tmp_path / ('models--' + name) / 'snapshots' / 'test'
    snapshot.mkdir(parents=True)
    (snapshot / 'config.json').write_text('{}')
    assert mcp_media._voice_ready() == (None, 'voice_model_not_cached')
    for filename in (['weights.safetensors'] if mac else ['model.bin', 'tokenizer.json']):
        (snapshot / filename).write_bytes(b'test')
    assert mcp_media._voice_ready() == (str(snapshot.resolve()), None)


def test_encrypted_or_unrelated_images_are_not_returned(indexed):
    import mcp_media
    indexed.add(stamp=int(time.time()), content=b'opaque')
    indexed.add(stamp=int(time.time()), chat_id=2, local_id=22, identifier='b'*32)
    own_test_files(*indexed.source.rglob('*'))
    result = mcp_media.image_messages(SAMPLE_WXID, include_index_only=True)
    assert result['images'] == []
    assert result['summary']['count'] == 1
    assert result['summary']['messages'][0]['status'] == 'encrypted_unsupported'


def test_file_bounds_and_private_default(tmp_path, monkeypatch):
    root = tmp_path / 'msg' / 'file'
    root.mkdir(parents=True)
    (root / 'report.txt').write_text('123456789')
    (root / 'picture.png').write_bytes(PNG)
    own_test_files(tmp_path, *tmp_path.rglob('*'))
    monkeypatch.setattr(received_files.db, 'get_account_files_dir', lambda: str(tmp_path))
    monkeypatch.setenv('WECHAT_MCP_EXPORT_DIR', str(tmp_path / 'copies'))
    for name in ('../x', 'c:\\file', '*.txt', '/tmp/report'):
        assert received_files.read_received_file(name)['error'] == 'file_name_only'
    result = received_files.read_received_file('report', limit=4)
    assert result['content'] == '1234' and result['truncated'] is True
    assert 'export_path' not in result
    assert received_files.read_received_file('picture')['status'] == 'visual_required'
    assert not (tmp_path / 'copies').exists()


def test_wxgf_preview_rejects_invalid_input_and_missing_decoder(monkeypatch):
    import wxgf
    with pytest.raises(ValueError, match='wxgf_decode_failed'):
        wxgf.decode(b'wxgf' + b'\x00' * 10)
    frame = b''.join(b'\x00\x00\x01' + bytes([kind << 1, 1]) for kind in (32, 33, 34, 19))
    monkeypatch.setattr(wxgf.shutil, 'which', lambda name: None)
    with pytest.raises(ValueError, match='wxgf_decoder_unavailable'):
        wxgf.decode(b'wxgf' + b'\x00' * 10 + frame)


def test_rpc_voice_cache_and_one_document(tmp_path, win_backend, monkeypatch):
    import json
    import server, transcribe_db
    from mcp.shared.memory import create_connected_server_and_client_session
    _insert(win_backend, 30, 3000, 34, int(time.time()))
    transcribe_db._save_voice_cache({'3000': 'hello'})
    files = tmp_path / 'account' / 'msg' / 'file'
    files.mkdir(parents=True)
    (files / 'memo.txt').write_text('hello document')
    own_test_files(tmp_path / 'account', files.parent, files, files / 'memo.txt',
                   Path(transcribe_db.VOICE_CACHE))
    monkeypatch.setattr(received_files.db, 'get_account_files_dir', lambda: str(tmp_path / 'account'))

    async def verify():
        async with create_connected_server_and_client_session(server.mcp) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 9
            voice = await client.call_tool('wechat_transcribe_voice', {'contact': SAMPLE_WXID})
            assert not voice.isError
            assert json.loads(voice.content[0].text)['messages'][0]['transcript'] == 'hello'
            file = await client.call_tool('wechat_read_received_file', {'name': 'memo.txt'})
            assert not file.isError
            result = json.loads(file.content[0].text)
            assert result['content'] == 'hello document'
            assert 'export_path' not in result
    asyncio.run(verify())


def test_embedded_server_imports_without_working_directory(tmp_path):
    path = Path(__file__).resolve().parents[1] / 'server.py'
    code = (
        "import asyncio,runpy,sys; "
        "server = runpy.run_path(sys.argv[1]); "
        "print(len(asyncio.run(server['mcp'].list_tools())))"
    )
    output = subprocess.check_output([sys.executable, '-I', '-c', code, str(path)],
                                     cwd=tmp_path, env={**os.environ, 'WECHAT_MCP_MODE': 'full'},
                                     timeout=45)
    assert output.strip() == b'9'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows stdio and SQLite mirror')
def test_windows_excel_after_stdio_reader_starts(win_backend, tmp_path):
    """An in-process call misses Windows DLL loading while stdin is in use."""
    import json
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    openpyxl = pytest.importorskip('openpyxl')
    pytest.importorskip('numpy')
    source = tmp_path / 'original'
    account = next(Path(win_backend).iterdir()).name
    (source / account / 'db_storage').mkdir(parents=True)
    files = source / account / 'msg/file/2026-01'
    files.mkdir(parents=True)
    workbook = openpyxl.Workbook()
    workbook.active.append(['units', 340])
    workbook.save(files / 'report.xlsx')
    workbook.close()
    own_test_files(source, *source.rglob('*'))
    params = StdioServerParameters(
        command=sys.executable, args=['-I', str(Path(__file__).resolve().parents[1] / 'server.py')],
        env={'WECHAT_ACCOUNT': account, 'WECHAT_DECRYPTED_DIR': str(win_backend),
             'WECHAT_DATA_ROOT': str(source), 'WECHAT_MCP_MODE': 'full'},
    )

    async def verify():
        async with stdio_client(params) as pair, ClientSession(*pair) as client:
            await client.initialize()
            await client.list_tools()
            result = await client.call_tool('wechat_read_received_file', {'name': 'report.xlsx'})
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert '340' in data['content']
            assert 'export_path' not in data

    asyncio.run(asyncio.wait_for(verify(), timeout=60))
