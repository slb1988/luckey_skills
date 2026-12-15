"""Serve a verified collection site on loopback only; never export or serve its source DB."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import hashlib
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from published_export.archive import production_root
from published_export.common import directory, encode, regular, require, strict, Refused
from collection_export.site import STATIC, verify, prepare, build
from collection_export.source import Scope

PORT = 8877
MIME = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
        "css": "text/css; charset=utf-8", "jpg": "image/jpeg", "png": "image/png",
        "gif": "image/gif", "webp": "image/webp", "mp4": "video/mp4"}


class CollectionHTTPServer(ThreadingHTTPServer):
    # A page requests up to 48 stickers at once. A backlog of 5 drops connections
    # while the previous page's image requests are still draining on macOS.
    request_queue_size = 128


def byte_range(value, size):
    match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", value)
    if not match or not any(match.groups()):
        return None
    start, end = match.groups()
    if not start:
        first, last = max(0, size - int(end)), size - 1
    else:
        first = int(start)
        last = min(int(end), size - 1) if end else size - 1
    return (first, last) if first <= last < size else None


def handler(folder, device, pin):
    verify(folder, device, pin)
    with regular(folder / "manifest.json", device, private=True) as f:
        raw = f.read()
    require(hashlib.sha256(raw).hexdigest() == pin, "清单发生变化")
    published = {"/" + name: (name, meta) for name, meta in strict(raw)["files"].items()
                 if name in (*STATIC, "entries.js") or name.startswith("assets/")}
    published["/"] = published["/index.html"]

    class LocalPage(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_error(self, code, message=None, explain=None):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            host = "127.0.0.1:%s" % self.server.server_port
            where = self.headers.get("Sec-Fetch-Site")
            navigation = (self.path in ("/", "/index.html") and self.headers.get("Sec-Fetch-Mode") == "navigate"
                          and self.headers.get("Sec-Fetch-Dest") == "document")
            if (self.client_address[0] != "127.0.0.1" or self.headers.get_all("Host") != [host]
                    or self.headers.get_all("Origin") not in (None, ["http://" + host])
                    or not (where in (None, "none", "same-origin") or (where == "same-site" and navigation))):
                return self.send_error(403)
            if self.path not in published:
                return self.send_error(404)
            name, info = published[self.path]
            mime = MIME.get(name.rsplit(".", 1)[-1], "application/octet-stream")
            try:
                with regular(folder / name, device, private=True) as f:
                    if os.fstat(f.fileno()).st_size != info["size"] or hashlib.file_digest(f, "sha256").hexdigest() != info["sha256"]:
                        return self.send_error(409)
                    asset = name.startswith("assets/")
                    ranges = self.headers.get_all("Range", []) if asset else []
                    first, last = 0, info["size"] - 1
                    if ranges:
                        interval = byte_range(ranges[0], info["size"]) if len(ranges) == 1 else None
                        if interval is None:
                            self.send_response(416)
                            self.send_header("Content-Range", 'bytes */%d' % info["size"])
                            self.send_header("Content-Length", "0")
                            self.send_header("Cache-Control", "no-store")
                            self.end_headers()
                            return
                        first, last = interval
                    remaining = last - first + 1
                    f.seek(first)
                    self.send_response(206 if ranges else 200)
                    if asset:
                        self.send_header("Accept-Ranges", "bytes")
                    if ranges:
                        self.send_header("Content-Range", 'bytes %d-%d/%d' % (first, last, info["size"]))
                    self.send_header("Content-Type", mime)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                                     "style-src 'self'; img-src 'self'; media-src 'self'; frame-ancestors 'none'; "
                                     "base-uri 'none'; form-action 'none'; connect-src 'none'")
                    if mime == "application/octet-stream":
                        self.send_header("Content-Disposition", "attachment")
                    self.send_header("Content-Length", str(remaining))
                    self.end_headers()
                    if self.command == "GET":
                        while remaining:
                            block = f.read(min(remaining, 256 * 1024))
                            if not block:
                                self.close_connection = True
                                return
                            self.wfile.write(block)
                            remaining -= len(block)
            except (BrokenPipeError, ConnectionResetError):
                return
            except (OSError, Refused):
                self.close_connection = True
                return self.send_error(409)
    return LocalPage


def run():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("serve-current", help="手动启动本机已核验的资料页，不接触原库")
    for action in ("plan", "build", "verify", "serve"):
        op = commands.add_parser(action, allow_abbrev=False)
        if action in ("plan", "build"):
            op.add_argument("--request", required=True, type=Path, help="Private explicit collection selection JSON")
        else:
            op.add_argument("--job", required=True)
        if action != "plan":
            op.add_argument("--expect", required=True)
    args = parser.parse_args()
    root = production_root()
    device = root.stat().st_dev
    if args.action in ("plan", "build"):
        require(args.request.name == "collection-request.json" and (root / "validation") in args.request.parents,
                "请选择本次私有选区文件")
        directory(args.request.parent, device, private=True)
        with regular(args.request, device, private=True) as stream:
            spec = strict(stream.read(1024**2 + 1))
        selections = [(Scope(**item["scope"]), item["schema_sha256"]) for item in spec["selections"]]
        if args.action == "plan":
            return prepare(root, Path(spec["backup"]), selections)[0]
        return build(root, Path(spec["backup"]), selections, args.expect)
    if args.action == "serve-current":
        with regular(directory(root / "runtime", device, private=True) / "collection-site.json",
                     device, private=True) as stream:
            pointer = strict(stream.read(4096))
        require(set(pointer) == {"job", "manifest_sha256"}, "本机资料页指针无效")
        args.job, args.expect = pointer["job"], pointer["manifest_sha256"]
    require(re.fullmatch("[0-9a-f]{32}", args.job), "任务 ID 无效")
    folder = directory(root / "exports", device, private=True) / args.job
    if args.action == "verify":
        return verify(folder, device, args.expect)
    local = handler(folder, device, args.expect)
    with CollectionHTTPServer(("127.0.0.1", PORT), local) as server:
        print("Collection reader: http://127.0.0.1:%d/" % server.server_port, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(encode(run()), flush=True)
    except Refused as problem:
        sys.exit("拒绝：" + str(problem))
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as problem:
        sys.exit("未完成：" + type(problem).__name__)
