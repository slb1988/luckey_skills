"""A bounded, allowlisted projection, independent of UI preview lengths."""
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "viewer"))
from rich_messages import Budget, Rejected, xml_root, safe_url

NAMES = {3: "图片", 34: "语音", 42: "名片", 43: "视频", 47: "表情", 48: "位置",
         50: "通话记录", 62: "小视频", 11000: "表情", 10000: "系统消息", 10002: "系统消息"}
CARDS = {"1": "文字", "4": "视频分享", "5": "链接", "6": "文件", "8": "表情",
         "33": "小程序", "36": "小程序", "51": "视频号", "57": "引用回复",
         "63": "视频号直播", "87": "群公告", "2000": "转账", "2001": "红包", "2003": "红包"}
FORWARDS = {"7", "14", "19", "20"}
ITEMS = {"1": "文字", "2": "图片", "3": "语音", "4": "视频", "5": "链接",
         "6": "位置", "7": "链接", "8": "文件", "17": "合并转发", "19": "小程序",
         "22": "小程序", "37": "表情"}
MAX_ITEMS = 5000
MAX_DEPTH = 6


def field(node, path):
    return (node.findtext(path) or "").strip()


def join(*values):
    return "\n".join(dict.fromkeys(v for v in values if v))


def location(node):
    point = node if node.tag == "location" else node.find(".//location")
    if point is None:
        point = node.find("locitem")
    if point is None:
        return ""
    return join(*(point.get(k) or field(point, k) for k in ("poiname", "label")))


def game(node):
    result = node.find(".//gameext")
    if result is None:
        return ""
    kind, n = (result.get(k) or field(result, k) for k in ("type", "content"))
    if kind == "2" and n in ("4", "5", "6", "7", "8", "9"):
        return "骰子：%d 点" % (int(n) - 3)
    if kind == "1" and n in ("1", "2", "3"):
        return "猜拳：" + ("剪刀", "石头", "布")[int(n) - 1]
    return ""


def public_link(node):
    # Never copy opaque query/fragment parameters, payment URLs or CDN attributes.
    url = safe_url(field(node, "url"))
    if not url:
        return ""
    parts = urlsplit(url)
    return parts._replace(query="", fragment="").geturl()


def system_text(root):
    if root.tag != "sysmsg":
        return ""
    template = root.find("sysmsgtemplate/content_template")
    if template is None:
        return field(root, "revokemsg/replacemsg")
    plain = field(template, "plain")
    values = {}
    for link in template.findall("link_list/link"):
        name = link.get("name")
        members = [field(m, "nickname") for m in link.findall("memberlist/member")]
        if not name or name in values or link.get("type") != "link_profile" or not members or not all(members):
            return plain
        values[name] = field(link, "separator").join(members)
    result = []
    size = 0
    for i, part in enumerate(field(template, "template").split("$")):
        if i % 2:
            if part not in values:
                return plain
            part = values[part]
        size += len(part)
        if size > 131072:
            return plain
        result.append(part)
    return "".join(result) or plain


def forward_items(container, budget, warnings, depth=1):
    if container is None:
        warnings.append("missing_record")
        return []
    if depth > MAX_DEPTH:
        warnings.append("depth_limit")
        return []
    if not len(container):
        try:
            container = xml_root(container.text or "", budget, warnings)
        except Rejected as exc:
            warnings.append(str(exc))
            return []
    listing = container if container.tag == "datalist" else container.find("datalist")
    if listing is None:
        listing = container.find("recordinfo/datalist")
    if listing is None:
        listing = container
    nodes = listing.findall("dataitem")
    if not nodes:
        warnings.append("missing_record")
    output = []
    for idx, node in enumerate(nodes):
        if budget.remaining <= 0:
            warnings.append("record_limit:read=%d,total=%d" % (idx, len(nodes)))
            break
        budget.remaining -= 1
        code = node.get("datatype") or field(node, "datatype")
        kind = ITEMS.get(code, "未识别子项")
        text = field(node, "datadesc")
        if code in ("10000", "10002") and budget.exclude_system:
            continue
        if text.lstrip().startswith("<") and code != "1":
            # Embedded XML may contain transport credentials or a filtered quotation.
            text = ""
            warnings.append("embedded_xml_omitted")
        entry = dict(kind=kind, sender=field(node, "sourcename") or field(node, "displayname"),
                     time=field(node, "sourcetime"), text=join(field(node, "datatitle"),
                     field(node, "weburlitem/title"), text if code != "17" else "",
                     location(node) if code == "6" else ""))
        if code == "17":
            nested = node.find("recordxml")
            entry["children"] = forward_items(nested if nested is not None else node.find("recorditem"),
                                               budget, warnings, depth + 1)
        if code in ("2", "3", "4", "8", "37"):
            entry["category"] = {"2": "image", "3": "voice", "4": "video", "8": "file", "37": "image"}[code]
            entry["media_status"] = "unlinked"
        output.append(entry)
    return output


def app_card(root, subtype, out, budget, expand):
    app = root if root.tag == "appmsg" else root.find("appmsg")
    if app is None:
        raise Rejected("missing_appmsg")
    typ = field(app, "type") or subtype
    if not re.fullmatch("[0-9]{1,10}", typ):
        typ = ""
    title = field(app, "title")
    out.update(subtype=typ, kind=CARDS.get(typ, "未识别卡片"), text=title)
    if subtype and typ != subtype:
        out["warnings"].append("subtype_conflict")
    if typ in FORWARDS:
        out["kind"] = "合并转发"
        if expand:
            out["children"] = forward_items(app.find("recorditem"), budget, out["warnings"])
        else:
            out["warnings"].append("summary_only")
    elif typ == "57" or app.find("refermsg") is not None:
        out["kind"] = "引用回复"
        value = field(app, "refermsg/svrid") or field(app, "refermsg/msgid")
        out["_reference"] = value if re.fullmatch("[1-9][0-9]{0,19}", value) else ""
    elif typ in ("51", "62", "63"):
        if app.find("finderFeed") is not None:
            out.update(kind="视频号", text=join(title, field(app, "finderFeed/desc"), field(app, "finderFeed/nickname")))
        elif typ == "62" and (app.find("pat") is not None or app.find("patinfo") is not None or
                              ("拍了拍" in title and not field(app, "url"))):
            out.update(kind="拍一拍", text=title or field(app, "pat/template") or field(app, "patinfo/template"))
    elif typ == "8":
        out["text"] = game(app) or title
    elif typ in ("2000", "2001", "2003"):
        out["text"] = join(title, field(app, "wcpayinfo/feedesc"), field(app, "wcpayinfo/pay_memo"),
                           field(app, "wcpayinfo/sendertitle"))
    elif typ == "6":
        out["text"] = title or field(app, "appattach/filename")
        ext = field(app, "appattach/fileext").lower()
        if ext in {"docx", "pptx", "xlsx", "odt", "ods", "odp", "epub", "txt", "csv", "pdf", "zip"}:
            out["extension"] = ext
    elif typ in ("1", "4", "5", "33", "36", "87") or (typ == "44" and app.find("weappinfo") is not None):
        if typ == "44":
            out["kind"] = "小程序"
        out["text"] = join(title, field(app, "des"), field(app, "sourcedisplayname"),
                           public_link(app) if typ == "5" else "")
    if out["kind"] == "未识别卡片":
        out["warnings"].append("unknown_card")


def project(row, expand=True, exclude_system=False):
    raw = row["message_type"]
    base = raw & 0xffffffff
    sub = (raw >> 32) & 0xffffffff
    body = row["content"] or ""
    sender = row["sender"]
    if sender and row["conversation"].endswith("@chatroom") and sender != row["conversation"]:
        for sep in (":\r\n", ":\n"):
            if body.startswith(sender + sep):
                body = body[len(sender + sep):]
                break
    out = dict(type=base, subtype=str(sub) if sub else "", kind=NAMES.get(base, "未识别消息"),
               text="", warnings=[])
    if base == 1:
        out.update(kind="文字", text=body)
    elif base in (10000, 10002) and not body.lstrip().startswith("<"):
        out["text"] = body
    elif base in (42, 47, 48, 49, 10000, 10002, 11000, 11001, 11002):
        budget = Budget()
        budget.remaining = MAX_ITEMS
        budget.exclude_system = exclude_system
        try:
            root = xml_root(body, budget, out["warnings"])
            if base in (49, 11001, 11002):
                app_card(root, out["subtype"], out, budget, expand)
            elif base == 48:
                out["text"] = location(root)
            elif base == 42:
                out["text"] = (root.get("nickname") or field(root, "nickname") or
                               next((c.get("nickname") for c in root.findall("card") if c.get("nickname")), ""))
            elif base in (47, 11000):
                out["text"] = game(root)
            else:
                out["text"] = system_text(root)
        except Rejected as exc:
            out["warnings"].append(str(exc))
    if out["kind"] == "未识别消息" or (not out["text"] and base in (1, 42, 48, 10000, 10002)):
        out["warnings"].append("unavailable")
    out["warnings"] = list(dict.fromkeys(out["warnings"]))
    return out


def descendants(items):
    for item in items:
        yield item
        yield from descendants(item.get("children", ()))


def search_text(record):
    parts = [record["kind"], record["text"]]
    for child in descendants(record.get("children", ())):
        parts.extend([child["kind"], child["text"]])
    return "\n".join(parts)
