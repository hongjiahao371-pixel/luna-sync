# -*- coding: utf-8 -*-
"""剪辑工作台的字体（2026-12-12）：服务端接入和界面约定。

用户反馈「加了花字选了字体，有些字没用上」。根因：引擎只认装在系统字体目录里的字体和它内嵌的字体，名字一字不差才生效；
填了别的名字它不报错，直接拿它最先登记的那个字面来画——哪一款取决于 fonts.conf 和字体的扫描顺序。修法分三层，这里各钉一遍：
  服务端：发给引擎之前把 fontFamily 换成实际可用的族名（_eng）；打开工程时把存着没用字体名的文字片段修好；
  接口：  字体清单、缺字检查、样张三个接口；
  界面：  字体从手填改成下拉（只列实际有的），下面跟样张和缺字提示，字重只列这个字体有的档。
LUNA_TEST_TEMPLATE / LUNA_TEST_FONTS：换一份模板 / 字体目录来跑（做反向对照用）。
"""
import copy
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO, 'app')
BUNDLED = os.environ.get('LUNA_TEST_FONTS') or os.path.join(REPO, 'fonts')
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')
if APP_DIR not in sys.path or os.path.join(REPO, 'tests') not in sys.path:
    sys.path[:0] = [APP_DIR, os.path.join(REPO, 'tests')]
import font_catalog as fc  # noqa: E402
from test_editor import FakeEngine, _clip, _doc, _load_web_app  # noqa: E402
from test_font_catalog import HAN, _font, _ttc, _write  # noqa: E402


def _catalog():
    return fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()


class FontHookTests(unittest.TestCase):
    """服务端：发给引擎的文字样式里，字体名换成这台机器上实际有的"""

    def setUp(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        self.wa = _load_web_app()
        self._saved = fc._state['catalog']
        self.cat = fc._state['catalog'] = _catalog()
        self.eng = FakeEngine(_doc([]))

    def tearDown(self):
        fc._state['catalog'] = self._saved

    def sent(self):
        return [a for _n, a in self.eng.calls]

    def test_text_commands_are_rewritten_before_they_reach_the_engine(self):
        self.wa._eng(self.eng, 'edit_apply', {'path': '/p', 'command': {
            'op': 'addTextClip', 'style': {'content': '生日快乐', 'fontFamily': '楷体'}}})
        self.assertEqual(self.sent()[0]['command']['style']['fontFamily'], 'LXGW WenKai')
        self.wa._eng(self.eng, 'captions_add', {'path': '/p', 'captions': [{'start': 0, 'end': 1, 'text': '你好'}],
                                                'style': dict(self.wa.CAPTION_STYLE, fontFamily='NoSuchFont')})
        self.assertNotIn('fontFamily', self.sent()[1]['style'])        # 什么都不像：去掉，让引擎用它自己的默认字体

    def test_installed_names_and_other_tools_are_not_touched(self):
        args = {'path': '/p', 'command': {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {'fontFamily': '得意黑'}}}}
        self.wa._eng(self.eng, 'edit_apply', args)
        self.assertEqual(self.sent()[0], args)
        probe = {'path': '/p', 'fontFamily': '楷体'}
        self.wa._eng(self.eng, 'project_get', probe)
        self.assertEqual(self.sent()[1], probe)

    def test_a_failed_lookup_never_blocks_the_command(self):
        orig = self.cat.resolve
        self.cat.resolve = lambda _raw: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            args = {'command': {'op': 'addTextClip', 'style': {'fontFamily': '楷体'}}}
            self.wa._eng(self.eng, 'edit_apply', args)
            self.assertEqual(self.sent()[0], args)                     # 查不了就原样发出去
        finally:
            self.cat.resolve = orig


class FontRepairTests(unittest.TestCase):
    """服务端：打开工程时，把存着这台机器上没有的字体名的文字片段换成可用的字体"""

    def setUp(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        self.wa = _load_web_app()
        self._saved = fc._state['catalog']
        self.cat = fc._state['catalog'] = _catalog()

    def tearDown(self):
        fc._state['catalog'] = self._saved

    def _text(self, cid, family, content='标题'):
        c = _clip(cid, 'text', 0, 3)
        c['text'] = {'content': content, 'fontFamily': family, 'fontSize': 0.08, 'fontWeight': 700, 'color': '#ffffff'}
        return c

    def test_a_missing_font_name_is_replaced_with_the_full_text_style_kept(self):
        doc = _doc([self._text('c1', 'KaiTi', '老街漫步'), _clip('v1', 'video', 0, 5)])
        eng = FakeEngine(doc)
        fixes = self.wa._edit_fonts_repair(eng, '/p/proj', doc)
        self.assertEqual(fixes, [{'from': 'KaiTi', 'to': '霞鹜文楷（楷体）'}])
        name, args = eng.calls[0]
        self.assertEqual(name, 'edit_apply')
        # patch.text 是整体替换：原来这个片段的全部文字样式原样带着，只换字体名
        self.assertEqual(args, {'path': '/p/proj', 'command': {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {
            'content': '老街漫步', 'fontFamily': 'LXGW WenKai', 'fontSize': 0.08, 'fontWeight': 700, 'color': '#ffffff'}}}})
        self.assertEqual(doc['project']['timelines'][0]['clips'][0]['text']['fontFamily'], 'LXGW WenKai')   # 调用方手里的文档同步改了

    def test_several_clips_go_in_one_batch(self):
        doc = _doc([self._text('c1', '楷体'), self._text('c2', 'lxgw wenkai'), self._text('c3', '霞鹜文楷')])
        eng = FakeEngine(doc)
        fixes = self.wa._edit_fonts_repair(eng, '/p/proj')
        self.assertEqual([f['from'] for f in fixes], ['楷体', 'lxgw wenkai'])
        self.assertEqual([n for n, _a in eng.calls], ['project_get', 'edit_apply'])       # 先读一份工程文档，再一批改掉
        _name, args = eng.calls[1]
        self.assertEqual([c['clipId'] for c in args['command']['commands']], ['c1', 'c2'])

    def test_clips_with_installed_or_default_fonts_are_left_alone(self):
        doc = _doc([self._text('c1', 'LXGW WenKai'), self._text('c2', ''), self._text('c3', None), self._text('c4', '得意黑'),
                    _clip('v1', 'video', 0, 5)])
        eng = FakeEngine(doc)
        self.assertEqual(self.wa._edit_fonts_repair(eng, '/p/proj'), [])
        self.assertEqual([n for n, _a in eng.calls], ['project_get'])                     # 只读了文档，没发修改

    def test_a_name_that_matches_nothing_goes_back_to_the_engines_default_font(self):
        tmp = tempfile.mkdtemp(prefix='luna-fontdef-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        _write(tmp, 'Hanken.ttf', _font(family=fc.ENGINE_DEFAULT))
        fc._state['catalog'] = fc.Catalog(font_dirs=[tmp]).build()
        doc = _doc([self._text('c1', 'NoSuchFont', 'abc')])
        eng = FakeEngine(doc)
        fixes = self.wa._edit_fonts_repair(eng, '/p/proj')
        self.assertEqual(fixes, [{'from': 'NoSuchFont', 'to': fc.ENGINE_DEFAULT}])
        _name, args = [c for c in eng.calls if c[0] == 'edit_apply'][0]
        self.assertEqual(args['command']['patch']['text']['fontFamily'], fc.ENGINE_DEFAULT)

    def test_an_engine_refusal_does_not_break_opening_the_project(self):
        doc = _doc([self._text('c1', 'KaiTi')])
        eng = FakeEngine(doc)
        eng.refuse = {'edit_apply'}
        self.assertEqual(self.wa._edit_fonts_repair(eng, '/p/proj'), [])

    def _hanken(self, default=None):
        """清单里只有引擎默认的字体（可以再告诉清单：引擎存进去的默认名字是别的）"""
        tmp = tempfile.mkdtemp(prefix='luna-fontown-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        _write(tmp, 'Hanken.ttf', _font(family=fc.ENGINE_DEFAULT))
        _write(tmp, 'Inter.ttf', _font(family='Inter'))
        cat = fc._state['catalog'] = fc.Catalog(font_dirs=[tmp]).build()
        if default:
            cat.set_default(default[0], default[1])
        return cat

    def test_a_title_added_with_the_default_font_shows_as_default_in_the_panel(self):
        """选「默认」加的标题，引擎会把它默认字体的名字存进工程。面板里照着显示的话，下拉里就成了
        「Hanken Grotesk（英文）」、中文标题还挂着一条「只有英文和数字」的黄字——用户并没选过这个字体"""
        self._hanken()
        doc = _doc([self._text('c1', fc.ENGINE_DEFAULT, '生日快乐'), self._text('c2', 'Helvetica Neue'),
                    self._text('c3', 'Inter'), _clip('v1', 'video', 0, 5)])
        eng = FakeEngine(doc)
        self.assertEqual(self.wa._edit_fonts_repair(eng, '/p/proj', doc), [])         # 不用改：引擎画的就是默认字体
        clips = {c['id']: c for c in self.wa._edit_view(eng, '/p/proj', doc=doc)['clips']}
        self.assertEqual((clips['c1']['text']['fontFamily'], clips['c1']['text']['content']), ('', '生日快乐'))
        self.assertEqual(clips['c2']['text']['fontFamily'], fc.ENGINE_DEFAULT)        # 引擎停用的名字：它画成内嵌的 Hanken Grotesk
        self.assertEqual(clips['c3']['text']['fontFamily'], 'Inter')
        self.assertEqual(doc['project']['timelines'][0]['clips'][0]['text']['fontFamily'], fc.ENGINE_DEFAULT)   # 文档本身不动

    def test_an_older_engine_still_gets_its_default_font_right(self):
        """0.2.8 存的是 "Cabinet Grotesk"：问到之后知道它就是「默认」，不改、也不提示没装"""
        self._hanken(('"Cabinet Grotesk"', '0.2.8'))
        doc = _doc([self._text('c1', '"Cabinet Grotesk"', 'Hello')])
        eng = FakeEngine(doc)
        self.assertEqual(self.wa._edit_fonts_repair(eng, '/p/proj', doc), [])
        self.assertEqual(self.wa._edit_view(eng, '/p/proj', doc=doc)['clips'][0]['text']['fontFamily'], '')
        self.assertEqual(eng.calls, [])

    def test_without_a_catalog_nothing_is_touched(self):
        fc._state['catalog'] = fc.Catalog(font_dirs=[], engine_binary='').build()
        doc = _doc([self._text('c1', 'KaiTi')])
        eng = FakeEngine(doc)
        self.assertEqual(self.wa._edit_fonts_repair(eng, '/p/proj'), [])
        self.assertEqual(eng.calls, [])


class FontApiTests(unittest.TestCase):
    """接口：字体清单、缺字检查、样张；打开工程后的提示数据"""

    def setUp(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        if importlib.util.find_spec('flask') is None:
            self.skipTest('Flask is not installed in this Python environment')
        wa = self.wa = _load_web_app()
        self._saved_cat = fc._state['catalog']
        fc._state['catalog'] = _catalog()
        self._saved = {k: copy.deepcopy(v) for k, v in wa.EDIT_SESSION.items() if k != 'lock'}
        self._orig = {name: getattr(wa, name) for name in ('_edit_spawn', '_concat_engine_binary')}
        wa.EDIT_SESSION.update({'engine': None, 'project': '', 'rev': 0, 'error': ''})
        self._saved_pw = wa.SETTINGS.get('web_password')
        wa.SETTINGS['web_password'] = wa.hash_password('font-pass')
        with wa.lk:
            self._saved_privacy = wa.ST.get('privacy_version')
            wa.ST['privacy_version'] = wa.PRIVACY_VERSION
        self.client = wa.app.test_client()

    def tearDown(self):
        wa = self.wa
        if isinstance(wa.EDIT_SESSION['engine'], FakeEngine):
            wa.EDIT_SESSION['engine'] = None
        wa.EDIT_SESSION.update(self._saved)
        if self._saved_pw is None:
            wa.SETTINGS.pop('web_password', None)
        else:
            wa.SETTINGS['web_password'] = self._saved_pw
        with wa.lk:
            wa.ST['privacy_version'] = self._saved_privacy
        for name, value in self._orig.items():
            setattr(wa, name, value)
        fc._state['catalog'] = self._saved_cat

    def _login(self):
        self.assertEqual(self.client.post('/api/auth/login', json={'password': 'font-pass'}).status_code, 200)

    def test_the_font_endpoints_need_login(self):
        for path in ('/api/editor/fonts', '/api/editor/fonts/check?family=x', '/api/editor/fonts/sample?family=x'):
            self.assertEqual(self.client.get(path).status_code, 401, path)

    def test_the_list_contains_the_bundled_fonts_with_their_groups(self):
        self._login()
        data = self.client.get('/api/editor/fonts').get_json()
        self.assertTrue(data['ok'] and data['ready'])
        got = {f['family']: f for f in data['families']}
        for family in ('LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL KuaiLe', '站酷小薇体',
                       'ZCOOL QingKe HuangYou', 'Long Cang', 'Zhi Mang Xing', 'Noto Color Emoji'):
            self.assertIn(family, got, family)
        self.assertEqual((got['站酷小薇体']['en'], got['站酷小薇体']['label']), ('ZCOOL XiaoWei', '站酷小薇体'))   # 英文界面显示英文名
        self.assertEqual((got['LXGW WenKai']['group'], got['LXGW WenKai']['weights'], got['LXGW WenKai']['label']), ('zh', [400, 500], '霞鹜文楷（楷体）'))
        self.assertEqual((got['Noto Color Emoji']['group'], got['Noto Color Emoji']['emoji']), ('emoji', True))
        self.assertEqual([g['id'] for g in data['groups']], ['zh', 'emoji', 'display', 'mono', 'other'])
        # 中文一组里常用的排前面
        self.assertEqual([f['family'] for f in data['families'] if f['group'] == 'zh'][:3],
                         ['LXGW WenKai', 'Smiley Sans', 'ZCOOL QingKe HuangYou'])
        # 「默认」那一项的文字由服务端给（默认的西文字体、它缺的汉字借给谁，各台机器不一样）；
        # 这份清单里没指引擎、没有它的默认字体：只说「默认」
        self.assertEqual(data['default_label'], {'zh': '默认', 'en': 'Default'})
        self.assertEqual(data['default'], '')

    def test_check_tells_which_characters_the_font_cannot_draw(self):
        self._login()
        d = self.client.get('/api/editor/fonts/check?family=得意黑&text=' + '生日快乐龘靐').get_json()
        self.assertEqual((d['ok'], d['family'], d['missing'], d['missing_total']), (True, 'Smiley Sans', ['龘', '靐'], 2))
        d = self.client.get('/api/editor/fonts/check?family=楷体&text=' + '生日快乐').get_json()
        self.assertEqual((d['status'], d['family'], d['missing']), ('alias', 'LXGW WenKai', []))
        d = self.client.get('/api/editor/fonts/check?family=NoSuchFont&text=' + '生日快乐').get_json()
        # 引擎不认识的名字拿兜底的字体画（是谁照清单的登记顺序算）：提示里说清楚是哪个
        self.assertEqual((d['status'], d['family']), ('unknown', fc._state['catalog'].fallback_family().family))
        # 哪个字体都没有的字单列出来：不能说成「别的字体会画」——引擎画的是缺字框
        d = self.client.get('/api/editor/fonts/check?family=' + '得意黑' + '&text=\U0010ffff').get_json()
        self.assertEqual((d['missing'], d['lent'], d['undrawable'], d['fallback']), (['\U0010ffff'], [], ['\U0010ffff'], ''))
        self.assertIn('undrawable_total', d)

    def test_check_and_sample_take_the_weight_and_the_slant_into_account(self):
        """缺的字由哪个字体画跟字重、斜体有关：接口把这两个参数传下去"""
        self._login()
        for query in ('&italic=1', '&italic=true', ''):                                   # 样张接口也收斜体参数
            resp = self.client.get('/api/editor/fonts/sample?family=霞鹜文楷&weight=700&text=生日' + query)
            self.assertEqual((resp.status_code, resp.mimetype), (200, 'image/png'), query)
        with tempfile.TemporaryDirectory() as d:
            _write(d, 'noto.ttf', _font(family='Noto Sans CJK SC', ranges=((0x4E04, 0x4E05),)))          # U+4E04 思源黑体、得意黑都有
            _write(d, 'smiley.ttf', _font(family='Smiley Sans', sub='Oblique', italic=True, angle=-0x80000, ranges=((0x4E04, 0x4E05),)))
            _write(d, 'mashan.ttf', _font(family='Ma Shan Zheng', ranges=((0x4E00, 0x4E02),)))
            cat = fc.Catalog(font_dirs=[d], engine_binary='').build()
            cat.cache_dir = os.path.join(d, 'cache')
            saved = fc._state['catalog']
            fc._state['catalog'] = cat
            try:
                base = '/api/editor/fonts/check?family=Ma%20Shan%20Zheng&text=' + '丅'
                d = self.client.get(base + '&weight=700').get_json()
                self.assertEqual((d['fallback'], d['fallback_family'], d['missing']), ('思源黑体', 'Noto Sans CJK SC', ['丅']))
                d = self.client.get(base + '&weight=700&italic=1').get_json()          # 斜体：带倾斜的得意黑先借
                self.assertEqual((d['fallback'], d['fallback_family']), ('得意黑', 'Smiley Sans'))
                self.assertEqual(self.client.get(base).get_json()['fallback'], '思源黑体')
                self.assertEqual(self.client.get(base + '&weight=abc').get_json()['fallback'], '思源黑体')
            finally:
                fc._state['catalog'] = saved

    def test_sample_is_a_png_and_is_cached_privately(self):
        try:
            import PIL  # noqa: F401
        except Exception:
            self.skipTest('Pillow is not installed')
        self._login()
        resp = self.client.get('/api/editor/fonts/sample?family=' + '霞鹜文楷' + '&weight=700&text=' + '生日快乐 Happy')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, 'image/png')
        self.assertTrue(resp.data.startswith(b'\x89PNG'))
        self.assertIn('private', resp.headers['Cache-Control'])

    def test_check_separates_the_marks_that_show_as_boxes(self):
        """所选字体里没有的组合符号：引擎不去借，画成缺字框。接口把它们单列出来（前面垫虚线圆），别的字照常说会由谁来画"""
        self._login()
        resp = self.client.get('/api/editor/fonts/check?family=' + urllib.parse.quote('龙藏手写体') + '&text=' + urllib.parse.quote('A\u0304生龘'))
        d = resp.get_json()
        self.assertEqual((d['missing'], d['boxes'], d['lent'], d['lent_total']), (['\u0304', '龘'], ['\u25cc\u0304'], ['龘'], 1))   # 「生」它自己有
        self.assertTrue(d['fallback'] and d['fallback_family'])                       # 「龘」由哪个字体画照实说

    def test_sample_of_text_nobody_can_draw_is_404(self):
        self._login()
        resp = self.client.get('/api/editor/fonts/sample?family=Long Cang&text=' + '\U0010FFFF')
        self.assertEqual(resp.status_code, 404)
        resp = self.client.get('/api/editor/fonts/sample?family=Long Cang&text=' + '龘靐')    # 全是借霞鹜文楷来画的：照样出样张
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data.startswith(b'\x89PNG'))

    def test_opening_a_project_reports_the_fonts_it_fixed(self):
        self._login()
        wa = self.wa
        proj = os.path.join(wa.EDITOR_ROOT, 'projects', 'font-fix')
        os.makedirs(proj, exist_ok=True)
        c = _clip('c1', 'text', 0, 3)
        c['text'] = {'content': '老街漫步', 'fontFamily': 'KaiTi', 'fontSize': 0.06, 'fontWeight': 600}
        doc = _doc([c])
        with open(os.path.join(proj, 'concat.json'), 'w') as f:
            json.dump(doc['project'], f)
        made = []

        def spawn():
            made.append(FakeEngine(doc))
            return made[-1]
        wa._edit_spawn = spawn
        wa._concat_engine_binary = lambda: '/usr/bin/true'
        data = self.client.post('/api/editor/session', json={'action': 'open', 'name': 'font-fix'}).get_json()
        self.assertTrue(data['ok'], data)
        self.assertEqual(data['font_fixes'], [{'from': 'KaiTi', 'to': '霞鹜文楷（楷体）'}])
        # 引擎收到的是带着原有样式的整体替换，并且修完才保存
        applied = [a for n, a in made[0].calls if n == 'edit_apply']
        self.assertEqual(applied, [{'path': proj, 'command': {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {
            'content': '老街漫步', 'fontFamily': 'LXGW WenKai', 'fontSize': 0.06, 'fontWeight': 600}}}}])
        names = [n for n, _a in made[0].calls]
        self.assertLess(names.index('edit_apply'), names.index('project_save'))

    def test_a_project_with_installed_fonts_reports_nothing(self):
        self._login()
        wa = self.wa
        proj = os.path.join(wa.EDITOR_ROOT, 'projects', 'font-ok')
        os.makedirs(proj, exist_ok=True)
        c = _clip('c1', 'text', 0, 3)
        c['text'] = {'content': '标题', 'fontFamily': '得意黑', 'fontSize': 0.06}
        doc = _doc([c])
        with open(os.path.join(proj, 'concat.json'), 'w') as f:
            json.dump(doc['project'], f)
        made = []

        def spawn():
            made.append(FakeEngine(doc))
            return made[-1]
        wa._edit_spawn = spawn
        wa._concat_engine_binary = lambda: '/usr/bin/true'
        data = self.client.post('/api/editor/session', json={'action': 'open', 'name': 'font-ok'}).get_json()
        self.assertEqual(data.get('font_fixes'), [])
        self.assertEqual([n for n, _a in made[0].calls if n == 'edit_apply'], [])


# ---------------------------------------------------------------- 界面约定

def _html():
    with open(TEMPLATE, encoding='utf-8') as f:
        return f.read()


def _script():
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', _html()).group(1)


class FontPanelMarkupTests(unittest.TestCase):

    def test_the_font_is_a_dropdown_with_sample_and_note_below_it(self):
        html, script = _html(), _script()
        self.assertIn('<select id="edFontFamily">', html)
        self.assertNotIn('<input id="edFontFamily"', html)          # 手填的名字引擎多半不认，改成只列实际有的
        self.assertIn('<option value="">默认（思源黑体 / Hanken Grotesk）</option></select>', html)
        # 排版面板要在矮窗口（1366×768、1280×800）下整块放得下：斜体并到字体行（1280 宽以下不再折成两行）、文字框一行高、
        # 控件和行距收紧、矮窗口下时间轴轨道矮一点。2026-12-13 巡检：内容 434 高、面板只有 302～334，「颜色」「描边」压在吸底按钮下面
        font_row = html[html.index('<select id="edFontFamily">'):html.index('<div id="edFontSample"')]
        size_row = html[html.index('<input id="edFontSize"'):html.index('<input id="edColor"')]
        self.assertIn('id="edItalic"', font_row)
        self.assertNotIn('id="edItalic"', size_row)
        self.assertIn('<textarea id="edTextContent" rows="1">', html)
        typo = html[html.index('id="edTypoCol"'): html.index('id="edApplyTypo"')]
        rows = [r for r in typo.split('<div class="cc-frow">')[1:]]
        self.assertEqual(len(rows), 5, '排版面板五行：文字、字体+斜体、字号+字重、颜色+对齐+垂直位置、描边+阴影+底色条')   # 样张和提示不算行
        self.assertEqual([r.split('</div>')[0].count('<label') for r in rows], [1, 2, 2, 3, 4], [r.split('</div>')[0][:80] for r in rows])
        for rule in ('#edTypoCol{gap:4px}', '#edTypoCol .cc-frow select{height:28px}', '@media (max-height:800px){',
                     '.cc-lane{height:34px}', '.cblock .nm{top:12px}', '.cc-lane .cc-empty{padding:2px;font-size:10px}',
                     '.cc-main{padding-top:6px;padding-bottom:6px;min-height:240px}', '#edTextContent{resize:none;overflow-y:auto;flex:1 1 100%}', '#edTypoCol .cc-pair.grow{flex-basis:0}',
                     '.cc-insp{width:312px;'):
            self.assertIn(rule, html, rule)
        self.assertIn("function edTextAutosize(){", script)
        self.assertIn("$('edTextContent').addEventListener('input',function(){edTextAutosize();", script)
        self.assertEqual(script.count('  edTextAutosize();\n'), 2, '切到排版页签、给文字框赋值之后各量一次')   # 面板没显示时量不了
        typo = html[html.index('id="edTypoCol"'): html.index('id="edApplyTypo"')]
        self.assertLess(typo.index('id="edFontFamily"'), typo.index('id="edFontSample"'))
        self.assertLess(typo.index('id="edFontSample"'), typo.index('id="edFontNote"'))

    def test_the_select_fills_its_row_and_empty_sample_and_note_take_no_space(self):
        html = _html()
        rule = re.search(r'(?m)^#edFontFamily\{([^}]*)\}', html)
        self.assertIsNotNone(rule)
        self.assertIn('flex:1 1 150px', rule.group(1))
        self.assertRegex(html, r'\.cc-fontsample:empty,\.cc-fontnote:empty\{display:none\}')
        self.assertIn("||n.id==='edFontFamily')unit.classList.add('grow')", _script())

    def test_the_panel_shows_the_font_and_offers_only_the_weights_that_font_has(self):
        script = _script()
        sync = script[script.index('function edSyncPanel(force){'): script.index('function edApplyPropsNow(){')]
        self.assertIn("edFontShow(isText?(st.fontFamily||''):'');", sync)
        self.assertIn("edFontWeightSync(isText?($('edFontFamily').value):'',Math.round(st.fontWeight)||400);", sync)
        self.assertIn("edFontAfterShow();", sync)
        apply_src = script[script.index('async function edApplyTypoNow(){'): script.index("$('edApplyTypo').onclick")]
        self.assertIn("if(d.edFontFamily)st.fontFamily=$('edFontFamily').value.trim()||null;", apply_src)

    def test_every_sentence_the_note_can_show_has_english(self):
        script = _script()
        table = re.search(r'var ED_EN_RE=\[[\s\S]*?\n\];\n', script).group(0)
        for pattern in (r'/^「(.+)」没有安装，会用默认字体显示$/',
                        r'/^「(.+)」没有安装，已对应到「(.+)」$/',
                        r'/^「(.+)」没有安装，会用「(.+)」显示$/',
                        r'/^「(.+)」只有英文和数字，中文会用「(.+)」显示$/',
                        r'/^「(.+)」只有英文和数字，中文会用系统里别的字体显示$/',
                        r'/^「(.+)」里没有 (.+?)，会用「(.+)」显示$/',
                        r'/^「(.+)」里没有 (.+?)，会用系统里别的字体显示$/',
                        r'/^「(.+)」里没有 (.+?) 等 (\d+) 个字，会用「(.+)」显示$/',
                        r'/^「(.+)」里没有 (.+?) 等 (\d+) 个字，会用系统里别的字体显示$/',
                        r'/^「(.+)」里没有 (.+?)，所有字体都画不了，会显示成方框或空白$/',
                        r'/^「(.+)」里没有 (.+?) 等 (\d+) 个字，所有字体都画不了，会显示成方框或空白$/',
                        r'/^「(.+)」里没有组合符号 (.+?)，会显示成方框$/',
                        r'/^已把 (\d+) 处文字的字体换成这台机器上有的字体$/'):
            self.assertIn(pattern, table, pattern)
        refresh = script[script.index('function edFontRefresh(){'): script.index('// 选中某个字体名：')]
        self.assertIn("ital=$('edItalic').checked;", refresh)
        self.assertIn("'&weight='+weight+(ital?'&italic=1':'')", refresh)              # 字重、斜体进查询串（也是缓存键）
        self.assertIn("img.src='/api/editor/fonts/sample?'+q;", refresh)
        self.assertIn("fetch('/api/editor/fonts/check?'+q)", refresh)
        self.assertIn("$('edItalic').addEventListener('change',edFontRefresh);", script)
        self.assertIn("$('edFontWeight').addEventListener('change',edFontRefresh);", script)
        names = re.search(r'var ED_FONT_W=\{([^}]*)\}', script).group(1)
        for _w, zh in re.findall(r"(\d+):'([^']+)'", names):
            self.assertIn("'%s':'" % zh, script, '字重名「%s」没有英文' % zh)

    def test_switching_language_redraws_the_font_list(self):
        script = _script()
        apply_src = script[script.index('function applyLang(){'): script.index('function localFiles(){')]
        self.assertIn('edFontRelang();', apply_src)
        self.assertIn("sel.appendChild(new Option(edDefaultLabel(),''));", script)   # 「默认」那一项的文字由服务端给
        body = script[script.index('function edDefaultLabel(){'): script.index('function edDefaultLabel(){') + 260]
        self.assertIn("ED_FONTS&&ED_FONTS.default_label", body)
        self.assertIn("LANG==='en'?l.en:l.zh", body)
        self.assertIn("edTr('默认（思源黑体 / Hanken Grotesk）')", body)              # 清单还没拿到时先这么显示
        self.assertIn("'默认（思源黑体 / Hanken Grotesk）':'Default (Noto Sans CJK SC / Hanken Grotesk)'", script)   # 和列表里的名字一致

    def test_opening_a_project_tells_the_user_when_fonts_were_switched(self):
        script = _script()
        self.assertEqual(script.count('edFontFixToast(d);'), 3)       # 恢复上次工程、新建、打开
        self.assertEqual(script.count('edFontFixToast(n);'), 1)       # 删掉当前工程后新建的那个
        body = script[script.index('function edFontFixToast(d){'): script.index('function edFontFixToast(d){') + 260]
        self.assertIn("var k=(d&&d.font_fixes||[]).length;", body)
        self.assertIn("if(k)uiToast(", body)


class OverlayPanelTests(unittest.TestCase):
    """窄窗口（980 像素以下）下属性面板是浮层。2026-12-15 真机教训：它原来定位在工作台主区里、跟着页面滚——手机上往下滚一点，
    面板连同关闭按钮就滚到吸顶的页面顶栏后面；我先用了「把浮层关进主区的层级」的办法，结果变成被顶栏压住、彻底关不掉。
    现在固定在屏幕上（顶栏下方）。这里钉住写法；实际行为由浏览器脚本 insp_fixed_test.js 量（10 种尺寸 × 中英文）"""

    @classmethod
    def setUpClass(cls):
        cls.html = _html()
        cls.script = _script()

    def _narrow_block(self):
        i = self.html.index('@media (max-width:980px){\n  /* 窄窗口：面板是浮层')
        return self.html[i:self.html.index('\n}\n', i)]

    def test_the_overlay_panel_is_pinned_below_the_sticky_page_bar(self):
        block = self._narrow_block()
        self.assertIn('.cc-insp{position:fixed;right:10px;top:var(--insp-top,64px);bottom:10px;z-index:50;', block)
        self.assertIn('max-width:calc(100vw - 20px)', block)                  # 很窄的屏幕上不伸出右边
        self.assertIn('.cc-insp.open{display:flex}', block)
        self.assertNotIn('position:absolute;right:10px;top:10px', self.html)  # 不再定位在工作台主区里跟着页面滚
        # 页签行（带关闭按钮）钉在面板顶部：面板里的内容滚动时也还能关
        self.assertIn('.cc-itabs{position:sticky;top:0;z-index:2;', block)

    def test_the_panel_is_not_trapped_below_the_sticky_bar(self):
        # 「把浮层关进主区」那条规则会让面板被页面顶栏压住：不许再回来
        self.assertNotIn('isolation:isolate', self.html)

    def test_the_panel_top_follows_the_real_height_of_the_page_bar(self):
        tail = self.script[self.script.index('function edInspPlace(){'):][:1400]
        self.assertIn("document.querySelector('.appbar')", tail)                # 顶栏多高是量出来的（手机上会换成两三行）
        self.assertIn('getBoundingClientRect().bottom)+6', tail)
        self.assertIn("setProperty('--insp-top'", tail)
        self.assertGreaterEqual(tail.index('edInspPlace();'), 0)                # 进页面时量一次
        self.assertIn("window.addEventListener('resize',edInspPlace)", tail)   # 窗口变了重量
        self.assertIn('ResizeObserver(edInspPlace)', tail)                      # 顶栏自己换行（切语言）时重量

    def test_the_panel_can_be_closed_and_the_button_only_exists_in_overlay_mode(self):
        self.assertIn("$('edInspClose').onclick=function(){$('edInsp').classList.remove('open')};", self.script)
        self.assertIn("$('edInspToggle').onclick=function(){$('edInsp').classList.toggle('open')};", self.script)
        self.assertIn('.cc-itabs .cc-insp-close{display:none;', self.html)
        self.assertIn('@media (max-width:980px){.cc-itabs .cc-insp-close{display:inline-flex;', self.html)
        self.assertIn('<button id="edInspClose" class="cc-insp-close" title="关闭属性面板"', self.html)
        self.assertIn("'关闭属性面板':'Close the properties panel'", self.script)


class WeightRuleParityTests(unittest.TestCase):
    """界面里「这个字体该列哪几档字重」的算法和服务端是同一套规则（两边各写了一遍），拿一批输入对照"""

    INPUTS = [[400, 500], [400, 700], [400], list(range(100, 1000, 100)), [300, 400], [400, 500, 600, 700, 900], [200], [350, 450], [500, 900]]

    def test_js_and_python_agree(self):
        if shutil.which('node') is None:
            self.skipTest('node is not installed in this environment')
        script = _script()
        a = script.index('function edFontPickWeight(ws,w){')
        b = script.index('function edFontWeightSync(family,want){')
        js = ("const LANG='zh';const edTr=function(s){return s};\n" + script[a:b]
              + '\nconst IN=%s;console.log(JSON.stringify(IN.map(function(w){return [edFontWeightOptions(w),'
                 '[100,300,400,500,600,700,800,900].map(function(x){return edFontPickWeight(w,x)})]})));' % json.dumps(self.INPUTS))
        out = json.loads(subprocess.run(['node', '-e', js], capture_output=True, text=True, check=True).stdout)
        for weights, (js_opts, js_picks) in zip(self.INPUTS, out):
            self.assertEqual([w for w, _std in fc.weight_options(weights)], js_opts, weights)
            self.assertEqual([fc.pick_weight(weights, x) for x in (100, 300, 400, 500, 600, 700, 800, 900)], js_picks, weights)


if __name__ == '__main__':
    unittest.main()
