"""Portable derivative of verify_http_v3: HTTP-only SHA/MIME/Range acceptance.
Default: bounded offline manifest validation. Never opens DB or imports production.
Manifest JSONL: one object per target, with assets:[{sha256,bytes,format}].
Use only an explicitly authorized scoped manifest; no secrets or bodies needed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

MIMES = {'iso_bmff': 'video/mp4', 'pdf': 'application/octet-stream',
         'zip_container': 'application/octet-stream', 'attachment': 'application/octet-stream'}
MAX_MANIFEST = 16 * 1024**2


def require(ok, message):
    if not ok:
        raise ValueError(message)


def strict(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            require(key not in out, 'duplicate JSON key')
            out[key] = value
        return out
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda x: require(False, 'nonfinite number'))


def load_assets(path, expected_sha):
    require(re.fullmatch('[0-9a-f]{64}', expected_sha), 'explicit manifest SHA required')
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_MANIFEST,
            'manifest file/size')
    with path.open('rb') as f:
        raw = f.read(MAX_MANIFEST + 1)
    require(len(raw) <= MAX_MANIFEST and hashlib.sha256(raw).hexdigest() == expected_sha, 'manifest drift')
    assets = {}
    targets = 0
    for line in raw.splitlines():
        item = strict(line)
        require(type(item) is dict and type(item.get('assets')) is list and item['assets'], 'target assets')
        targets += 1
        for a in item['assets']:
            require(type(a) is dict, 'asset object')
            value = {k: a[k] for k in ('sha256', 'bytes', 'format')}
            h = value['sha256']
            require(type(h) is str and re.fullmatch('[0-9a-f]{64}', h), 'asset SHA')
            require(type(value['bytes']) is int and 0 < value['bytes'] <= 64 * 1024**3, 'asset byte budget')
            require(value['format'] in MIMES, 'unsupported format')
            require(h not in assets or assets[h] == value, 'conflicting duplicate')
            assets[h] = value
    require(targets > 0, 'empty manifest')
    return targets, list(assets.values())


def origin(value):
    parsed = urllib.parse.urlsplit(value)
    require(parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', '::1')
            and not parsed.username and not parsed.password and parsed.path in ('', '/')
            and not parsed.query and not parsed.fragment, 'explicit loopback HTTP origin required')
    require(parsed.port is not None and 0 < parsed.port < 65536, 'explicit port required')
    return value.rstrip('/')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('redirect forbidden')


def check_headers(h, a, length):
    require(h.headers.get_content_type() == MIMES[a['format']], 'MIME mismatch')
    require(int(h.headers['Content-Length']) == length, 'Content-Length mismatch')
    require(h.headers.get('Content-Encoding', 'identity') == 'identity', 'encoded payload')
    if a['format'] != 'iso_bmff':
        require(h.headers.get_content_disposition() == 'attachment', 'unsafe disposition')


def verify_asset(a, opener, base_url):
    # Real route is /media/<sha>, never the destination filename with suffix.
    url = origin(base_url) + '/media/' + a['sha256']
    result = dict(a, phase='HEAD')
    try:
        with opener.open(urllib.request.Request(url, method='HEAD',
                headers={'Accept-Encoding': 'identity'}), timeout=60) as h:
            require(h.status == 200, 'HEAD status')
            check_headers(h, a, a['bytes'])
        result['phase'] = 'GET'
        digest = hashlib.sha256()
        count = 0
        prefix = b''
        with opener.open(urllib.request.Request(url, headers={'Accept-Encoding': 'identity'}), timeout=120) as h:
            require(h.status == 200, 'GET status')
            check_headers(h, a, a['bytes'])
            while True:
                b = h.read(1024**2)
                if not b:
                    break
                if not prefix:
                    prefix = b[:64]
                digest.update(b)
                count += len(b)
                require(count <= a['bytes'], 'oversized GET')
        require(count == a['bytes'] and digest.hexdigest() == a['sha256'], 'GET SHA/size mismatch')
        result['phase'] = 'Range'
        end = min(63, a['bytes'] - 1)
        with opener.open(urllib.request.Request(url, headers={'Range': f'bytes=0-{end}',
                'Accept-Encoding': 'identity'}), timeout=60) as h:
            require(h.status == 206, 'Range status')
            check_headers(h, a, end + 1)
            require(h.headers['Content-Range'] == f'bytes 0-{end}/{a["bytes"]}', 'Content-Range mismatch')
            require(h.read(end + 2) == prefix[:end + 1], 'Range bytes mismatch')
        result.update(status='passed', phase='complete')
    except Exception as e:
        result.update(status='failed', error_type=type(e).__name__)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--manifest-sha', required=True)
    p.add_argument('--base-url')
    p.add_argument('--execute-authorized-http', action='store_true')
    p.add_argument('--writer-terminal-confirmed', action='store_true')
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    targets, assets = load_assets(args.manifest, args.manifest_sha)
    summary = dict(targets=targets, unique_assets=len(assets), bytes=sum(a['bytes'] for a in assets),
                   database_connected=False, production_written=False, real_ui_verified=False)
    if not args.execute_authorized_http:
        print(json.dumps(dict(summary, status='offline_preflight_only', network=False)))
        return 0
    require(args.writer_terminal_confirmed and args.base_url and args.output, 'explicit HTTP approval, writer terminal, origin and new output required')
    origin(args.base_url)
    require(args.output.is_absolute() and not args.output.exists(), 'new absolute output directory required')
    require(args.output.parent.resolve(strict=True) == args.output.parent, 'output parent redirected')
    args.output.mkdir(mode=0o700)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    failed = 0
    with (args.output / 'http.jsonl').open('x') as log:
        for a in assets:
            result = verify_asset(a, opener, args.base_url)
            failed += result['status'] != 'passed'
            log.write(json.dumps(result) + '\n')
            log.flush()
    summary.update(status='failed' if failed else 'passed', failed=failed, passed=len(assets)-failed)
    (args.output / 'result.json').write_text(json.dumps(summary) + '\n')
    print(json.dumps(summary))
    return int(bool(failed))

if __name__ == '__main__':
    raise SystemExit(main())
