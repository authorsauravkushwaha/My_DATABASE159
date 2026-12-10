import zlib

import pytest

from app import compression


def test_decode_compressed_payload_enforces_output_limit(monkeypatch):
    monkeypatch.setattr(compression, "MAX_RECORD_BYTES", 128)
    payload = compression.KZ1_MAGIC + zlib.compress(b" " * 1024)
    with pytest.raises(ValueError, match="maximum decompressed size"):
        compression.decode_record_payload(None, payload)


def test_decode_compressed_payload_rejects_trailing_and_truncated_streams():
    valid = compression.KZ1_MAGIC + zlib.compress(b'{"ok":true}')
    assert compression.decode_record_payload(None, valid) == {"ok": True}
    with pytest.raises(ValueError, match="trailing data"):
        compression.decode_record_payload(None, valid + b"junk")
    with pytest.raises(ValueError, match="truncated"):
        compression.decode_record_payload(None, valid[:-2])
