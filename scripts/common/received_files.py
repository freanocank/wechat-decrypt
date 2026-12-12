"""Read one authorized attachment without taking a filesystem path from MCP."""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile

import account_scope
import db
import read_doc

FILE_MAX_BYTES = 100 * 1024 * 1024
FILE_TEXT_LIMIT = 20000
DEFAULT_EXPORT = Path(__file__).resolve().parents[2] / 'wechat_media' / 'mcp'


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _check_path(account, path):
    account_scope.require_scope(account)
    current = account
    for part in path.relative_to(account).parts:
        current /= part
        account_scope.require_scope(current)


def read_local_bytes(account, source, max_bytes, expected=None):
    """Only read a bounded regular file under the original selected account."""
    _check_path(account, source)
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode) or (expected and _signature(before) != expected):
        raise OSError('file_changed')
    if before.st_size > max_bytes:
        raise ValueError('file_too_large')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(source, flags), 'rb') as handle:
        if _signature(os.fstat(handle.fileno())) != _signature(before):
            raise OSError('file_changed')
        data = handle.read(before.st_size + 1)
        if len(data) != before.st_size or _signature(os.fstat(handle.fileno())) != _signature(before):
            raise OSError('file_changed')
    return data


def _allowed_directory(path):
    try:
        account_scope.require_scope(path)
        return path.is_dir()
    except OSError:
        return False


def _find_received_file(name, file_id):
    if not isinstance(name, str) or not name.strip() or name.strip() in ('.', '..'):
        return None, {'error': 'file_name_required'}
    if any(c in name for c in '/\\:\x00*?'):
        return None, {'error': 'file_name_only'}
    account = Path(db.get_account_files_dir())
    root = account / 'msg' / 'file'
    _check_path(account, root)
    if not root.is_dir():
        return None, {'error': 'received_file_directory_missing'}
    needle = name.strip().casefold()
    matches = []
    for directory, directories, filenames in os.walk(root, followlinks=False):
        folder = Path(directory)
        directories[:] = [d for d in directories if _allowed_directory(folder / d)]
        for filename in filenames:
            if needle not in filename.casefold():
                continue
            source = folder / filename
            try:
                account_scope.require_scope(source)
                info = source.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            signature = _signature(info)
            identity = hashlib.sha256(os.fsencode(source) + repr(signature).encode()).hexdigest()[:24]
            if file_id and file_id != identity:
                continue
            metadata = {'file_id': identity, 'name': filename, 'bytes': info.st_size,
                        'folder': folder.relative_to(root).as_posix()}
            matches.append((source, signature, metadata))
    exact = [entry for entry in matches if entry[0].name.casefold() == needle]
    matches = sorted(exact or matches)
    if not matches:
        return None, {'error': 'received_file_not_found'}
    if len(matches) > 1:
        return None, {'error': 'file_ambiguous', 'message': '有多个文件匹配，请选择后用 file_id 重试。',
                      'count': len(matches), 'candidates': [m[2] for m in matches[:20]]}
    return (account, *matches[0]), None


def _extract(source, data, limit, export):
    base = None
    if export:
        base = Path(os.environ.get('WECHAT_MCP_EXPORT_DIR') or DEFAULT_EXPORT).expanduser().absolute()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if base.is_symlink() or (base == DEFAULT_EXPORT and base.parent.is_symlink()):
            raise PermissionError('Redirected output')
    directory = Path(tempfile.mkdtemp(prefix='wechat-file-', dir=base))
    keep = False
    try:
        path = directory / source.name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        content = read_doc.read_file(str(path), limit)
        ext = source.suffix[1:].lower()
        if not data:
            result = {'status': 'empty'}
        elif ext and ext not in read_doc.TEXT_EXT | read_doc.IMAGE_EXT | {'pdf', 'docx', 'xlsx', 'xlsm', 'xls'}:
            result = {'status': 'unsupported_format'}
        elif content.startswith(read_doc.VISUAL_MARK):
            result = {'status': 'visual_required', 'message': '图片或扫描件需要视觉阅读。'}
        elif content.startswith(('[解析失败', '[PDF 解析失败', '[需 pip install', '[加密 PDF', '[疑似二进制',
                                 '[xls 解析失败', '[xlsx 解析失败', '[docx 解析失败')):
            result = {'status': 'text_unavailable', 'message': '请检查文档格式、密码保护和本地解析依赖。'}
        else:
            content = content.replace(str(path), source.name)
            result = {'status': 'ok', 'content': content[:limit], 'truncated': len(content) > limit}
        if export:
            result['export_path'] = str(path)
            keep = True
        return result
    finally:
        if not keep:
            shutil.rmtree(directory)


def read_received_file(name, limit=8000, file_id='', export=False):
    """Extract text from a temporary, private copy. Persist only on request."""
    if type(limit) is not int or not 1 <= limit <= FILE_TEXT_LIMIT:
        raise ValueError(f'limit must be between 1 and {FILE_TEXT_LIMIT}')
    try:
        selected, error = _find_received_file(name, file_id)
        if error:
            return error
        account, source, signature, metadata = selected
        if metadata['bytes'] > FILE_MAX_BYTES:
            return {'file': metadata, 'error': 'file_too_large', 'max_bytes': FILE_MAX_BYTES}
        data = read_local_bytes(account, source, FILE_MAX_BYTES, signature)
        return {'file': metadata, **_extract(source, data, limit, export)}
    except FileNotFoundError:
        return {'error': 'received_file_directory_or_file_missing'}
    except PermissionError:
        return {'error': 'account_or_file_access_denied'}
    except OSError:
        return {'error': 'file_missing_or_changed'}
