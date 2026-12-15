"""Import explicitly selected, readable sticker originals; never fetch or inspect a live account."""
from collections import Counter
from dataclasses import replace
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile

from published_export.archive import viewer_contract
from published_export.common import directory, encode, regular, require, strict
from published_export.selection import check_space
from .package import collect, MAX_ITEMS
from .resources import image_format, media_index, prove
from .source import MEMBERS, Scope, checked_backup, open_source

LIMIT = 128 * 1024**2
IMAGE = re.compile(r"[^./\\:\x00-\x1f][^/\\:\x00-\x1f]{0,210}\.(?:png|jpe?g|gif|webp|bin|pack)", re.I)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path, device, limit, private=False):
    with regular(path, device, private=private) as f:
        size = os.fstat(f.fileno()).st_size
        require(0 < size <= limit, "输入为空或超过预算")
        data = f.read(size + 1)
        require(size == len(data), "输入不稳定")
        return data


def album_layout(db, columns, scope, allowed):
    require(scope.group.startswith("package:") and not scope.query, "整包仅适用于明确指定且未过滤的专辑")
    fields = columns[MEMBERS].copy()
    for _, name, _, _, _, _, hidden in db.execute("SELECT * FROM pragma_table_xinfo(?)", (MEMBERS,)):
        key = name.removesuffix("_")
        if key in ("emoticon_offset", "emoticon_size"):
            require(not hidden and key not in fields, "专辑位置字段冲突")
            fields[key] = '"' + name + '"'
    require({"emoticon_offset", "emoticon_size"} <= fields.keys(), "专辑缺少原件位置字段")
    sql = (f'SELECT lower({fields["md5"]}),{fields["emoticon_offset"]},{fields["emoticon_size"]} '
           f'FROM {MEMBERS} WHERE {fields["package_id"]}=? COLLATE BINARY ORDER BY {fields["emoticon_offset"]}')
    layout = []
    end = 0
    seen = set()
    for key, start, length in db.execute(sql, (scope.group.split(":", 1)[1],)):
        require(key in allowed and key not in seen, "专辑成员重复或超出选区")
        require(type(start) is int and type(length) is int and start == end and 0 < length <= LIMIT-start,
                "专辑位置重叠、不连续或越界")
        layout.append((key, start, length))
        seen.add(key)
        end += length
    require(seen and seen == allowed, "整包成员与指定专辑不一致")
    return layout


def unpack(data, allowed, layout=None):
    if layout is not None:
        require(layout and layout[-1][1] + layout[-1][2] == len(data), "专辑总长度不符，不接收密文或缩略图包")
    parts = layout if layout is not None else [(None, 0, len(data))]
    for key, offset, length in parts:
        image = data[offset:offset+length]
        identity = hashlib.md5(image, usedforsecurity=False).hexdigest()
        require(identity in allowed and (key is None or key == identity), "图片与数据库的原件摘要不符")
        image_format(io.BytesIO(image))
        yield identity, image


def put(directory_path, name, data):
    """A repeat may reuse an exact object, never replace a conflicting file."""
    target = directory_path / name
    device = directory_path.stat().st_dev
    if not os.path.lexists(target):
        with target.open("xb") as stream:
            opened = os.fstat(stream.fileno())
            try:
                require(stream.write(data) == len(data), "写入未完成")
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                if os.path.samestat(opened, target.lstat()):
                    target.unlink()
                raise
    with regular(target, device, private=True) as stream:
        require(os.fstat(stream.fileno()).st_size == len(data)
                and hashlib.file_digest(stream, "sha256").hexdigest() == digest(data), "目标文件冲突")


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare_images(root, request, inputs, expect=None):
    device = root.stat().st_dev
    require(request.name == "collection-request.json" and root / "validation" in request.parents,
            "需要已确认的资料页选区")
    directory(request.parent, device, private=True)
    require(inputs.name == "sticker-files.json", "需要指定表情文件清单")
    checked_backup(root, inputs.parent)
    spec = strict(read_file(request, device, 1024**2, True))
    backup = checked_backup(root, Path(spec["backup"]))
    picked = strict(read_file(inputs, device, 1024**2, True))
    require(type(picked) is dict and set(picked) == {"version", "groups"} and
            type(picked["version"]) is int and picked["version"] == 1 and type(picked["groups"]) is list
            and picked["groups"], "表情文件清单格式不符")
    owner = viewer_contract(root)[0]
    scopes = {}
    for selected in spec["selections"]:
        scope = Scope(**selected["scope"])
        if scope.kind == "stickers":
            scope.validate()
            require(scope.owner == owner and scope.group not in scopes, "表情账号或分类冲突")
            scopes[scope.group] = (scope, selected)
    plan = hashlib.sha256(encode(["sticker-import-1", spec, str(inputs), picked]).encode())
    seen, objects, manifests = set(), {}, {}
    added = existing = total = files = 0
    verify = []
    for group in picked["groups"]:
        require(type(group) is dict and set(group) in ({"group", "images"}, {"group", "album"}),
                "每组须明确选择散图或整包")
        name = group["group"]
        require(name in scopes and name not in seen, "未授权或重复的表情分类")
        seen.add(name)
        scope, selected = scopes[name]
        with open_source(root, backup, scope) as (db, cols, schema):
            require(schema == selected["schema_sha256"], "表情备份已变化，请重新检查")
            entries = collect(db, cols, scope, Counter())
            allowed = {item.key for item in entries}
            layout = album_layout(db, cols, scope, allowed) if "album" in group else None
        plan.update(encode([sorted(allowed), layout]).encode())
        rules = media_index(backup, scope, entries)
        for (key, _), rule in rules.items():
            prove(backup, rule, "image", key)
        paths = [group["album"]] if layout is not None else group["images"]
        require(type(paths) is list and paths and len(paths) + files <= MAX_ITEMS, "图片清单为空或过长")
        batch = set()
        for filename in paths:
            require(type(filename) is str and IMAGE.fullmatch(filename), "只读清单同目录的指定图片或明文包")
            data = read_file(inputs.parent / filename, device, LIMIT-total)
            files += 1
            total += len(data)
            plan.update(hashlib.sha256(data).digest())
            for key, image in unpack(data, allowed, layout):
                require(key not in batch, "同组原件重复")
                batch.add(key)
                sha = digest(image)
                if (key, 1) in rules:
                    require(rules[key, 1]["sha256"] == sha, "已有关联与输入冲突")
                    existing += 1
                    continue
                objects[sha] = image
                rules[key, 1] = dict(id=key, slot=1, path="resources/" + sha, size=len(image), sha256=sha)
                added += 1
        ordered = [rules[k] for k in sorted(rules)]
        body = (encode(dict(version=1, kind="stickers", owner=owner, group=name, items=ordered)) + "\n").encode()
        require(len(body) <= 4 * 1024**2, "单组清单过大")
        pin = digest(body)
        plan.update(pin.encode())
        manifests[pin] = body
        selected["scope"]["media_sha256"] = pin
        verify.append((replace(scope, media_sha256=pin), entries, rules))
    new_spec = (encode(spec) + "\n").encode()
    require(len(new_spec) <= 1024**2, "输出选区过大")
    summary = dict(plan_sha256=plan.hexdigest(), groups=len(seen), input_files=files, input_bytes=total,
                   added=added, already_present=existing, unique_objects=len(objects))
    if expect is None:
        return dict(summary, state="planned")
    require(expect == summary["plan_sha256"] and added, "计划已变化或没有新增原件")
    check_space(root, total + sum(map(len, manifests.values())) + 4096 * len(objects) + 1024**2)
    out = backup / "resources"
    out.mkdir(mode=0o700, exist_ok=True)
    directory(out, device, private=True)
    for sha, image in objects.items():
        put(out, sha, image)
    sync_dir(out)
    for pin, body in manifests.items():
        put(backup, "export-media-" + pin + ".json", body)
    sync_dir(backup)
    for scope, entries, rules in verify:
        with open_source(root, backup, scope) as (_, _, schema):
            require(schema == scopes[scope.group][1]["schema_sha256"], "表情备份已变化，未交付新选区")
        require(media_index(backup, scope, entries) == rules, "清单回读失败")
        for (key, _), rule in rules.items():
            prove(backup, rule, "image", key)
    evidence = Path(tempfile.mkdtemp(prefix="sticker-import-", dir=directory(root / "validation", device, True)))
    put(evidence, "collection-request.json", new_spec)
    sync_dir(evidence)
    sync_dir(evidence.parent)
    return dict(summary, state="prepared_not_published", request=str(evidence / "collection-request.json"))
