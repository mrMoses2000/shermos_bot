"""A PDF from WhatsApp: the key in the event, the encrypted file, the plain file."""
import base64
import hashlib
import hmac
import os

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from src.projects import inbox

KEY = bytes(range(32))


def encrypted(plain: bytes) -> bytes:
    iv, cipher_key, mac_key = inbox._keys(KEY)
    pad = 16 - len(plain) % 16
    box = Cipher(algorithms.AES(cipher_key), modes.CBC(iv)).encryptor()
    body = box.update(plain + bytes([pad]) * pad) + box.finalize()
    return body + hmac.new(mac_key, iv + body, hashlib.sha256).digest()[:10]


@pytest.mark.parametrize("size", [1, 15, 16, 1000, (1 << 20) - 16, 1 << 20, (1 << 20) + 5])
def test_file_opens_whole(tmp_path, size):
    plain = os.urandom(size)
    (tmp_path / "a.enc").write_bytes(encrypted(plain))
    digest = base64.b64encode(hashlib.sha256(plain).digest()).decode()
    assert inbox.decrypt(tmp_path / "a.enc", tmp_path / "a.pdf", base64.b64encode(KEY).decode(), digest) == size
    assert (tmp_path / "a.pdf").read_bytes() == plain


def test_damaged_file_is_refused(tmp_path):
    body = bytearray(encrypted(b"%PDF-1.7 sheet"))
    body[3] ^= 1
    (tmp_path / "a.enc").write_bytes(body)
    with pytest.raises(ValueError, match="damaged"):
        inbox.decrypt(tmp_path / "a.enc", tmp_path / "a.pdf", base64.b64encode(KEY).decode())
    (tmp_path / "a.enc").write_bytes(body[:-3])
    with pytest.raises(ValueError, match="whole"):
        inbox.decrypt(tmp_path / "a.enc", tmp_path / "a.pdf", base64.b64encode(KEY).decode())


@pytest.mark.parametrize("key", [base64.b64encode(KEY).decode(), {str(n): n for n in range(32)}, {"type": "Buffer", "data": list(KEY)}])
def test_event_gives_address_and_key(key):
    sent = {"mimetype": "application/pdf", "mediaKey": key, "directPath": "/v/t62/x.enc?ccb=1", "fileLength": {"low": 43447486, "high": 0},
            "fileName": "Проект.pdf"}
    for message in ({"documentMessage": sent}, {"documentWithCaptionMessage": {"message": {"documentMessage": {**sent, "caption": "Посмотри"}}}}):
        found = inbox.document_of(message)
        assert found["path"] == "/v/t62/x.enc?ccb=1" and base64.b64decode(found["key"]) == KEY and found["size"] == 43447486
    assert found["caption"] == "Посмотри"


def test_foreign_address_and_other_files_are_ignored():
    sent = {"mimetype": "application/pdf", "mediaKey": base64.b64encode(KEY).decode(), "url": "https://evil.example/x.enc"}
    assert inbox.document_of({"documentMessage": sent}) is None
    assert inbox.document_of({"documentMessage": {**sent, "url": "https://mmg.whatsapp.net/v/x.enc?a=1"}})["path"] == "/v/x.enc?a=1"
    assert inbox.document_of({"documentMessage": {**sent, "directPath": "/x", "mimetype": "application/zip"}}) is None
    assert inbox.document_of({"conversation": "Привет"}) is None
