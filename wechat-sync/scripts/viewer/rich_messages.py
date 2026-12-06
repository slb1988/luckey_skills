"""Pure offline WeChat card parser. No files, network, secrets, or DB access.
All strings are untrusted plain text. Use textContent or html.escape, never innerHTML.
Only caller-supplied, already mapped media hashes become local image references.
"""
import base64
import html
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

FALLBACK = '当前微信版本不支持展示该内容，请升级至最新版本。'
MAX_BYTES = 1024 * 1024
MAX_DEPTH = 32
MAX_NODES = 12000
MAX_NESTED = 6
MAX_TEXT = 16000
LABELS = {'4': '视频分享', '5': '链接', '6': '文件', '19': '合并转发',
          '33': '小程序', '36': '小程序', '51': '视频号', '57': '引用回复',
          '62': '拍一拍', '63': '视频号直播', '2000': '转账', '2001': '红包'}
# Do not export encryption/authentication/opaque packed data in expandable details.
PRIVATE = re.compile(r'key|token|password|secret|nonce|ticket|encrypt|cookie|auth|attachid|paymsgid|transferid|transcationid', re.I)
URL_TAG = re.compile(r'url$|^link$|^avatar$', re.I)

class Rejected(ValueError):
    pass

class Budget:
    def __init__(self):
        self.bytes = 0
        self.nodes = 0
        self.detail_fields = 0
        self.detail_chars = 0


def safe_url(value):
    """Metadata only; caller must NOT auto-fetch or render remote images."""
    if not isinstance(value, str) or len(value) > 4096 or re.search(r'[\x00-\x20\x7f\\]', value):
        return None
    try:
        u = urlsplit(value)
        if u.scheme.lower() not in ('https', 'http') or not u.hostname or u.username or u.password:
            return None
        _ = u.port
        return value
    except ValueError:
        return None


def text(node, path):
    if node is None:
        return ''
    n = node.find(path)
    # XML-bearing values must reach the nested parser intact (bounded by XML input).
    cap = MAX_BYTES if path in ('content', 'recordxml', 'recorditem') else MAX_TEXT
    return (n.text or '').strip()[:cap] if n is not None else ''


def xml_root(value, budget, warnings):
    if not isinstance(value, str):
        raise Rejected('not_text')
    size = len(value.encode('utf-8'))
    budget.bytes += size
    if size > MAX_BYTES or budget.bytes > 3 * MAX_BYTES:
        raise Rejected('xml_size_limit')
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', value, re.I):
        raise Rejected('dtd_or_entity_forbidden')
    # Chat sender prefix is not XML. Record normalization, never alter stored content.
    pos = value.find('<')
    if pos < 0:
        raise Rejected('not_xml')
    if value[:pos].strip():
        warnings.append('sender_prefix_skipped')
    value = value[pos:]
    # One observed export places a declaration immediately inside <msg>.
    # XML declarations are metadata, not entity definitions; remove only this grammar.
    normalized = re.sub(r'<\?xml\s+version\s*=\s*[\"\']1\.[01][\"\'][^?<>]*\?>', '', value)
    if normalized != value:
        warnings.append('xml_declaration_normalized')
    parser = ET.XMLPullParser(events=('start', 'end'))
    depth = 0
    root = None
    try:
        for start in range(0, len(normalized), 4096):
            parser.feed(normalized[start:start + 4096])
            for event, node in parser.read_events():
                if event == 'start':
                    depth += 1
                    budget.nodes += 1
                    if root is None:
                        root = node
                    if depth > MAX_DEPTH or budget.nodes > MAX_NODES:
                        raise Rejected('xml_complexity_limit')
                else:
                    depth -= 1
        parser.close()
    except (ET.ParseError, ValueError) as e:
        if isinstance(e, Rejected):
            raise
        raise Rejected('malformed_xml') from None
    if root is None:
        raise Rejected('empty_xml')
    return root


def details(root, budget):
    """Bounded safe scalar details; no raw XML/blob or active markup."""
    result = []
    def walk(node, path):
        if budget.detail_fields >= 200 or budget.detail_chars >= 32000:
            return
        tag = str(node.tag)
        p = path + '/' + tag
        if PRIVATE.search(tag):
            return
        for key, value in node.attrib.items():
            if not PRIVATE.search(key):
                add(p + '/@' + key, value)
        if not len(node) and node.text and node.text.strip():
            v = node.text.strip()
            if tag.lower() in ('recorditem', 'recordxml', 'content') and '<' in v:
                add(p, '[嵌套 XML；请查看结构化记录/引用，未当作 HTML 执行]')
            elif URL_TAG.search(tag):
                add(p, safe_url(v) or '[非 HTTP(S) 地址或地址格式受限]')
            else:
                add(p, v)
        for child in node:
            walk(child, p)
    def add(path, value):
        if budget.detail_fields >= 200 or budget.detail_chars >= 32000:
            return
        value = str(value)[:2000]
        budget.detail_fields += 1
        budget.detail_chars += len(value)
        result.append({'path': path[:300], 'value': value})
    walk(root, '')
    return result


def _parse_xml(value, budget, level=0):
    out = {'status': 'partial', 'type': None, 'label': '未支持的结构化消息',
           'title': '', 'description': '', 'source': '', 'fields': {},
           'reference': None, 'records': [], 'details': [], 'warnings': [],
           'remote_links': [], 'local_thumbnails': [], 'source_fallback': False}
    if level > MAX_NESTED:
        out['warnings'].append('nested_limit')
        return out
    try:
        root = xml_root(value, budget, out['warnings'])
    except Rejected as e:
        out['status'] = 'unavailable'
        out['warnings'].append(str(e))
        return out
    app = root if root.tag == 'appmsg' else root.find('.//appmsg')
    if app is None:
        app = root
    typ = text(app, 'type')
    out['type'] = typ
    out['label'] = LABELS.get(typ, '未支持的结构化消息')
    title = text(app, 'title')
    out['source_fallback'] = '当前微信版本不支持展示该内容' in title
    # Preserve fallback verbatim as a field, but prefer actual semantic fields in header.
    out['fields']['original_title'] = title
    out['title'] = '' if out['source_fallback'] else title
    out['description'] = text(app, 'des')
    out['source'] = text(app, 'sourcedisplayname') or text(root, 'appinfo/appname')
    mapping = {'file_extension': 'appattach/fileext', 'file_bytes': 'appattach/totallen',
               'miniapp_id': 'weappinfo/appid', 'miniapp_username': 'weappinfo/username',
               'miniapp_page': 'weappinfo/pagepath', 'miniapp_version': 'weappinfo/version',
               'amount_text': 'wcpayinfo/feedesc', 'payment_memo': 'wcpayinfo/pay_memo',
               'payment_subtype': 'wcpayinfo/paysubtype',
               'redpacket_sender_title': 'wcpayinfo/sendertitle',
               'redpacket_receiver_title': 'wcpayinfo/receivertitle',
               'pat_template': 'patinfo/template'}
    for key, path in mapping.items():
        val = text(app, path)
        if val:
            out['fields'][key] = val
    if typ in ('51', '63'):
        path = 'finderFeed' if typ == '51' else 'finderLive'
        finder = app.find(path)
        out['title'] = text(finder, 'desc') or out['title']
        out['source'] = text(finder, 'nickname') or out['source']
        for key in ('mediaCount', 'liveStatus', 'feedType'):
            if text(finder, key):
                out['fields'][key] = text(finder, key)
        out['warnings'].append('remote_media_not_fetched')
    if typ in ('33', '36'):
        out['warnings'].append('miniapp_metadata_only_not_offline_executable')
    if typ in ('2000', '2001'):
        out['warnings'].append('historical_payment_metadata_not_live_status')
    ref = app.find('refermsg')
    if ref is not None:
        content = text(ref, 'content')
        out['reference'] = {'type': text(ref, 'type'), 'sender': text(ref, 'displayname'),
                            'content': content, 'parsed': None}
        if '<' in content:
            out['reference']['parsed'] = _parse_xml(content, budget, level + 1)
    for container in app.iter('recorditem'):
        if container.text and container.text.strip():
            out['records'].extend(_record(container.text, budget, level + 1))
        elif len(container):
            out['records'].extend(_record(ET.tostring(container, encoding='unicode'), budget, level + 1))
    seen = set()
    for node in app.iter():
        if URL_TAG.search(str(node.tag)) and node.text:
            u = safe_url(node.text.strip())
            if u and u not in seen and len(seen) < 30:
                seen.add(u)
                out['remote_links'].append({'field': str(node.tag), 'url': u})
    out['details'] = details(app, budget)
    if budget.detail_fields >= 200 or budget.detail_chars >= 32000:
        out['warnings'].append('details_truncated')
    if not out['title']:
        out['warnings'].append('semantic_title_missing')
    meaningful = bool(out['title'] or out['description'] or out['source'] or out['records'] or out['reference'])
    out['status'] = 'parsed' if typ in LABELS and meaningful else 'partial'
    return out


def _record(value, budget, level):
    if level > MAX_NESTED:
        return [{'status': 'partial', 'warnings': ['nested_limit']}]
    warnings = []
    try:
        root = xml_root(value, budget, warnings)
    except Rejected as e:
        return [{'status': 'unavailable', 'warnings': [str(e)]}]
    records = []
    def top_items(node):
        # Stop at each dataitem: descendant records belong under that item,
        # not flattened into the parent forwarding list.
        if node.tag == 'dataitem':
            yield node
        else:
            for child in node:
                yield from top_items(child)
    for item in top_items(root):
        if len(records) >= 100:
            records.append({'status': 'partial', 'warnings': ['record_count_limit']})
            break
        record = {'type': item.get('datatype', ''),
                  'title': text(item, 'datatitle') or text(item, 'weburlitem/title'),
                  'description': text(item, 'datadesc') or text(item, 'weburlitem/desc'),
                  'sender': text(item, 'sourcename'),
                  'time': text(item, 'sourcetime'), 'nested': [], 'warnings': list(warnings),
                  'reference': None}
        for key in ('datafmt', 'datasize', 'duration'):
            if text(item, key):
                record[key] = text(item, key)
        for path in ('recordxml', 'recorditem'):
            node = item.find(path)
            child = (ET.tostring(node, encoding='unicode') if node is not None and len(node)
                     else text(item, path))
            if child:
                record['nested'].extend(_record(child, budget, level + 1))
        ref = item.find('refermsgitem')
        if ref is not None:
            content = text(ref, 'content')
            record['reference'] = {'sender': text(ref, 'displayname'), 'content': content,
                                   'parsed': _parse_xml(content, budget, level + 1) if '<' in content else None}
        record['details'] = details(item, budget)
        records.append(record)
    return records


def parse_message(row, media=()):
    """row needs content/message_type; raw_json optional. Never mutate caller data."""
    kind = int(row.get('message_type', 0)) & 0xffffffff
    content = row.get('content') or ''
    if kind != 49:
        return None
    out = _parse_xml(content, Budget())
    out['kind'] = kind
    out['encoded_subtype'] = str(int(row.get('message_type', 0)) >> 32)
    # Only exact media references provided by the existing relational mapping.
    for asset in list(media)[:50]:
        sha = asset.get('sha256', '')
        if (re.fullmatch(r'[a-f0-9]{64}', sha) and asset.get('displayable')
                and asset.get('format') in ('jpeg', 'png', 'gif', 'webp')):
            out['local_thumbnails'].append({'sha256': sha, 'role': asset.get('role', ''),
                                             'url': '/media/' + sha})
    out['raw_diagnostics'] = raw_diagnostics(row.get('raw_json'))
    return out


def raw_diagnostics(raw):
    """Non-body diagnostics only. Compressed/encrypted blobs are not interpreted."""
    if not raw:
        return {'status': 'absent'}
    if not isinstance(raw, str) or len(raw) > 4 * MAX_BYTES:
        return {'status': 'size_or_type_limit'}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return {'status': 'invalid_json'}
    if not isinstance(data, dict):
        return {'status': 'not_object'}
    out = {'status': 'metadata_only', 'fields': {}}
    for key in ('message_content', 'compress_content', 'packed_info_data', 'source'):
        v = data.get(key)
        info = {'type': type(v).__name__}
        if isinstance(v, dict) and v.get('encoding') == 'base64':
            info['encoding'] = 'base64'
            encoded = v.get('data')
            if isinstance(encoded, str) and len(encoded) <= 2 * MAX_BYTES:
                try:
                    b = base64.b64decode(encoded, validate=True)
                    info['bytes'] = len(b)
                    info['zstd_magic'] = b.startswith(b'\x28\xb5\x2f\xfd')
                except ValueError:
                    info['invalid_base64'] = True
        elif isinstance(v, str):
            info['length'] = len(v)
        out['fields'][key] = info
    return out


def escaped_details(parsed):
    """Optional static debug renderer: values escaped even when markup-like."""
    return '<dl>' + ''.join('<dt>' + html.escape(f['path'], quote=True) + '</dt><dd>' +
                           html.escape(f['value'], quote=True) + '</dd>'
                           for f in parsed.get('details', [])) + '</dl>'
