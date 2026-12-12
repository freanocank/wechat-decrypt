"""Conversation-scoped local media for the optional MCP facade."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import time

import contacts
import db
import media_manifest
import message
import query
from received_files import read_local_bytes

VOICE_LIMIT = 20
IMAGE_LIMIT = 10
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_TOTAL_BYTES = 25 * 1024 * 1024


def _contact(contact):
    if not isinstance(contact, str) or not contact.strip():
        return None, {'error': 'contact_required', 'candidates': []}
    matched = contacts.find_contact(contact.strip(), db.get_name2id())
    if not matched:
        return None, {'error': 'contact_not_found', 'candidates': []}
    if len(matched) > 1:
        return None, {
            'error': 'contact_ambiguous',
            'message': '联系人匹配不唯一，请使用具体 wxid 重试。',
            'candidates': [{'wxid': wxid, 'display': display} for _table, wxid, display in matched[:10]],
        }
    return matched[0], None


def _rows(match, days, limit, type_code):
    table = match[0]
    now = int(time.time())
    since = now - days * 86400
    selected = []
    for db_path, tables in query._msg_dbs_tables():
        if table not in tables:
            continue
        rows = db.query(
            db_path,
            'SELECT local_id, server_id, create_time, n.user_name AS sender_wxid '
            f'FROM {query._quoted_identifier(table)} m '
            'LEFT JOIN Name2Id n ON n.rowid=m.real_sender_id '
            f'WHERE create_time>{since} AND create_time<={now} '
            f'AND (local_type & 65535)={int(type_code)} '
            f'ORDER BY create_time DESC LIMIT {limit};',
        )
        selected.extend(rows)
    return sorted(selected, key=lambda row: int(row.get('create_time') or 0), reverse=True)[:limit]


def _resource_image_rows(match, days, limit):
    resource = Path(db.find_data_dir()) / 'message' / 'message_resource.db'
    if not media_manifest._has_schema(resource, {
        'ChatName2Id': {'user_name'},
        'MessageResourceInfo': {'chat_id', 'message_local_id', 'message_svr_id',
                                'message_create_time', 'message_local_type'},
    }):
        return []
    now = int(time.time())
    rows = db.query(
        str(resource),
        'SELECT i.message_local_id AS local_id, i.message_svr_id AS server_id, '
        'i.message_create_time AS create_time, i.message_local_type AS local_type '
        'FROM MessageResourceInfo i JOIN ChatName2Id c ON c.rowid=i.chat_id '
        f'WHERE c.user_name={media_manifest._literal(match[1])} '
        'AND (i.message_local_type & 65535)=3 '
        f'AND i.message_create_time>{now - days * 86400} AND i.message_create_time<={now} '
        f'ORDER BY i.message_create_time DESC LIMIT {limit};',
    )
    for row in rows:
        row['_resource_only'] = True
    return rows


def _image_rows(match, days, limit, include_index_only):
    rows = _rows(match, days, limit, 3)
    if not include_index_only:
        return rows
    try:
        extra = _resource_image_rows(match, days, limit)
    except (OSError, RuntimeError, sqlite3.DatabaseError):
        return rows
    seen = set()
    merged = []
    for row in rows + extra:
        sid = str(row.get('server_id') or '0')
        key = sid if sid != '0' else (str(row['local_id']), int(row['create_time']))
        if key not in seen:
            merged.append(row)
            seen.add(key)
    return sorted(merged, key=lambda row: int(row['create_time']), reverse=True)[:limit]


def _meta(row):
    sender = row.get('sender_wxid')
    result = {
        'time': message.format_time(row['create_time']),
        'direction': '[未知]' if not sender else '[我]' if sender == db.get_my_wxid() else '[对方]',
        'server_id': str(row.get('server_id') or '0'),
    }
    if row.get('_resource_only'):
        result.update(source='resource_index_only', warning='message_row_missing')
    return result


def _voice_ready():
    """Prefer a local large-v3 snapshot, then the cached MLX turbo version."""
    import export_chat
    mac = sys.platform == 'darwin'
    if importlib.util.find_spec('mlx_whisper' if mac else 'faster_whisper') is None:
        return None, 'voice_backend_unavailable'
    models = (['mlx-community--whisper-large-v3-mlx', 'mlx-community--whisper-large-v3-turbo']
              if mac else ['Systran--faster-whisper-large-v3'])
    for name in models:
        folder = Path(export_chat._hf_hub_cache()) / ('models--' + name)
        main = folder / 'refs' / 'main'
        revision = main.read_text().strip() if main.is_file() else ''
        snapshots = (folder / 'snapshots').glob('*')
        for path in sorted(snapshots, key=lambda p: (p.name != revision, p.name)):
            required = ['config.json']
            if mac:
                required.append('weights.safetensors' if (path / 'weights.safetensors').is_file() else 'weights.npz')
            else:
                required.extend(['model.bin', 'tokenizer.json'])
            if all((path / f).is_file() and (path / f).stat().st_size for f in required):
                return str(path.resolve()), None
    return None, 'voice_model_not_cached'


def voice_transcripts(contact, days=7, limit=10):
    """Transcribe the selected conversation's newest voice rows, oldest first."""
    query._validate_window(days, limit)
    if limit is None or limit > VOICE_LIMIT:
        raise ValueError(f'limit must be between 1 and {VOICE_LIMIT} for this tool')
    match, error = _contact(contact)
    if error:
        return error
    rows = _rows(match, days, limit, 34)
    result = {
        'contact': {'wxid': match[1], 'display': match[2]},
        'days': days,
        'count': len(rows),
        'transcribed': 0,
        'messages': [],
    }
    if not rows:
        return result
    import transcribe_db
    server_ids = [str(row.get('server_id') or '0') for row in rows]
    cache = transcribe_db._load_voice_cache()
    transcripts = {sid: cache[sid] for sid in server_ids if sid != '0' and sid in cache}
    missing = [sid for sid in server_ids if sid != '0' and sid not in transcripts]
    if missing:
        model, reason = _voice_ready()
        if not model:
            result.update(error=reason, message='本地语音后端或模型不可用。MCP 不会自动下载模型。')
        else:
            transcripts.update(transcribe_db.transcribe_server_ids(missing, model=model, progress=False, bounded=True))
    for row in reversed(rows):
        meta = _meta(row)
        server_id = meta['server_id']
        transcript = transcripts.get(server_id, '')
        meta.update({
            'status': 'transcribed' if transcript else 'audio_or_transcript_unavailable',
            'transcript': transcript,
        })
        result['transcribed'] += bool(transcript)
        result['messages'].append(meta)
    return result


def image_messages(contact, days=7, limit=3, include_index_only=False):
    """Return a JSON-safe summary and in-memory images for MCP image content."""
    query._validate_window(days, limit)
    if limit is None or limit > IMAGE_LIMIT:
        raise ValueError(f'limit must be between 1 and {IMAGE_LIMIT} for this tool')
    match, error = _contact(contact)
    if error:
        return {'summary': error, 'images': []}
    rows = list(reversed(_image_rows(match, days, limit, include_index_only)))
    summary = {
        'contact': {'wxid': match[1], 'display': match[2]},
        'days': days,
        'count': len(rows),
        'image_count': 0,
        'messages': [],
    }
    if not rows:
        return {'summary': summary, 'images': []}
    index = media_manifest.ImageIndex(Path(db.find_data_dir()), match[1], rows)
    try:
        account = Path(db.get_account_files_dir())
    except (FileNotFoundError, PermissionError):
        account = None
    images = []
    remaining = IMAGE_TOTAL_BYTES
    for row in rows:
        item = {'message': _meta(row), 'images': []}
        links, reason = index.resolve(row)
        item['status'] = reason or 'file_missing_or_unreadable'
        if links and account is None:
            item['status'] = 'attachment_directory_missing'
        elif links:
            image, source, error = _message_image(index, row, links, account, remaining)
            if image:
                size = len(image['data'])
                remaining -= size
                info = {'index': len(images), 'bytes': size, 'mime_type': 'image/' + image['format']}
                if source:
                    info['source'] = source
                item['images'].append(info)
                item['status'] = 'resolved'
                images.append(image)
            else:
                item['status'] = error
        summary['messages'].append(item)
    summary['image_count'] = len(images)
    return {'summary': summary, 'images': images}


def _message_image(index, row, links, account, remaining):
    """Try registered attachments before WeChat's message-specific local previews."""
    error = 'file_missing_or_unreadable'
    for link in sorted(links, key=lambda r: ('_t.' in r['file_name'], '_h.' in r['file_name'])):
        path, reason = media_manifest.image_source(link, account)
        if not path:
            return None, None, reason
        try:
            image, error = _read_image(path, account, remaining)
        except PermissionError:
            return None, None, 'file_missing_or_unreadable'
        except (OSError, RuntimeError):
            continue
        if image:
            return image, None, None

    # ImageTemp has no server ID. A local ID and timestamp can repeat across
    # shards, so require one unambiguous resource and a real message row.
    key = str(row['local_id']), int(row['create_time'])
    if (error not in ('encrypted_unsupported', 'file_missing_or_unreadable')
            or row.get('_resource_only') or not int(row.get('server_id') or 0)
            or len(index.resources.get(key, ())) != 1):
        return None, None, error

    # ImageIndex restricts dir1 to the selected conversation's digest.
    month = time.strftime('%Y-%m', time.localtime(key[1]))
    folder = account / 'cache' / month / 'Message' / links[0]['dir1_name'] / 'ImageTemp'
    prefix = f'{int(row["local_id"])}_{key[1]}_'
    for suffix, source in (('hd_temp', 'image_cache_hd'), ('mid_temp_convert', 'image_cache_mid'),
                           ('mid_temp', 'image_cache_mid')):
        try:
            image, reason = _read_image(folder / (prefix + suffix), account, remaining)
        except PermissionError:
            break
        except (OSError, RuntimeError):
            continue
        if image:
            if _preview_complete(image):
                return image, source, None
            error = 'incomplete_cache_image'
        elif reason != 'unsupported_image_format':
            error = reason
    return None, None, error


def _preview_complete(image):
    """A temporary download can have a valid header but no end marker yet."""
    data = image['data']
    if image['format'] == 'webp':
        return int.from_bytes(data[4:8], 'little') + 8 == len(data)
    endings = {'png': b'\x00\x00\x00\x00IEND\xae\x42\x60\x82', 'jpeg': b'\xff\xd9', 'gif': b';'}
    return data.endswith(endings[image['format']])


def _read_image(source, account, remaining):
    try:
        data = read_local_bytes(account, source, min(remaining, IMAGE_MAX_BYTES))
    except ValueError:
        return None, 'image_too_large' if remaining >= IMAGE_MAX_BYTES else 'image_total_size_exceeded'
    if data.startswith(b'wxgf'):
        import wxgf
        try:
            data = wxgf.decode(data)
        except ValueError as exc:
            return None, str(exc)
        if len(data) > min(IMAGE_MAX_BYTES, remaining):
            return None, 'image_too_large' if len(data) > IMAGE_MAX_BYTES else 'image_total_size_exceeded'
    suffix = media_manifest._image_suffix(data[:12])
    if not suffix:
        return None, 'encrypted_unsupported' if source.suffix.lower() == '.dat' else 'unsupported_image_format'
    return {'data': data, 'format': 'jpeg' if suffix == '.jpg' else suffix[1:]}, None
