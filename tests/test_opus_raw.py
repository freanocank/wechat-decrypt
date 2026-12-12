import builtins
import shutil
import struct
import subprocess

import pytest

import opus_raw
import voice_decode


def _blob(frames):
    payload = b''.join(struct.pack('<H', len(frame)) + frame for frame in frames)
    return b'\x02' + opus_raw.MAGIC + opus_raw.HEADER + payload


def test_length_framed_packets_and_ogg_crc_roundtrip():
    frames = [b'\xb8\xff\xfe', b'\xb8\xde\xb6e' + b'payload', b'\x20' * 300]
    data = opus_raw.ogg_bytes(_blob(frames))
    offset = 0
    pages = 0
    while offset < len(data):
        assert data[offset:offset + 4] == b'OggS'
        count = data[offset + 26]
        length = 27 + count + sum(data[offset + 27:offset + 27 + count])
        page = bytearray(data[offset:offset + length])
        expected = struct.unpack_from('<I', page, 22)[0]
        page[22:26] = b'\0' * 4
        assert opus_raw._crc(page) == expected
        offset += length
        pages += 1
    assert offset == len(data)
    assert pages == len(frames) + 2
    assert opus_raw.packets(_blob(frames)) == frames


@pytest.mark.parametrize('payload', [
    b'\x01',
    b'\x01\x00',
    b'\x05\x00abc',
    b'\x00\x00',
])
def test_invalid_frame_lengths_are_rejected(payload):
    with pytest.raises(ValueError):
        opus_raw.packets(b'\x02' + opus_raw.MAGIC + opus_raw.HEADER + payload)


def test_opus_dispatch_does_not_import_silk(monkeypatch):
    called = {}
    monkeypatch.setattr(opus_raw, 'write_wav', lambda blob, out: called.update({'decoded': True}))
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == 'pilk':
            raise ModuleNotFoundError('pilk must not be needed for Opus')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    voice_decode.decode_voice_blob(_blob([b'\xb8\xff\xfe']), 'out.wav')
    assert called == {'decoded': True}


def test_missing_ffmpeg_is_explicit(monkeypatch):
    monkeypatch.setattr(opus_raw.shutil, 'which', lambda name: None)
    with pytest.raises(ValueError, match='ffmpeg is required'):
        opus_raw.write_wav(_blob([b'\xb8\xff\xfe']), 'unused.wav')


def _ogg_packets(data):
    offset = 0
    packets = []
    pending = b''
    while offset < len(data):
        assert data[offset:offset + 4] == b'OggS'
        count = data[offset + 26]
        lacings = data[offset + 27:offset + 27 + count]
        payload_offset = offset + 27 + count
        for lacing in lacings:
            pending += data[payload_offset:payload_offset + lacing]
            payload_offset += lacing
            if lacing < 255:
                packets.append(pending)
                pending = b''
        offset = payload_offset
    assert not pending
    return packets


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='FFmpeg is not installed')
def test_synthetic_opus_audio_decodes_to_wav(tmp_path):
    source = tmp_path / 'source.ogg'
    generated = subprocess.run(
        ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
         'sine=frequency=1000:duration=0.1', '-c:a', 'libopus', '-y', str(source)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if generated.returncode:
        pytest.skip('FFmpeg libopus encoder is unavailable')
    frames = [packet for packet in _ogg_packets(source.read_bytes())
              if not packet.startswith((b'OpusHead', b'OpusTags'))]
    assert frames
    target = tmp_path / 'decoded.wav'
    opus_raw.write_wav(_blob(frames), str(target))
    assert target.read_bytes()[:4] == b'RIFF'
    assert target.stat().st_size > 44


@pytest.mark.parametrize('config,expected', [(1, 960), (7, 2880), (10, 1920), (14, 480),
                                             (15, 960), (16, 120), (31, 960)])
def test_ogg_frame_clock(config, expected):
    assert opus_raw._samples(bytes([config << 3])) == expected


def test_opus_packet_duration_bounded():
    with pytest.raises(ValueError, match='120 ms'):
        opus_raw._samples(bytes([(3 << 3) | 3, 3]))
