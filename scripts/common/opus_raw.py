"""Decode WeChat's length-framed OPUS_RAW voice profile through local FFmpeg."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

MAGIC = b'#!OPUS_RAW'
HEADER = b'_V1\x02\x01\x00'


def packets(blob):
    data = blob[1:] if blob[:1] == b'\x02' else blob
    if not data.startswith(MAGIC):
        raise ValueError('not OPUS_RAW voice')
    data = data[len(MAGIC):]
    if not data.startswith(HEADER):
        raise ValueError('unsupported OPUS_RAW header')
    offset = len(HEADER)
    result = []
    while offset < len(data):
        if offset + 2 > len(data):
            raise ValueError('truncated Opus packet length')
        length = int.from_bytes(data[offset:offset + 2], 'little')
        offset += 2
        if not 0 < length < 255 * 255 or offset + length > len(data):
            raise ValueError('invalid Opus packet length')
        if len(result) >= 48000:  # 120 seconds at the smallest Opus frame duration
            raise ValueError('too many Opus packets')
        result.append(data[offset:offset + length])
        offset += length
    if not result:
        raise ValueError('OPUS_RAW contains no packets')
    return result


def _samples(packet):
    if not packet:
        raise ValueError('empty Opus packet')
    toc = packet[0]
    config = toc >> 3
    # RFC 6716 section 3.1, Table 2, expressed at the Ogg clock of 48 kHz.
    if config < 12:
        frame_samples = (480, 960, 1920, 2880)[config & 3]
    elif config < 16:
        frame_samples = (480, 960)[config & 1]
    else:
        frame_samples = (120, 240, 480, 960)[config & 3]
    code = toc & 3
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        if len(packet) < 2:
            raise ValueError('truncated Opus frame count')
        count = packet[1] & 63
        if not count:
            raise ValueError('invalid Opus frame count')
    if frame_samples * count > 5760:
        raise ValueError('Opus packet exceeds 120 ms')
    return frame_samples * count


def _crc(data):
    value = 0
    for byte in data:
        value ^= byte << 24
        for _ in range(8):
            value = ((value << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if value & 0x80000000 else (value << 1) & 0xFFFFFFFF
    return value


def _page(packet, granule, serial, sequence, flags):
    segments = []
    remaining = len(packet)
    while remaining >= 255:
        segments.append(255)
        remaining -= 255
    segments.append(remaining)
    page = bytearray(struct.pack('<4sBBQIII', b'OggS', 0, flags, granule, serial, sequence, 0))
    page.append(len(segments))
    page.extend(segments)
    page.extend(packet)
    page[22:26] = struct.pack('<I', _crc(page))
    return bytes(page)


def ogg_bytes(blob):
    frames = packets(blob)
    serial = 0x57435856
    head = b'OpusHead' + struct.pack('<BBHIHB', 1, 1, 312, 24000, 0, 0)
    tags = b'OpusTags' + struct.pack('<I', 4) + b'opus' + struct.pack('<I', 0)
    output = [_page(head, 0, serial, 0, 2), _page(tags, 0, serial, 1, 0)]
    granule = 0
    for index, packet in enumerate(frames):
        granule += _samples(packet)
        if granule > 120 * 48000:
            raise ValueError('voice message exceeds 120 seconds')
        flags = 4 if index == len(frames) - 1 else 0
        output.append(_page(packet, granule, serial, index + 2, flags))
    return b''.join(output)


def write_wav(blob, out_wav):
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise ValueError('ffmpeg is required for OPUS_RAW voice')
    with tempfile.TemporaryDirectory(prefix='wechat-opus-') as directory:
        source = Path(directory) / 'voice.ogg'
        source.write_bytes(ogg_bytes(blob))
        result = subprocess.run(
            [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-xerror',
             '-protocol_whitelist', 'file', '-f', 'ogg', '-i', str(source),
             '-ar', '24000', '-ac', '1', '-y', str(out_wav)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if result.returncode or not os.path.isfile(out_wav) or os.path.getsize(out_wav) <= 44:
            raise ValueError('OPUS_RAW decode failed')
