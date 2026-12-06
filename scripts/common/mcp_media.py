"""Bounded voice, image and received-file access for the MCP facade."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

SKILL_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILL_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import contacts  # noqa: E402
import db  # noqa: E402
import message  # noqa: E402
import query  # noqa: E402

VOICE_LIMIT = 20
IMAGE_LIMIT = 10
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_TOTAL_BYTES = 25 * 1024 * 1024
FILE_MAX_BYTES = 100 * 1024 * 1024
FILE_TEXT_LIMIT = 20000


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
            'SELECT local_id, server_id, create_time, local_type, real_sender_id, '
            'hex(message_content) AS message_hex, n.user_name AS sender_wxid '
            f'FROM {query._quoted_identifier(table)} m '
            'LEFT JOIN Name2Id n ON n.rowid=m.real_sender_id '
            f'WHERE create_time>{since} AND create_time<={now} '
            f'AND (local_type & 65535)={int(type_code)} '
            f'ORDER BY create_time DESC LIMIT {limit};',
        )
        for row in rows:
            row['_db'] = db_path
        selected.extend(rows)
    return sorted(selected, key=lambda row: int(row.get('create_time') or 0), reverse=True)[:limit]


def _resource_image_rows(match, days, limit):
    import media_manifest
    resource = Path(db.find_data_dir()) / 'message' / 'message_resource.db'
    if not resource.is_file():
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
        row['_db'] = str(resource)
        row['message_hex'] = ''
        row['_resource_only'] = True
    return rows


def _image_rows(match, days, limit):
    rows = _rows(match, days, limit, 3)
    identities = {
        str(row.get('server_id') or '0') if str(row.get('server_id') or '0') != '0'
        else f"{row.get('local_id')}:{row.get('create_time')}"
        for row in rows
    }
    recovered = []
    for row in _resource_image_rows(match, days, limit):
        server_id = str(row.get('server_id') or '0')
        identity = server_id if server_id != '0' else f"{row.get('local_id')}:{row.get('create_time')}"
        if identity not in identities:
            recovered.append(row)
    return sorted(rows + recovered, key=lambda row: int(row.get('create_time') or 0), reverse=True)[:limit]


def _meta(row):
    formatted = query._fmt_msg(row)
    result = {
        'time': formatted['time'],
        'direction': formatted['direction'],
        'server_id': str(row.get('server_id') or '0'),
    }
    if row.get('_resource_only'):
        result['source'] = 'resource_index_only'
        result['warning'] = 'message_row_missing'
    return result


def _voice_ready():
    module = 'mlx_whisper' if sys.platform == 'darwin' else 'faster_whisper'
    if importlib.util.find_spec(module) is None:
        return False, 'voice_backend_unavailable'
    import export_chat
    if not export_chat.model_cached():
        return False, 'voice_model_not_cached'
    return True, None


def voice_transcripts(contact, days=7, limit=10):
    """Transcribe the selected conversation's newest voice rows, oldest first."""
    query._validate_window(days, limit)
    if limit > VOICE_LIMIT:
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
    ready, reason = _voice_ready()
    if not ready:
        result['error'] = reason
        result['message'] = '本地语音后端或模型不可用；MCP 不会自动下载模型。'
        return result
    server_ids = [str(row.get('server_id') or '0') for row in rows]
    import transcribe_db
    transcripts = transcribe_db.transcribe_server_ids(server_ids, progress=False)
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


def image_messages(contact, days=7, limit=3):
    """Return a JSON-safe summary and in-memory images for MCP image content."""
    query._validate_window(days, limit)
    if limit > IMAGE_LIMIT:
        raise ValueError(f'limit must be between 1 and {IMAGE_LIMIT} for this tool')
    match, error = _contact(contact)
    if error:
        return {'summary': error, 'images': []}
    rows = list(reversed(_image_rows(match, days, limit)))
    summary = {
        'contact': {'wxid': match[1], 'display': match[2]},
        'days': days,
        'count': len(rows),
        'image_count': 0,
        'messages': [],
    }
    if not rows:
        return {'summary': summary, 'images': []}
    import media_manifest
    images = []
    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix='wechat-mcp-images-') as directory:
        output = Path(directory) / 'images.txt'
        manifest = media_manifest.export_images(rows, match[1], match[0], output, v2_wxid=db.get_my_wxid())
        for row, entry in zip(rows, manifest['entries']):
            item = {'message': _meta(row), 'status': entry['status'], 'images': []}
            if entry.get('reason'):
                item['reason'] = entry['reason']
            for exported in entry.get('files', []):
                path = output.parent / exported['path']
                try:
                    size = path.stat().st_size
                    if size > IMAGE_MAX_BYTES:
                        raise ValueError('image_too_large')
                    if total_bytes + size > IMAGE_TOTAL_BYTES:
                        raise ValueError('image_total_size_exceeded')
                    data = path.read_bytes()
                except OSError:
                    item['status'] = 'file_missing_or_unreadable'
                    continue
                except ValueError as failure:
                    item['status'] = str(failure)
                    continue
                suffix = path.suffix.lower().lstrip('.')
                image_format = 'jpeg' if suffix in ('jpg', 'jpeg') else suffix
                images.append({'data': data, 'format': image_format})
                item['images'].append({'index': len(images) - 1, 'bytes': size, 'mime_type': f'image/{image_format}'})
                total_bytes += size
            if item['images']:
                item['status'] = 'resolved'
            summary['messages'].append(item)
    summary['image_count'] = len(images)
    return {'summary': summary, 'images': images}


def _file_id(root, path):
    relative = path.relative_to(root).as_posix()
    return hashlib.sha256(relative.encode('utf-8')).hexdigest()[:24]


def _find_received_file(name, file_id=''):
    if not isinstance(name, str) or not name.strip():
        return None, {'error': 'file_name_required', 'candidates': []}
    root = Path(db.get_account_files_dir()) / 'msg' / 'file'
    if not root.is_dir():
        return None, {'error': 'received_file_directory_missing', 'candidates': []}
    root = root.resolve()
    needle = name.strip().casefold()
    matches = []
    for directory, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = [part for part in directories if not (Path(directory) / part).is_symlink()]
        for filename in filenames:
            if needle not in filename.casefold():
                continue
            path = Path(directory) / filename
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(root):
                continue
            matches.append(resolved)
    if file_id:
        matches = [path for path in matches if _file_id(root, path) == file_id]
    exact = [path for path in matches if path.name.casefold() == needle]
    if exact:
        matches = exact
    matches = sorted(set(matches), key=lambda path: path.relative_to(root).as_posix())
    if not matches:
        return None, {'error': 'received_file_not_found', 'candidates': []}
    if len(matches) > 1:
        candidates = []
        for path in matches[:20]:
            stat = path.stat()
            candidates.append({'file_id': _file_id(root, path), 'name': path.name, 'bytes': stat.st_size})
        return None, {
            'error': 'file_ambiguous',
            'message': '多个接收文件匹配，请使用 file_id 重试。',
            'candidates': candidates,
        }
    return (root, matches[0]), None


def _export_file(source):
    base = Path(os.environ.get('WECHAT_MCP_EXPORT_DIR', str(SKILL_DIR / 'wechat_media' / 'mcp'))).expanduser()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(base, 0o700)
    directory = Path(tempfile.mkdtemp(prefix='file-', dir=base))
    os.chmod(directory, 0o700)
    destination = directory / source.name
    try:
        with source.open('rb') as reader:
            before = os.fstat(reader.fileno())
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, 'wb') as writer:
                    shutil.copyfileobj(reader, writer)
                after = os.fstat(reader.fileno())
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError('file_changed_during_export')
            except Exception:
                destination.unlink(missing_ok=True)
                raise
        os.chmod(destination, 0o600)
    except OSError as failure:
        raise ValueError('file_missing_or_unreadable') from failure
    return destination


def read_received_file(name, limit=8000, file_id=''):
    """Extract text and privately export one unambiguous received file."""
    if type(limit) is not int or not 1 <= limit <= FILE_TEXT_LIMIT:
        raise ValueError(f'limit must be between 1 and {FILE_TEXT_LIMIT}')
    selected, error = _find_received_file(name, file_id)
    if error:
        return error
    root, source = selected
    size = source.stat().st_size
    result = {
        'file': {'file_id': _file_id(root, source), 'name': source.name, 'bytes': size},
    }
    if size > FILE_MAX_BYTES:
        result['error'] = 'file_too_large'
        result['max_bytes'] = FILE_MAX_BYTES
        return result
    destination = _export_file(source)
    result['export_path'] = str(destination)
    import read_doc
    content = read_doc.read_file(str(destination), limit)
    if content.startswith(read_doc.VISUAL_MARK):
        result['status'] = 'exported_visual'
        result['message'] = '该文件需要视觉读取；请让 Agent 对 export_path 使用其图片/文件读取工具。'
    else:
        result['status'] = 'ok'
        result['content'] = content
    return result


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2)
