"""Synthetic fixtures only. Never load real chat text into test fixtures."""
import html
import json
import unittest
from rich_messages import parse_message, safe_url, escaped_details, MAX_BYTES


def card(typ='5', body='<title>Example</title>'):
    return {'message_type': (int(typ) << 32) | 49,
            'content': '<msg><appmsg><type>' + typ + '</type>' + body + '</appmsg></msg>'}


class ParserTests(unittest.TestCase):
    def test_subtypes(self):
        for typ in ['4','5','6','19','33','36','51','57','62','63','2000','2001']:
            with self.subTest(typ=typ):
                p = parse_message(card(typ))
                self.assertEqual(p['type'], typ)
                self.assertEqual(p['status'], 'parsed')

    def test_finder(self):
        p = parse_message(card('51', '<title>当前微信版本不支持展示该内容，请升级至最新版本。</title><finderFeed><desc>Real description</desc><nickname>Author</nickname></finderFeed>'))
        self.assertEqual(p['title'], 'Real description')
        self.assertEqual(p['source'], 'Author')
        self.assertTrue(p['source_fallback'])
        self.assertIn('当前微信版本', p['fields']['original_title'])

    def test_finder_missing_not_invented(self):
        p = parse_message(card('63', '<title>当前微信版本不支持展示该内容，请升级至最新版本。</title><finderLive><nickname>Author</nickname></finderLive>'))
        self.assertEqual(p['title'], '')
        self.assertIn('semantic_title_missing', p['warnings'])

    def test_reference(self):
        inner = card('36', '<title>Nested app</title>')['content']
        p = parse_message(card('57', '<title>Reply</title><refermsg><type>49</type><displayname>A</displayname><content>' + html.escape(inner) + '</content></refermsg>'))
        self.assertEqual(p['reference']['parsed']['title'], 'Nested app')

    def test_records(self):
        nested = '<recordinfo><datalist><dataitem datatype="1"><datadesc>Nested text</datadesc></dataitem></datalist></recordinfo>'
        record = '<recordinfo><datalist><dataitem datatype="19"><sourcename>Sender</sourcename><recordxml>' + html.escape(nested) + '</recordxml></dataitem></datalist></recordinfo>'
        p = parse_message(card('19', '<title>Record</title><recorditem>' + html.escape(record) + '</recorditem>'))
        self.assertEqual(p['records'][0]['nested'][0]['description'], 'Nested text')

    def test_record_actual_xml_children_not_flattened(self):
        record = '<recordinfo><datalist><dataitem datatype="19"><recordxml><recordinfo><datalist><dataitem datatype="1"><datadesc>Child text</datadesc></dataitem></datalist></recordinfo></recordxml></dataitem></datalist></recordinfo>'
        p = parse_message(card('19', '<recorditem>' + html.escape(record) + '</recorditem>'))
        self.assertEqual(len(p['records']), 1)
        self.assertEqual(p['records'][0]['nested'][0]['description'], 'Child text')

    def test_record_xml_not_truncated(self):
        record = '<recordinfo><datalist>' + '<dataitem datatype="1"><datadesc>Test</datadesc></dataitem>' * 90 + '</datalist></recordinfo>'
        p = parse_message(card('19', '<title>Record</title><recorditem>' + html.escape(record) + '</recorditem>'))
        self.assertEqual(len(p['records']), 90)

    def test_file_payment_fields(self):
        p = parse_message(card('6', '<title>file.pdf</title><appattach><fileext>pdf</fileext><totallen>12</totallen><aeskey>DO_NOT_EXPOSE</aeskey></appattach>'))
        self.assertEqual(p['fields']['file_bytes'], '12')
        self.assertNotIn('DO_NOT_EXPOSE', json.dumps(p))
        p = parse_message(card('2000','<wcpayinfo><feedesc>￥1.00</feedesc><paysubtype>3</paysubtype></wcpayinfo>'))
        self.assertEqual(p['fields']['amount_text'], '￥1.00')
        self.assertIn('historical_payment_metadata_not_live_status', p['warnings'])

    def test_unknown(self):
        p = parse_message(card('999', '<title>Unusual</title><newfield>Preserved</newfield>'))
        self.assertEqual(p['status'], 'partial')
        self.assertTrue(any(f['value'] == 'Preserved' for f in p['details']))

    def test_dtd_entity(self):
        for declaration in ['<!DOCTYPE a [<!ENTITY x "evil">]>', '<!doctype a>', '<!ENTITY x SYSTEM "file:///etc/passwd">']:
            p = parse_message({'message_type':49, 'content':declaration + '<appmsg><title>&x;</title></appmsg>'})
            self.assertIn('dtd_or_entity_forbidden', p['warnings'])

    def test_billion_laughs(self):
        p = parse_message({'message_type':49, 'content':'<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol1 "&lol;&lol;">]><msg>&lol1;</msg>'})
        self.assertEqual(p['status'], 'unavailable')

    def test_oversize(self):
        p = parse_message(card('5', 'x' * (MAX_BYTES + 1)))
        self.assertIn('xml_size_limit', p['warnings'])

    def test_deep(self):
        p = parse_message(card('5', '<x>'*40 + 'x' + '</x>'*40))
        self.assertIn('xml_complexity_limit', p['warnings'])

    def test_node_limit(self):
        p = parse_message(card('5', '<x/>'*13000))
        self.assertIn('xml_complexity_limit', p['warnings'])

    def test_nested_limit(self):
        s = card('5')['content']
        for _ in range(8):
            s = card('57', '<title>reply</title><refermsg><content>' + html.escape(s) + '</content></refermsg>')['content']
        p = parse_message({'message_type':49,'content':s})
        warnings = []
        while p:
            warnings.extend(p['warnings'])
            p = (p.get('reference') or {}).get('parsed')
        self.assertIn('nested_limit', warnings)

    def test_url_policy(self):
        for bad in ['javascript:alert(1)','data:image/png;base64,abc','file:///etc/passwd','//evil.test/a','https://x.test\\@evil.test','https://u:p@x.test','https://x.test/\nfoo','http://[bad', 'https://x.test:99999/']:
            self.assertIsNone(safe_url(bad), bad)
        self.assertEqual(safe_url('https://example.invalid/a?q=1'), 'https://example.invalid/a?q=1')

    def test_xss_escape(self):
        p = parse_message(card('999', '<title><![CDATA[<img src=x onerror=alert(1)>]]></title>'))
        rendered = escaped_details(p)
        self.assertNotIn('<img', rendered)
        self.assertIn('&lt;img', rendered)

    def test_prefix_and_inner_declaration(self):
        r = card('19')
        r['content'] = 'sender:\n' + r['content'].replace('<msg>', '<msg><?xml version="1.0" encoding="UTF-8"?>')
        p = parse_message(r)
        self.assertEqual(p['title'], 'Example')
        self.assertIn('sender_prefix_skipped', p['warnings'])
        self.assertIn('xml_declaration_normalized', p['warnings'])

    def test_malformed(self):
        p = parse_message(card('5', '<title>'))
        self.assertIn('malformed_xml', p['warnings'])

    def test_no_fabrication(self):
        p = parse_message(card('51', '<title>当前微信版本不支持展示该内容，请升级至最新版本。</title>'))
        self.assertEqual(p['status'], 'partial')
        self.assertEqual(p['title'], '')

    def test_local_media_exact(self):
        assets = [{'sha256':'a'*64,'format':'png','displayable':1,'role':'thumbnail'}, {'sha256':'../etc/passwd','format':'png','displayable':1}]
        p = parse_message(card(), assets)
        self.assertEqual(len(p['local_thumbnails']), 1)
        self.assertEqual(p['local_thumbnails'][0]['url'], '/media/' + 'a'*64)

    def test_raw_metadata_only(self):
        r = card()
        r['raw_json'] = json.dumps({'message_content':{'encoding':'base64','data':'KLUv/Q=='}, 'packed_info_data':{'encoding':'base64','data':'!!!!'}})
        p = parse_message(r)
        self.assertTrue(p['raw_diagnostics']['fields']['message_content']['zstd_magic'])
        self.assertTrue(p['raw_diagnostics']['fields']['packed_info_data']['invalid_base64'])
        self.assertNotIn('KLUv/Q==', json.dumps(p))

    def test_details_cap(self):
        p = parse_message(card('999', '<field>' + 'x'*5000 + '</field>' + '<z>data</z>'*300))
        self.assertLessEqual(len(p['details']),200)
        self.assertLessEqual(max(len(x['value']) for x in p['details']),2000)
        self.assertIn('details_truncated',p['warnings'])

    def test_non_card(self):
        self.assertIsNone(parse_message({'message_type':1,'content':'Plain text'}))

if __name__ == '__main__':
    unittest.main(verbosity=2)
