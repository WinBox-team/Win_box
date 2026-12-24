"""WinBox 自身更新断点续传的协议边界回归。"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules.app_update_services.transfer import _download_blob


class _Response:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self.body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def iter_content(self, _size):
        yield self.body


class _Session:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def get(self, _url, **kwargs):
        self.kwargs = kwargs
        return self.response


class _Bridges:
    def http_proxy(self, _proxy):
        return None


class ResumableDownloadTests(unittest.TestCase):
    def test_partial_file_uses_range_and_appends_only_206_payload(self):
        content = b"verified complete update blob"
        prefix = content[:9]
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / "blob.part"
            part.write_bytes(prefix)
            response = _Response(206, content[len(prefix):],
                                 {"Content-Range": f"bytes {len(prefix)}-{len(content)-1}/{len(content)}"})
            session = _Session(response)
            entry = {"blob_size": len(content), "blob_sha256": hashlib.sha256(content).hexdigest()}
            _download_blob(session, _Bridges(), SimpleNamespace(proxy_url="", name="direct"),
                           "https://updates.example", entry, part, lambda: False, lambda *_: None)
            self.assertEqual(session.kwargs["headers"]["Range"], f"bytes={len(prefix)}-")
            self.assertEqual(session.kwargs["headers"]["Accept-Encoding"], "identity")
            self.assertEqual(part.read_bytes(), content)

    def test_server_ignoring_range_restarts_instead_of_appending(self):
        content = b"full replacement response"
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / "blob.part"
            part.write_bytes(b"old partial bytes")
            session = _Session(_Response(200, content))
            entry = {"blob_size": len(content), "blob_sha256": hashlib.sha256(content).hexdigest()}
            _download_blob(session, _Bridges(), SimpleNamespace(proxy_url="", name="direct"),
                           "https://updates.example", entry, part, lambda: False, lambda *_: None)
            self.assertEqual(part.read_bytes(), content)

    def test_wrong_content_range_is_rejected(self):
        content = b"expected bytes"
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / "blob.part"
            part.write_bytes(b"old")
            response = _Response(206, content[4:], {"Content-Range": f"bytes 4-{len(content)-1}/{len(content)}"})
            entry = {"blob_size": len(content), "blob_sha256": hashlib.sha256(content).hexdigest()}
            with self.assertRaisesRegex(ValueError, "offset"):
                _download_blob(_Session(response), _Bridges(), SimpleNamespace(proxy_url="", name="direct"),
                               "https://updates.example", entry, part, lambda: False, lambda *_: None)


if __name__ == "__main__":
    unittest.main()
