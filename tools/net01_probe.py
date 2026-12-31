"""Probe an existing authorized durable proxy. Reads asset_id/revision as JSON on stdin."""
import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_BYTES = 256 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True, help='Authorized service origin')
    parser.add_argument('--ca-file', help='Optional trusted CA certificate')
    parser.add_argument('--timeout', type=float, default=15)
    args = parser.parse_args()
    origin = urllib.parse.urlsplit(args.base_url)
    if (origin.username or origin.password or origin.query or origin.fragment
            or origin.path not in ('', '/') or not origin.hostname
            or not (origin.scheme == 'https' or
                    (origin.scheme == 'http' and origin.hostname in ('127.0.0.1', '::1', 'localhost')))):
        parser.error('Use an HTTPS origin or an HTTP loopback origin')
    base = args.base_url.rstrip('/')
    context = ssl.create_default_context(cafile=args.ca_file)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect())
    item = json.load(sys.stdin)
    trace = uuid.uuid4().hex

    def request(path, method='GET', data=None, extra=None, authenticated=True):
        headers = {}
        if data is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(data).encode()
        headers.update(extra or {})
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        if authenticated:
            req.add_unredirected_header('Authorization', 'Bearer ' + os.environ['BLACKBOX_BRIDGE_TOKEN'])
        start = time.monotonic()
        try:
            response = opener.open(req, timeout=args.timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        return response, start

    path = '/api/media/browser-previews'
    response, start = request(path, 'POST', {
        'asset_id': item['asset_id'], 'revision': item['revision'],
        'profile': 'standard', 'cache_only': True, 'qoe_session_id': trace})
    with response:
        if response.status != 200:
            raise RuntimeError('Cached preview open returned HTTP %s' % response.status)
        preview = json.load(response)
    if not preview.get('durable_full'):
        key = preview.get('session_id')
        if key:
            response, _ = request(path + '/' + key, 'DELETE')
            response.close()
        raise RuntimeError('A full durable representation is required; no source acquisition requested')
    key = preview['session_id']
    if not isinstance(key, str) or not key.isalnum():
        raise RuntimeError('Invalid preview session')
    video = path + '/' + key + '/video'
    result = {'trace_id': trace, 'open_ms': round((time.monotonic()-start)*1000, 1), 'requests': {}}
    try:
        response, _ = request(video, authenticated=False)
        with response:
            if response.status != 401:
                raise RuntimeError('Anonymous request was not rejected')
        response, _ = request(video, 'HEAD')
        with response:
            size = int(response.headers['Content-Length'])
            if response.status != 200 or response.headers.get('Accept-Ranges') != 'bytes' or not 0 < size <= MAX_BYTES:
                raise RuntimeError('Invalid full response headers or size')
        response, start = request(video)
        with response:
            if response.status != 200:
                raise RuntimeError('Full response failed')
            first = response.read(1)
            first_ms = (time.monotonic()-start)*1000
            prefix, tail, count = first, first, len(first)
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                count += len(chunk)
                if count > size:
                    raise RuntimeError('Response exceeds declared length')
                prefix = (prefix + chunk)[:1024]
                tail = (tail + chunk)[-1024:]
            if count != size:
                raise RuntimeError('Incomplete full response')
            result['requests']['full'] = {
                'bytes': count, 'first_byte_ms': round(first_ms, 1),
                'total_ms': round((time.monotonic()-start)*1000, 1),
                'trace_matches': response.headers.get('X-BlackBox-Trace-ID') == trace,
                'request_id_present': bool(response.headers.get('X-Request-ID')),
                'server_timing_present': bool(response.headers.get('Server-Timing'))}
        n = min(1024, size)
        for label, lo, hi, expected in [('start', 0, n-1, prefix[:n]),
                                       ('end', size-n, size-1, tail[-n:])]:
            response, start = request(video, extra={'Range': 'bytes=%d-%d' % (lo, hi)})
            with response:
                body = response.read(n+1)
                if (response.status != 206 or body != expected
                        or response.headers.get('Content-Range') != 'bytes %d-%d/%d' % (lo, hi, size)
                        or int(response.headers.get('Content-Length', -1)) != n):
                    raise RuntimeError('Invalid %s range response' % label)
                result['requests'][label] = {'bytes': len(body),
                    'total_ms': round((time.monotonic()-start)*1000, 1)}
        response, _ = request(video, extra={'Range': 'bytes=%d-' % size})
        with response:
            if response.status != 416 or response.headers.get('Content-Range') != 'bytes */%d' % size:
                raise RuntimeError('Invalid unsatisfied range response')
        if not all(result['requests']['full'][k] for k in ('trace_matches', 'request_id_present', 'server_timing_present')):
            raise RuntimeError('Missing delivery correlation headers')
        result['range_unsatisfied'] = 'valid'
        result['anonymous'] = 'rejected'
        result['integrity'] = 'range bytes match full response'
        print(json.dumps(result, indent=2))
    finally:
        response, _ = request(path + '/' + key, 'DELETE')
        response.close()


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, RuntimeError, OSError, urllib.error.URLError) as exc:
        # Avoid printing URLs, identifiers, or credentials in exception text.
        detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print('NET-01 probe failed: ' + detail, file=sys.stderr)
        sys.exit(1)
