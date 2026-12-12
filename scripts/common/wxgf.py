"""Bounded local previews for static WXGF images containing HEVC Annex B data."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
START_CODE = re.compile(rb'\x00\x00(?:\x00)?\x01')


def _stream_start(data):
    start = None
    params = set()
    for index, match in enumerate(START_CODE.finditer(data)):
        if index >= 256 or match.end() >= len(data):
            break
        kind = (data[match.end()] >> 1) & 0x3f
        if kind == 32:
            start = match.start()
            params.clear()
        if start is not None:
            params.add(kind)
            if kind <= 23 and {32, 33, 34} <= params:
                return start
    raise ValueError('wxgf_decode_failed')


def decode(data):
    if not data.startswith(b'wxgf') or len(data) > MAX_INPUT_BYTES:
        raise ValueError('wxgf_decode_failed')
    width = int.from_bytes(data[7:9], 'big')
    height = int.from_bytes(data[9:11], 'big')
    if width * height > MAX_PIXELS:
        raise ValueError('wxgf_decode_failed')
    start = _stream_start(data)
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise ValueError('wxgf_decoder_unavailable')
    with tempfile.TemporaryDirectory(prefix='wechat-wxgf-') as directory:
        source = Path(directory) / 'input.hevc'
        output = Path(directory) / 'preview.png'
        source.write_bytes(data[start:])
        try:
            result = subprocess.run(
                [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-xerror',
                 '-protocol_whitelist', 'file', '-f', 'hevc', '-threads', '1',
                 '-max_pixels', str(MAX_PIXELS), '-i', str(source), '-frames:v', '1', '-f', 'image2', '-y', str(output)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
            if result.returncode or not output.is_file():
                raise ValueError('wxgf_decode_failed')
            with output.open('rb') as handle:
                preview = handle.read(MAX_OUTPUT_BYTES + 1)
        except (OSError, subprocess.SubprocessError) as failure:
            raise ValueError('wxgf_decode_failed') from failure
    if len(preview) > MAX_OUTPUT_BYTES or not preview.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('wxgf_decode_failed')
    return preview
