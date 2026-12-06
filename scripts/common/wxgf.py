"""Bounded local previews for static WXGF images containing HEVC Annex B data."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

MAX_INPUT_BYTES = 25 * 1024 * 1024
MAX_OUTPUT_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 40_000_000
START_CODE = re.compile(rb'\x00\x00(?:\x00)?\x01')


def _stream_start(data):
    matches = list(START_CODE.finditer(data))
    for index, match in enumerate(matches):
        nal_types = []
        for current in matches[index:index + 128]:
            offset = current.end()
            if offset < len(data):
                nal_types.append((data[offset] >> 1) & 0x3f)
        if {32, 33, 34} <= set(nal_types) and any(0 <= value <= 23 for value in nal_types):
            return match.start()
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
                 '-i', str(source), '-frames:v', '1', '-f', 'image2', '-y', str(output)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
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
