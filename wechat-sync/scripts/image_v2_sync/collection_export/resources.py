"""Only explicitly listed plaintext files with a matching backup content digest."""
import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import subprocess

from published_export.assets import EXT, HASH
from published_export.common import regular, require, strict


def media_index(backup, scope, entries):
    if not scope.media_sha256:
        return {}
    require(HASH.fullmatch(scope.media_sha256), "清单摘要格式无效")
    # Different scopes in one site must not overwrite one another's approvals.
    path = backup / ("export-media-" + scope.media_sha256 + ".json")
    if not os.path.lexists(path):
        path = backup / "export-media.json"
    with regular(path, backup.stat().st_dev, private=True) as f:
        raw = f.read(4 * 1024**2 + 1)
    require(len(raw) <= 4 * 1024**2 and hashlib.sha256(raw).hexdigest() == scope.media_sha256, "清单摘要不匹配")
    data = strict(raw)
    require(set(data) == {"version", "kind", "owner", "group", "items"} and type(data["version"]) is int
            and data["version"] == 1 and data["kind"] == scope.kind and data["owner"] == scope.owner
            and data["group"] == scope.group and type(data["items"]) is list and data["items"], "清单绑定无效")
    index = {}
    targets = {item.key: item for item in entries}
    for rule in data["items"]:
        require(set(rule) == {"id", "slot", "sha256", "size", "path"}, "清单字段不符")
        key, n = rule["id"], rule["slot"]
        require(type(key) is str and key in targets and type(n) is int and 1 <= n <= len(targets[key].slots)
                and (key, n) not in index, "清单含未选条目、无效槽位或重复关联")
        require(targets[key].slots[n-1][1] and HASH.fullmatch(rule["sha256"]) and type(rule["size"]) is int
                and 0 < rule["size"] <= 512 * 1024**2, "缺少内容证明或超出单文件限额")
        require(re.fullmatch(r"resources/[^./\\\x00-\x1f][^/\\\x00-\x1f]{0,220}", rule["path"]),
                "资源必须是备份 resources 中的直接普通文件")
        index[key, n] = rule
    return index


def image_format(stream):
    from PIL import Image
    with Image.open(stream, formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
        pixels = 0
        for i in range(501):
            try:
                image.seek(i)
            except EOFError:
                break
            pixels += image.width * image.height
            require(i < 500 and pixels <= 100_000_000, "动画或图片超过解码预算")
            image.load()
        return image.format.lower()


def video_playable(stream):
    # Force the local MP4 demuxer; do not resolve playlists, URLs or referenced files.
    cmd = ["/opt/homebrew/bin/ffprobe", "-v", "error", "-protocol_whitelist", "pipe", "-f", "mov",
           "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height:stream_disposition=attached_pic",
           "-of", "json", "-i", "pipe:0"]
    # A buffered rewind need not rewind the OS descriptor inherited by ffprobe.
    os.lseek(stream.fileno(), 0, os.SEEK_SET)
    run = subprocess.run(cmd, stdin=stream, capture_output=True, timeout=45)
    require(run.returncode == 0, "视频容器不可读")
    tracks = strict(run.stdout).get("streams", [])
    videos = [t for t in tracks if t["codec_type"] == "video" and not t.get("disposition", {}).get("attached_pic")]
    require(len(videos) == 1 and 0 < videos[0]["width"] * videos[0]["height"] <= 8192**2, "视频轨道不符")
    track = videos[0]
    return (track["codec_name"] == "h264" and track.get("pix_fmt") in ("yuv420p", "yuvj420p")
            and all(t.get("codec_name") == "aac" for t in tracks if t["codec_type"] == "audio"))


class NoteText(HTMLParser):
    """Keep visible prose only; never emit original HTML, attributes or active URLs."""
    skip = {"head", "script", "style", "template", "noscript", "svg", "iframe", "object"}
    breaks = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.skip:
            self.hidden.append(tag)
        elif tag in self.breaks and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif tag in self.breaks and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def extract(self, data):
        self.feed(data.decode("utf-8-sig"))
        self.close()
        require(not self.hidden, "笔记结构不完整")
        return "\n".join(s.strip() for s in "".join(self.parts).splitlines() if s.strip())


def prove(backup, rule, category, expected_md5):
    src = Path(rule["path"])
    with regular(backup / src, backup.stat().st_dev) as f:
        sha = hashlib.sha256()
        md5 = hashlib.md5(usedforsecurity=False)
        while buf := f.read(1024**2):
            require(f.tell() <= rule["size"], "资源超过声明大小")
            sha.update(buf)
            md5.update(buf)
        require(f.tell() == rule["size"] and sha.hexdigest() == rule["sha256"] and md5.hexdigest() == expected_md5,
                "内容与备份或资源清单不符")
        f.seek(0)
        if category == "note":
            require(rule["size"] <= 1024**2, "笔记正文超过限额")
            return dict(note_text=NoteText().extract(f.read()))
        fmt, show = "attachment", False
        if category == "image":
            fmt, show = image_format(f), True
        elif category == "video":
            require(os.pread(f.fileno(), 12, 0)[4:8] == b"ftyp", "非 MP4 视频")
            fmt, show = "iso_bmff", video_playable(f)
    dest = "assets/" + rule["sha256"] + "." + EXT[fmt]
    return dict(path=dest, sha256=rule["sha256"], size=rule["size"], role=category, format=fmt, displayable=show)


def resolve(backup, item, index, files, enabled, counts):
    if not item.slots:
        return None
    chosen, slots = [], []
    for pos, (category, md5) in enumerate(item.slots, 1):
        rule = index.get((item.key, pos))
        slot = dict(slot=pos, kind=category)
        if rule:
            asset = prove(backup, rule, category, md5)
            if category == "note":
                require(asset["note_text"], "笔记没有可读取的文字")
                item.text += "\n" + asset["note_text"]
                require(len(item.text.encode()) <= 2 * 1024**2, "笔记合计超过限额")
                slot["status"] = "text_only"
            else:
                identity = (Path(rule["path"]), asset["path"], asset["size"])
                old = files.setdefault(asset["sha256"], identity)
                require(old[1:] == identity[1:], "同内容的资产类型不一致")
                chosen.append(asset)
                slot.update(status="available" if asset["displayable"] else "download_only", path=asset["path"])
        else:
            slot["status"] = "skipped" if not enabled else "unlinked"
            if not md5:
                slot["reason"] = "no_content_hash"
        slots.append(slot)
        counts[category + ":" + slot["status"]] += 1
    states = {s["status"] for s in slots}
    status = next(iter(states)) if len(states) == 1 else "partial" if "unlinked" in states else "available"
    return dict(status=status, files=chosen, slots=slots)
