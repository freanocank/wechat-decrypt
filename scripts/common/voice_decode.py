"""Decode WeChat's SILK v3 and length-framed OPUS_RAW voice profiles."""
import os
import tempfile

_MAGIC = b"#!SILK_V3"
_OPUS_MAGIC = b"#!OPUS_RAW"


def decode_voice_blob(blob: bytes, out_wav: str) -> None:
    """Decode a WeChat voice BLOB to 24kHz mono WAV."""
    if not blob:
        raise ValueError("empty voice blob")
    data = blob[1:] if blob[:1] == b"\x02" else blob
    if data.startswith(_OPUS_MAGIC):
        import opus_raw
        opus_raw.write_wav(blob, out_wav)
        return
    if not data.startswith(_MAGIC):
        raise ValueError(f"unsupported voice format: {data[:10]!r}")
    import pilk
    with tempfile.NamedTemporaryFile(suffix=".silk", delete=False) as tf:
        tf.write(data)
        silk = tf.name
    try:
        pilk.silk_to_wav(silk, out_wav)
    finally:
        os.unlink(silk)
