"""Opt-in authenticated desktop object transport; no source acquisition or automatic migration."""
import contextlib
import hashlib
import http.server
import http.client
import json
import os
import re
import secrets
import ssl
import hmac
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

SHA = re.compile(r"^[0-9a-f]{64}$")
STORE_ID = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
MAX_ITEM = 256 * 1024**2
CHUNK = 4 * 1024**2


class DesktopUnavailable(HTTPException):
    """Transient transport failure; a verified local replica may be used."""

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DesktopStore:
    """The configured service is a trusted TLS endpoint, never a media URL."""
    _playback_failures = {}
    _playback_lock = threading.Lock()
    def __init__(self, origin, identity, read_token, write_token=None, ca_file=None, ca_sha256=None):
        url = urllib.parse.urlsplit(origin)
        if (url.scheme not in ("https", "http") or not url.hostname or url.username
                or url.password or url.query or url.fragment or url.path not in ("", "/")
                or (url.scheme == "http" and url.hostname not in ("127.0.0.1", "::1", "localhost"))
                or not STORE_ID.fullmatch(identity) or not read_token):
            raise ValueError("Invalid private desktop configuration")
        self.base = origin.rstrip("/") + "/api/blackbox/v1"
        self.identity, self._read, self._write = identity, read_token, write_token
        context = None
        if ca_file or ca_sha256:
            if (url.scheme != "https" or not ca_file or not ca_sha256
                    or not SHA.fullmatch(ca_sha256)):
                raise ValueError("Invalid desktop TLS trust configuration")
            try:
                with open(ca_file, "r", encoding="ascii") as f:
                    pem = f.read(65537)
                if (len(pem) > 65536 or not re.fullmatch(
                        r"\s*-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*", pem)):
                    raise ValueError("Invalid desktop CA")
                der = ssl.PEM_cert_to_DER_cert(pem.strip())
                if not hmac.compare_digest(hashlib.sha256(der).hexdigest(), ca_sha256):
                    raise ValueError("Desktop CA fingerprint mismatch")
                # Load exactly the bytes checked above; keep hostname verification enabled.
                context = ssl.create_default_context(cadata=pem)
            except (OSError, UnicodeError, ssl.SSLError) as exc:
                raise ValueError("Invalid desktop TLS trust configuration") from exc
        self._http = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=context))

    @classmethod
    def configured(cls):
        try:
            return cls(os.environ.get("BLACKBOX_DESKTOP_ORIGIN", ""),
                       os.environ.get("BLACKBOX_DESKTOP_STORE_ID", ""),
                       os.environ.get("BLACKBOX_DESKTOP_READ_TOKEN", ""),
                       os.environ.get("BLACKBOX_DESKTOP_WRITE_TOKEN"),
                       os.environ.get("BLACKBOX_DESKTOP_CA_FILE"),
                       os.environ.get("BLACKBOX_DESKTOP_CA_SHA256"))
        except ValueError:
            return None

    def _request(self, path, method="GET", data=None, headers=None, write=False, timeout=20, missing_ok=False):
        token = self._write if write else self._read
        if not token:
            raise HTTPException(503, "Desktop storage credential unavailable")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers or {})
        # Mark the credential as non-forwardable even if redirect handling changes.
        req.add_unredirected_header("Authorization", "Bearer " + token)
        try:
            return self._http.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 404 and missing_ok:
                return None
            if code in (429, 502, 503, 504):
                raise DesktopUnavailable(503, "Desktop storage unavailable") from exc
            raise HTTPException(503, "Desktop storage request rejected") from exc
        except (OSError, urllib.error.URLError) as exc:
            # Never expose upstream URLs, credentials or response bodies.
            raise DesktopUnavailable(503, "Desktop storage unavailable") from exc

    def _json(self, path, **kwargs):
        with self._request(path, **kwargs) as response:
            try:
                value = json.loads(response.read(4096))
                if value["store_id"] != self.identity:
                    raise ValueError("store identity changed")
                return value
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(503, "Desktop storage identity mismatch") from exc

    def capacity(self):
        return self._json("/capacity")

    def publish(self, path, digest, size):
        """Explicit operator action only. Resume a verified local immutable file."""
        if not SHA.fullmatch(digest) or not 0 < size <= MAX_ITEM:
            raise ValueError("Invalid object")
        with open(path, "rb") as source:
            h = hashlib.sha256()
            while block := source.read(CHUNK):
                h.update(block)
            if source.tell() != size or h.hexdigest() != digest:
                raise ValueError("Local object integrity mismatch")
            status = self._json("/uploads/" + digest, write=True)
            offset = status.get("offset")
            if type(offset) is not int or not 0 <= offset <= size:
                raise HTTPException(503, "Invalid desktop upload status")
            source.seek(offset)
            while offset < size:
                chunk = source.read(min(CHUNK, size-offset))
                if not chunk:
                    raise ValueError("Local object changed")
                result = self._json("/uploads/" + digest, method="PUT", data=chunk, write=True,
                    headers={"Upload-Offset": str(offset), "Upload-Length": str(size),
                             "Content-Length": str(len(chunk))})
                if result.get("offset") != offset+len(chunk):
                    raise HTTPException(503, "Invalid desktop upload acknowledgement")
                offset += len(chunk)
        # Verify the read credential, identity, size and immutable ETag before
        # recording a location. A lost upload response can be resumed safely.
        with self.open_range(digest, size, 0, 1) as response:
            with open(path, "rb") as local:
                expected = local.read(1)
            if response.read(2) != expected:
                raise HTTPException(503, "Desktop object verification failed")
        return {"store_id": self.identity, "digest": digest, "size": size}

    def open_original_range(self, digest, size, start, length, timeout=20):
        if not SHA.fullmatch(digest) or not 0 <= start < size <= 1024**3 or not 0 < length <= size-start:
            raise HTTPException(416, 'Invalid original range')
        end=start+length-1
        response=self._request('/originals/'+digest, timeout=timeout,
            headers={'Range':f'bytes={start}-{end}', 'If-Range':'"'+digest+'"'})
        if (response.status!=206 or response.headers.get('Content-Range')!=f'bytes {start}-{end}/{size}'
            or response.headers.get('Content-Length')!=str(length)
            or response.headers.get('ETag')!='"'+digest+'"'
            or response.headers.get('X-BlackBox-Store-ID')!=self.identity):
            response.close()
            raise HTTPException(503, 'Invalid original range response')
        return response

    def open_range(self, digest, size, start, length, timeout=20):
        if not SHA.fullmatch(digest) or not 0 <= start < size <= MAX_ITEM or not 0 < length <= size-start:
            raise HTTPException(416, "Invalid desktop range")
        end = start+length-1
        response = self._request("/objects/" + digest, timeout=timeout,
                                 headers={"Range": f"bytes={start}-{end}",
                                          "If-Range": '"' + digest + '"'})
        expected = f"bytes {start}-{end}/{size}"
        if (response.status != 206 or response.headers.get("Content-Range") != expected
                or response.headers.get("Content-Length") != str(length)
                or response.headers.get("ETag") != '"' + digest + '"'
                or response.headers.get("X-BlackBox-Store-ID") != self.identity):
            response.close()
            raise HTTPException(503, "Invalid desktop range response")
        return response

    def playback_range(self, digest, size, start, length):
        """Bound playback stalls after a transient origin failure.

        Authentication and integrity errors remain visible and are never cached
        as outages. Upload and capacity operations retain their own timeouts.
        """
        key = (self.base, self.identity)
        now = time.monotonic()
        with self._playback_lock:
            until = self._playback_failures.get(key, 0)
            if until > now:
                raise DesktopUnavailable(503, "Desktop storage unavailable")
            self._playback_failures.pop(key, None)
        try:
            return self.open_range(digest, size, start, length, 3)
        except DesktopUnavailable:
            with self._playback_lock:
                if len(self._playback_failures) >= 64:
                    self._playback_failures.clear()
                self._playback_failures[key] = time.monotonic() + 5
            raise


@dataclass(frozen=True)
class DesktopRepresentation:
    store: DesktopStore
    digest: str
    size: int
    local_path: Path | None = None
    original: bool = False

    def _local_range(self, offset):
        if self.local_path is None:
            raise DesktopUnavailable(503, "Desktop storage unavailable")
        try:
            f = self.local_path.open("rb")
            f.seek(offset)
            return f
        except OSError as exc:
            raise DesktopUnavailable(503, "Local replica unavailable") from exc

    def open_range(self, offset, length):
        try:
            if self.original:
                return self.store.open_original_range(self.digest, self.size, offset, length, 3)
            return self.store.playback_range(self.digest, self.size, offset, length)
        except DesktopUnavailable:
            return self._local_range(offset)

    def read(self, offset, length):
        length = min(length, self.size-offset)
        try:
            with self.open_range(offset, length) as response:
                data = response.read(length)
            if len(data) != length:
                raise OSError("Incomplete desktop range")
            return data
        except (OSError, http.client.HTTPException):
            with self._local_range(offset) as local:
                data = local.read(length)
            if len(data) != length:
                raise HTTPException(503, "Incomplete local replica")
            return data

    def response(self, request, headers=None):
        # Authorization is performed by the caller before reaching this adapter.
        headers = {**(headers or {}), "Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
        start, length, status = 0, self.size, 200
        value = request.headers.get("range")
        if value and request.headers.get("if-range", '"' + self.digest + '"') == '"' + self.digest + '"':
            match = re.fullmatch(r"bytes=(\d{0,12})-(\d{0,12})", value)
            try:
                if not match or not any(match.groups()):
                    raise ValueError()
                a, b = match.groups()
                if a:
                    start = int(a)
                    end = min(self.size-1, int(b)) if b else self.size-1
                else:
                    if int(b) <= 0:
                        raise ValueError()
                    start, end = max(0, self.size-int(b)), self.size-1
                if not 0 <= start <= end < self.size:
                    raise ValueError()
            except ValueError:
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{self.size}"})
            length, status = end-start+1, 206
            headers["Content-Range"] = f"bytes {start}-{end}/{self.size}"
        headers["Content-Length"] = str(length)
        headers["ETag"] = '"' + self.digest + '"'
        # Validate the remote object even for HEAD.
        upstream = self.open_range(start, 1 if request.method == "HEAD" else length)
        if request.method == "HEAD":
            upstream.close()
            return Response(status_code=status, headers=headers, media_type="video/mp4")

        def stream():
            source = upstream
            remaining = length
            switched = False
            try:
                while remaining:
                    try:
                        block = source.read(min(256*1024, remaining))
                        if not block:
                            raise OSError("Incomplete desktop transfer")
                    except (OSError, http.client.HTTPException):
                        if switched or self.local_path is None:
                            raise
                        source.close()
                        source = self._local_range(start + length - remaining)
                        switched = True
                        continue
                    remaining -= len(block)
                    yield block
            finally:
                source.close()
        return StreamingResponse(stream(), status_code=status, headers=headers, media_type="video/mp4")

    @contextlib.contextmanager
    def encoder_gateway(self):
        """Ephemeral loopback range bridge keeps service credentials out of ffmpeg argv."""
        item = self
        key = "/" + secrets.token_urlsafe(32)
        slots = threading.BoundedSemaphore(4)

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.serve(True)

            def do_GET(self):
                self.serve(False)

            def serve(self, head):
                if self.path != key or not slots.acquire(blocking=False):
                    self.send_error(404)
                    return
                try:
                    start, end = 0, item.size-1
                    value = self.headers.get("Range")
                    if value:
                        m = re.fullmatch(r"bytes=(\d+)-(\d*)", value)
                        if not m:
                            self.send_error(416)
                            return
                        start = int(m[1])
                        end = min(end, int(m[2])) if m[2] else end
                    if not 0 <= start <= end < item.size:
                        self.send_error(416)
                        return
                    with item.open_range(start, end-start+1) as upstream:
                        self.send_response(206 if value else 200)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Content-Length", str(end-start+1))
                        if value:
                            self.send_header("Content-Range", f"bytes {start}-{end}/{item.size}")
                        self.end_headers()
                        if not head:
                            remaining = end-start+1
                            while remaining:
                                block = upstream.read(min(256*1024, remaining))
                                if not block:
                                    raise OSError("Incomplete desktop transfer")
                                self.wfile.write(block)
                                remaining -= len(block)
                except (HTTPException, OSError):
                    self.close_connection = True
                finally:
                    slots.release()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{key}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

def resolve_desktop(folder, meta):
    """Read an explicitly published location; never contact the network in search."""
    store = DesktopStore.configured()
    marker = folder / "desktop.json"
    if not store or marker.is_symlink() or not marker.is_file():
        return None
    try:
        record = json.loads(marker.read_bytes())
        original=meta.get('encoder')=='source-compatible-v1'
        expected={"store_id": store.identity, "digest": meta["digest"], "size": meta["size"]}
        if original:expected['kind']='original'
        if (record != expected
                or not SHA.fullmatch(meta["digest"]) or not 0 < meta["size"] <= (1024**3 if original else MAX_ITEM)):
            return None
        return DesktopRepresentation(store, meta["digest"], meta["size"], original=original)
    except (OSError, ValueError, TypeError, KeyError):
        return None
