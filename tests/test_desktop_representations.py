"""Isolated desktop range transport and durable fallback qualification."""
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import HTTPException

from bridge.desktop_representations import DesktopStore, DesktopRepresentation, resolve_desktop
from bridge.durable_representations import identity
from test_durable_representations import native, pilot, movie, publish


@pytest.fixture
def desktop(monkeypatch):
    objects, partial = {}, {}
    ident = "test-desktop-store"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body, headers=None):
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def auth(self, token):
            if self.headers.get("Authorization") != "Bearer " + token:
                self.reply(401, b"")
                return False
            return True

        def do_GET(self):
            digest = self.path.rsplit("/", 1)[-1]
            if "/uploads/" in self.path:
                if not self.auth("writer"): return
                size = len(objects.get(digest, partial.get(digest, b"")))
                self.reply(200, json.dumps({"store_id": ident, "offset": size,
                                           "complete": digest in objects}).encode())
            elif self.path.endswith("/capacity"):
                if not self.auth("reader"): return
                self.reply(200, json.dumps({"store_id": ident, "used_bytes": sum(map(len, objects.values()))}).encode())
            elif "/objects/" in self.path:
                if not self.auth("reader"): return
                data = objects.get(digest)
                if data is None:
                    self.reply(404, b"")
                    return
                m = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                if not m:
                    self.reply(416, b"")
                    return
                a, b = map(int, m.groups())
                self.reply(206, data[a:b+1], {"Content-Range": f"bytes {a}-{b}/{len(data)}",
                    "ETag": '"' + digest + '"', "X-BlackBox-Store-ID": ident})
            else:
                self.reply(404, b"")

        def do_PUT(self):
            if not self.auth("writer"): return
            digest = self.path.rsplit("/", 1)[-1]
            offset = int(self.headers["Upload-Offset"])
            total = int(self.headers["Upload-Length"])
            old = partial.get(digest, b"")
            if len(old) != offset:
                self.reply(409, b"")
                return
            data = old + self.rfile.read(int(self.headers["Content-Length"]))
            partial[digest] = data
            if len(data) == total:
                assert hashlib.sha256(data).hexdigest() == digest
                objects[digest] = data
            self.reply(200, json.dumps({"store_id": ident, "offset": len(data),
                                       "complete": digest in objects}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("BLACKBOX_DESKTOP_ORIGIN", origin)
    monkeypatch.setenv("BLACKBOX_DESKTOP_STORE_ID", ident)
    monkeypatch.setenv("BLACKBOX_DESKTOP_READ_TOKEN", "reader")
    monkeypatch.setenv("BLACKBOX_DESKTOP_WRITE_TOKEN", "writer")
    try:
        yield DesktopStore.configured(), objects
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_scoped_transport_and_gateway(desktop, tmp_path):
    store, objects = desktop
    path = tmp_path / "movie"
    data = b"0123456789" * 500
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    assert store.publish(path, digest, len(data))["size"] == len(data)
    assert store.publish(path, digest, len(data))["size"] == len(data)
    remote = DesktopRepresentation(store, digest, len(data))
    assert remote.read(10, 7) == data[10:17]
    with remote.encoder_gateway() as url:
        import urllib.request
        request = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with urllib.request.urlopen(request) as response:
            assert response.status == 206 and response.read() == data[10:20]
    with pytest.raises(ValueError):
        DesktopStore("http://192.0.2.1:8787", "test-desktop-store", "reader")
    with pytest.raises(HTTPException):
        store.open_range(digest, len(data), len(data), 1)


def test_remote_fallback_and_window_from_durable(native, pilot, movie, desktop, monkeypatch):
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    remote, _ = desktop
    record = remote.publish(folder / "video.mp4", meta["digest"], meta["size"])
    (folder / "desktop.json").write_text(json.dumps(record))
    # Only the disposable fixture is moved; never remove the last valid copy.
    (folder / "video.mp4").rename(folder / "local-fixture.mp4")
    assert isinstance(store.lookup(asset, "r1")[0], DesktopRepresentation)
    assert resolve_desktop(folder, {**meta, "digest": "0"*64}) is None
    native.retrieval.set_scope(asset, "personal")
    monkeypatch.setattr(native.r, "native", native, raising=False)
    from bridge.browser_previews import BrowserPreviews, OpenPreview
    import time
    broker = BrowserPreviews(native.r, native)
    broker.durable = store
    try:
        result = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0., profile="standard"),
                             interactive=True)
        key = result["session_id"]
        state = broker.get(key)
        assert state.full_durable and broker.read(state, 0, 32)[0] == movie[:32]
        broker.remove(key)
        result = broker.open(OpenPreview(asset_id=asset, revision="r1", start=2., end=4.,
                                         profile="standard"), interactive=True, durable_window=True)
        key = result["session_id"]
        for _ in range(300):
            state = broker.get(key)
            if state.state != "preparing_proxy":
                break
            time.sleep(.05)
        assert state.state == "ready", state.failure_reason
        assert broker.read(state, 0, 32)[0]
        broker.remove(key)
    finally:
        broker.cache.close()


def test_canonical_startup_remux_and_non_keyframe_fallback(tmp_path):
    import os
    import subprocess
    import threading
    from bridge.media_representations import ProxyEncoder

    source = tmp_path / "main.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=320x240:rate=24", "-t", "4",
                    "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
                    "-profile:v", "main", "-level:v", "3.1", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(source)], check=True)
    encoder = ProxyEncoder()
    fd = os.open(source, os.O_RDONLY)
    try:
        timings = {}
        data = encoder.encode(fd, "standard", 0, 2, threading.Event(),
                              timings.__setitem__, fragmented=True, canonical=True)
        assert data and "canonical_remux_ms" in timings
        timings.clear()
        data = encoder.encode(fd, "standard", 1, 2, threading.Event(),
                              timings.__setitem__, fragmented=True, canonical=True)
        assert data and "proxy_encoding_ms" in timings
        assert "canonical_remux_ms" not in timings
    finally:
        os.close(fd)
