"""Project allowlisted human-readable fields, not raw database rows or remote media URLs."""
from dataclasses import dataclass, field as factory
from datetime import datetime
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from published_export.common import require
from published_export.content import Budget, Rejected, field, join, safe_url, xml_root
from .source import STICKER_ORDER, PACKAGES, MEMBERS, CAPTIONS, STICKERS

FAV_TYPES = {1: "文本", 2: "图片", 3: "语音", 4: "视频", 5: "链接", 6: "位置", 7: "音乐",
             8: "文件", 10: "商品", 14: "聊天记录", 16: "其他收藏", 18: "笔记", 19: "小程序",
             20: "视频号", 24: "轻应用", 37: "表情"}
RECORD_TYPES = {1: "文本", 2: "图片", 3: "名片", 4: "语音", 5: "视频", 6: "链接",
                7: "位置", 8: "文件", 17: "聊天记录", 19: "小程序", 22: "小程序", 37: "表情"}
CATEGORIES = {"图片": "image", "表情": "image", "语音": "audio", "视频": "video", "文件": "file"}
MD5 = re.compile("[a-f0-9]{32}")


@dataclass
class Entry:
    key: str
    label: str
    time: str
    text: str = ""
    slots: list = factory(default_factory=list)
    warnings: list = factory(default_factory=list)

    def add_slot(self, category, value):
        value = (value or "").lower()
        self.slots.append((category, value if MD5.fullmatch(value) else ""))


def stamp(epoch):
    require(type(epoch) is int and 0 < epoch < 253402214400, "备份时间无效")
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def decoded(value):
    if isinstance(value, bytes):
        if value.startswith(b"\x28\xb5\x2f\xfd"):
            # Use only the existing bounded field decoder. No database or key access.
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            try:
                from cipher_reader import decode_content
                value, _ = decode_content(value)
            finally:
                sys.path.pop(0)
        else:
            value = value.decode("utf-8")
    if not isinstance(value, str) or len(value.encode()) > 1024**2:
        raise Rejected("unsupported_content")
    return value


def link(value):
    value = safe_url(value)
    return urlsplit(value)._replace(query="", fragment="").geturl() if value else ""


def fields(node, *paths):
    for path in paths:
        value = field(node, path)
        if value:
            return value
    return ""


def normalize_references(text):
    # Some old text favorites store XML 1.0 forbidden controls as numeric references.
    def scalar(m):
        s = m[1]
        n = int(s[1:], 16) if s.startswith("x") else int(s)
        if n in (9, 10, 13) or 32 <= n <= 0xd7ff or 0xe000 <= n <= 0xfffd or 0x10000 <= n <= 0x10ffff:
            return m[0]
        return "\ufffd"

    return re.sub(r"&#(x[0-9a-fA-F]{1,8}|[0-9]{1,9});", scalar, text)


def part_details(part):
    fmt = field(part, "datafmt").lower().lstrip(".")
    size = field(part, "fullsize")
    return " · ".join(filter(None, (
        fmt.upper() if re.fullmatch("[a-z0-9]{1,8}", fmt) else "",
        "{:,} 字节".format(int(size)) if re.fullmatch("[1-9][0-9]{0,12}", size) else "")))


def favorite_parts(container, entry, budget, record, depth=0):
    if depth > 6:
        entry.warnings.append("depth_limit")
        return
    for part in container.findall("datalist/dataitem"):
        if not budget.remaining:
            entry.warnings.append("record_limit")
            break
        budget.remaining -= 1
        typ = part.get("datatype", "")
        label = (RECORD_TYPES if record else FAV_TYPES).get(int(typ) if re.fullmatch("[0-9]{1,5}", typ) else 0, "未知项")
        if not record and entry.label == "其他收藏" and typ == "15" and field(part, "datafmt").lower().lstrip(".") == "mp4":
            entry.label = label = "视频"
        nested = part.find("recorditem")
        if nested is not None:
            label = "聊天记录"
        title = fields(part, "datatitle", "weburlitem/pagetitle", "locitem/poiname")
        text = fields(part, "datadesc", "weburlitem/pagedesc", "locitem/label")
        if text.lstrip().startswith(("<msg", "<appmsg", "<recordinfo", "<favitem")):
            text = ""
            entry.warnings.append("embedded_xml_omitted")
        if label in CATEGORIES:
            note = (entry.label == "笔记" and label == "文件" and
                    field(part, "datafmt").lower().lstrip(".") in ("htm", "html"))
            entry.add_slot("note" if note else CATEGORIES[label], field(part, "fullmd5"))
        detail = join(title, text, link(fields(part, "weburlitem/clean_url", "weburlitem/pageurl", "link")))
        if not record and not detail and label in ("未知项", "链接"):
            continue
        if label in CATEGORIES:
            detail = join(detail, part_details(part))
        who = field(part, "datasrcname") if record else ""
        yield "  " * depth + " · ".join(filter(None, (label, who, detail)))
        if nested is not None:
            if not len(nested):
                nested = xml_root(nested.text or "", budget, entry.warnings)
            yield from favorite_parts(nested, entry, budget, True, depth + 1)


def favorite(key, typ, epoch, content):
    entry = Entry(str(key), FAV_TYPES.get(typ, "其他收藏"), stamp(epoch))
    try:
        text = decoded(content)
        if typ == 1 and not text.lstrip().startswith("<"):
            entry.text = text
        else:
            budget = Budget()
            budget.remaining = 5000
            try:
                root = xml_root(text, budget, entry.warnings)
            except Rejected as exc:
                if typ != 1 or str(exc) != "malformed_xml" or "<![CDATA[" in text:
                    raise
                fixed = normalize_references(text)
                if fixed == text:
                    raise
                root = xml_root(fixed, budget, entry.warnings)
                entry.warnings.append("invalid_xml_character_replaced")
            if root.tag != "favitem":
                root = root.find("favitem")
            if root is None or root.get("type", str(typ)) != str(typ):
                raise Rejected("favorite_type_mismatch")
            head = join(fields(root, "title", "weburlitem/pagetitle", "appbranditem/sourcedisplayname",
                               "productitem/producttitle", "liteappitem/title"),
                        fields(root, "desc", "weburlitem/pagedesc", "locitem/poiname", "locitem/label",
                               "productitem/productdesc", "liteappitem/des"),
                        field(root, "finderFeed/nickname") if typ == 20 else "",
                        field(root, "finderFeed/desc") if typ == 20 else "",
                        link(fields(root, "weburlitem/clean_url", "weburlitem/pageurl", "link", "source/link"))
                        if typ == 5 else "")
            lines = list(favorite_parts(root, entry, budget, typ == 14))
            entry.text = "\n".join(([head] if head else []) + lines)
            if not entry.slots and entry.label in CATEGORIES:
                entry.add_slot(CATEGORIES[entry.label], field(root, "fullmd5"))
        if not entry.text and not entry.slots:
            entry.warnings.append("no_readable_content")
    except (Rejected, UnicodeError):
        entry.slots.clear()
        entry.warnings.append("unsupported_content")
    return entry


def favorites(db, scope):
    clauses = ["coalesce(flag,0)=0"]
    params = []
    if scope.ids:
        clauses.append("local_id IN (" + ",".join("?" for _ in scope.ids) + ")")
        params.extend(map(int, scope.ids))
    if scope.since is not None:
        clauses.append("update_time>=? AND update_time<?")
        params.extend((scope.since, scope.until))
    if scope.favorite_type is not None:
        clauses.append("(type & 4294967295)=?")
        params.append(scope.favorite_type)
    sql = ("SELECT local_id,type,update_time,content FROM fav_db_item WHERE " + " AND ".join(clauses)
           + " ORDER BY update_time,local_id")
    for key, raw, epoch, content in db.execute(sql, params):
        require(type(key) is int and key > 0 and type(raw) is int, "收藏身份或类型无效")
        require(not scope.ids or str(key) in scope.ids, "收藏选区不符")
        yield favorite(key, raw & 0xffffffff, epoch, content)


def timeline(content):
    root = xml_root(decoded(content), Budget(), [])
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1].lower()
    nodes = [node for node in root.iter() if node.tag == "timelineobject"]
    if len(nodes) != 1:
        raise Rejected("unsupported_timeline")
    return nodes[0]


def moments(db, scope, omitted):
    sql = "SELECT tid,user_name,content FROM SnsTimeLine WHERE user_name=? COLLATE BINARY"
    params = [scope.owner]
    if scope.ids:
        sql += " AND tid IN (" + ",".join("?" for _ in scope.ids) + ")"
        params.extend(n if n < 1 << 63 else n - (1 << 64) for n in map(int, scope.ids))
    for tid, author, content in db.execute(sql + " ORDER BY tid", params):
        require(type(tid) is int and tid != 0 and author == scope.owner, "动态行身份无效")
        key = str(tid % (1 << 64))
        try:
            node = timeline(content)
        except (Rejected, UnicodeError):
            omitted["unsupported_content"] += 1
            continue
        # The backup may include unrelated profiles and nested shared authors.
        if (any(len(node.findall(k)) != 1 for k in ("username", "id", "createtime"))
                or node.findtext("username") != author or node.findtext("id") != key):
            omitted["identity_mismatch"] += 1
            continue
        date = field(node, "createtime")
        if not re.fullmatch("[1-9][0-9]{0,10}", date):
            omitted["invalid_time"] += 1
            continue
        epoch = int(date)
        if scope.since is not None and not scope.since <= epoch < scope.until:
            continue
        entry = Entry(key, "我的朋友圈", stamp(epoch), join(
            field(node, "contentdesc"), field(node, "contentobject/title"),
            field(node, "contentobject/description"), link(field(node, "contentobject/contenturl"))))
        for media in node.findall("contentobject/medialist/media"):
            category = "video" if (field(media, "type") in ("6", "15") or
                                   field(node, "contentobject/type") in ("4", "15")) else "image"
            url = media.find("url")
            entry.add_slot(category, url.get("md5") if url is not None else "")
            size = media.find("size")
            if size is not None:
                dims = [size.get(key, "") for key in ("width", "height")]
                if all(re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6})?", d) and int(float(d)) > 0 for d in dims):
                    label = "视频" if category == "video" else "图片"
                    entry.text = join(entry.text, "%s %d · %d × %d" % (
                        label, len(entry.slots), int(float(dims[0])), int(float(dims[1]))))
        if not entry.text and not entry.slots:
            entry.warnings.append("no_readable_content")
        yield entry


def stickers(db, cols, group):
    if group in STICKER_ORDER:
        order = STICKER_ORDER[group]
        key = cols[order]["md5"]
        caption = "''"
        if STICKERS in cols:
            c = cols[STICKERS]
            fallback = "''"
            if CAPTIONS in cols and "product_id" in c:
                names = cols[CAPTIONS]
                fallback = (f'(SELECT a.{names["caption"]} FROM {CAPTIONS} a '
                            f'WHERE a.{names["md5"]}=s.{c["md5"]} COLLATE NOCASE '
                            f'AND a.{names["package_id"]}=s.{c["product_id"]} COLLATE BINARY '
                            f'AND length(a.{names["caption"]})>0 '
                            f"ORDER BY lower(a.{names['language']}) IN ('zh_cn','zh_hans','zh') DESC,a.rowid LIMIT 1)")
            caption = (f"""(SELECT coalesce(nullif(s.{c["caption"]},''),{fallback}) """
                       f'FROM {STICKERS} s WHERE s.{c["md5"]}=m.{key} COLLATE NOCASE ORDER BY s.rowid LIMIT 1)')
        sql = f"SELECT m.{key},{caption} FROM {order} m ORDER BY m.rowid"
        params = ()
        label = "收藏表情" if group == "favorites" else "自定义表情"
    else:
        package = group.split(":", 1)[1]
        p, f = cols[PACKAGES], cols[MEMBERS]
        selected = db.execute(f'SELECT {p["package_name"]} FROM {PACKAGES} WHERE {p["package_id"]}=? COLLATE BINARY '
                              f'AND {p["remove_time"]}=0 LIMIT 2', (package,)).fetchall()
        require(len(selected) == 1, "指定表情专辑不存在、已移除或身份不唯一")
        label = selected[0][0] or "表情专辑"
        caption = "''"
        if CAPTIONS in cols:
            c = cols[CAPTIONS]
            caption = (f'(SELECT {c["caption"]} FROM {CAPTIONS} c WHERE c.{c["package_id"]}=m.{f["package_id"]} COLLATE BINARY '
                       f'AND c.{c["md5"]}=m.{f["md5"]} COLLATE NOCASE '
                       f"ORDER BY CASE WHEN lower({c['language']}) IN ('zh_cn','zh_hans','zh') THEN 0 ELSE 1 END,rowid LIMIT 1)")
        sql = (f'SELECT m.{f["md5"]},{caption} FROM {MEMBERS} m WHERE m.{f["package_id"]}=? COLLATE BINARY '
               f'ORDER BY m.{f["sort_order"]},m.{f["md5"]}')
        params = (package,)
    seen = set()
    for key, caption in db.execute(sql, params):
        require(isinstance(key, str) and MD5.fullmatch(key.lower()), "表情内容标识无效")
        key = key.lower()
        if key in seen:
            continue
        seen.add(key)
        yield Entry(key, label, "", caption or "未命名表情", [("image", key)])
