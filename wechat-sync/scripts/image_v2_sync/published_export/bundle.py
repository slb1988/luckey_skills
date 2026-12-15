"""Assemble a new private package and verify its complete file inventory before rename."""
import hashlib
import os
import re
import secrets
import tempfile

from .archive import snapshot
from .common import directory, encode, regular, require, strict
from .render import render
from .selection import check_space, scan

NAME = re.compile(r"c[1-9]\d*(?:\.md|\.jsonl|\.html|-\d+\.js|-m\d+\.html)|reader\.(?:js|css)|index\.html|resource-report\.jsonl")
ASSET = re.compile(r"([0-9a-f]{64})\.(?:jpg|png|gif|webp|wav|silk|mp4|pdf|zip|bin)")


def copy_assets(root, folder, files):
    if not files:
        return
    (folder / "assets").mkdir(mode=0o700)
    device = root.stat().st_dev
    for sha, (src, dest, size) in files.items():
        check_space(folder, size)
        with regular(root / src, device) as source, (folder / dest).open("xb") as output:
            require(os.fstat(source.fileno()).st_size == size, "媒体大小不符")
            h = hashlib.sha256()
            while chunk := source.read(1024**2):
                h.update(chunk)
                output.write(chunk)
            require(h.hexdigest() == sha and output.tell() == size, "媒体摘要不符")


def inventory(folder, device, names=NAME):
    result = {}
    directory(folder, device, private=True)
    for entry in folder.iterdir():
        if entry.name == "manifest.json":
            continue
        if entry.name == "assets":
            directory(entry, device, private=True)
            paths = entry.iterdir()
        else:
            require(names.fullmatch(entry.name), "包内出现未知文件")
            paths = [entry]
        for path in paths:
            media = path.parent != folder
            match = ASSET.fullmatch(path.name) if media else None
            require(not media or match, "包内媒体名称无效")
            with regular(path, device, private=True) as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
                size = os.fstat(stream.fileno()).st_size
            require(not media or sha == match[1], "包内媒体摘要不符")
            result[path.relative_to(folder).as_posix()] = dict(size=size, sha256=sha)
    return result


def verified_manifest(folder, device, expected, names=NAME):
    directory(folder, device, private=True)
    with regular(folder / "manifest.json", device, private=True) as handle:
        raw = handle.read()
    actual = hashlib.sha256(raw).hexdigest()
    require(expected is None or expected == actual, "清单摘要不符")
    manifest = strict(raw)
    files = inventory(folder, device, names)
    require(encode(files) == encode(manifest["files"]) and "resource-report.jsonl" in files, "文件清单不匹配")
    return manifest, files, actual


def verify(folder, device, expected=None):
    manifest, files, actual = verified_manifest(folder, device, expected)
    require(manifest["version"] == 1 and manifest["summary"]["messages"] > 0, "导出清单版本或计数无效")
    summary = manifest["summary"]
    require(sum(c["messages"] for c in summary["conversations"].values()) == summary["messages"], "消息总数不符")
    for key, counts in summary["conversations"].items():
        require(re.fullmatch(r"c[1-9]\d*", key), "会话编号无效")
        for fmt in summary["formats"]:
            require(fmt in ("md", "html", "jsonl") and key + "." + fmt in files, "会话文件缺失")
        if "jsonl" in summary["formats"]:
            count = 0
            with regular(folder / (key + ".jsonl"), device, private=True) as stream:
                for count, line in enumerate(stream, 1):
                    row = strict(line)
                    require(row["id"] == "m%d" % count, "消息编号不连续")
            require(count == counts["messages"], "消息条数不符")
    if "html" in summary["formats"]:
        require({"index.html", "reader.css", "reader.js"}.issubset(files), "阅读页资源不完整")
    verify_resources(folder, device, files, summary)
    return dict(manifest_sha256=actual, files=len(files), messages=summary["messages"], assets=summary["assets"])


def verify_resources(folder, device, files, summary):
    referenced = set()
    with regular(folder / "resource-report.jsonl", device, private=True) as stream:
        for line in stream:
            for asset in strict(line)["files"]:
                path = asset["path"]
                require(path.startswith("assets/") and files.get(path) ==
                        dict(size=asset["size"], sha256=asset["sha256"]), "媒体明细不匹配")
                referenced.add(path)
    require(referenced == {name for name in files if name.startswith("assets/")} and
            len(referenced) == summary["assets"] and
            sum(files[name]["size"] for name in referenced) == summary["asset_bytes"], "媒体集合不匹配")


def deliver(root, folder, manifest, check):
    raw = (encode(manifest) + "\n").encode()
    with (folder / "manifest.json").open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    device = root.stat().st_dev
    result = check(folder, device, hashlib.sha256(raw).hexdigest())
    check_space(root, 0)
    destination = root / "exports"
    destination.mkdir(mode=0o700, exist_ok=True)
    directory(destination, device, private=True)
    job = secrets.token_hex(16)
    target = destination / job
    require(not os.path.lexists(target), "目标已存在")
    folder.rename(target)
    return dict(result, job=job, path=str(target), state="verified")


def export(root, options, expected, open_snapshot=snapshot):
    require(re.fullmatch("[0-9a-f]{64}", expected or ""), "请先预检并提供 --expect")
    device = root.stat().st_dev
    tmp = directory(root / "collector/work/tmp", device, private=True)
    check_space(root, 1024**2)
    with tempfile.TemporaryDirectory(prefix="export-", dir=tmp) as name:
        work = directory(tmp / name, device, private=True)
        with open_snapshot(options.linked) as source:
            require(source.root == root, "档案根目录不匹配")
            selection = scan(source, options, work)
        summary = selection.summary
        require(expected == summary["plan_sha256"], "选区、参数或快照已变化，请重新预检")
        require(summary["messages"], "筛选结果为空，未导出")
        check_space(root, summary["estimated_peak_bytes"])
        folder = work / "bundle"
        folder.mkdir(mode=0o700)
        render(folder, work, selection)
        copy_assets(root, folder, selection.files)
        manifest = dict(version=1, summary=summary, titles=selection.titles, files=inventory(folder, device))
        return deliver(root, folder, manifest, verify)
