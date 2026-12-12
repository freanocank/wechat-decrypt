"""Decode SILK v3 and OPUS_RAW voice records to mono WAV."""
import os
import tempfile

_MAGIC = b"#!SILK_V3"


def decode_voice_blob(blob: bytes, out_wav: str) -> None:
    """Decode a WeChat voice BLOB to 24kHz mono WAV."""
    if not blob:
        raise ValueError("empty voice blob")
    data = blob[1:] if blob[:1] == b"\x02" else blob
    if data.startswith(b"#!OPUS_RAW"):
        import opus_raw
        return opus_raw.write_wav(data, out_wav)
    if not data.startswith(_MAGIC):
        raise ValueError("unsupported voice format")
    import pilk
    with tempfile.NamedTemporaryFile(suffix=".silk", delete=False) as tf:
        tf.write(data)
        silk = tf.name
    try:
        pilk.silk_to_wav(silk, out_wav)
    finally:
        os.unlink(silk)
