# -*- coding: utf-8 -*-
"""窗口矮的时候剪辑工作台还站得住（2026-12-20）。

1366×768 的笔记本上，浏览器的视口其实只有 616～650 高（带书签栏、或者页面放大到 110%～125% 时更矮）。
以前的体检一直拿「屏幕高度 768」当视口高度，所以没量到；按真实视口一量：中部的 min-height 是 0，
窗口不够高时它被一直压扁，预览底下的播放按钮（⏮ ◀ ▶）被挤到时间轴工具栏下面点不到（中文 620 以下、英文 660 以下，
多一条轨道时更早出现）。修法（都在 templates/index.html）：
  · 中部有一个按内容算出来的最小高度，播放条不出中部；
  · 时间轴不压矮：视口装不下整个工作台时，工作区里滚动，轨道始终是整条的；
  · 视口比 700 还矮时再收一档（预览区最小高度 150 → 120，内边距各收几像素）；
  · 属性面板没滚到底时，吸底的「应用」按钮上方压一层阴影。
样式里写的最小高度只是保底值，进工作台后由 edMainMin() 按实际内容重量（行数会变：导出进度条、英文更长、多一条轨道）。
这里钉住样式和脚本的约定；真实高度要靠浏览器量，在打包后的验证链里做（wb_audit.js 用矮视口尺寸）。
另外钉一条这次真踩到的：这个文件是 Jinja 模板，样式和脚本里不能出现「左花括号紧跟井号」（会被当成注释的开头，整页 500）。
LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用）。
"""
import glob
import os
import re
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
REAL_TEMPLATES = os.path.join(REPO, 'app', 'templates')
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REAL_TEMPLATES, 'index.html')


def _html():
    with open(TEMPLATE, encoding='utf-8') as f:
        return f.read()


def _script():
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', _html()).group(1)


def _strip_js_comments(code):
    """去掉脚本里的注释（引号里的 // 不算）：断言的片段要是写在注释里，代码改坏了也照样通过（反向对照时真发生过）"""
    out, i, n, quote = [], 0, len(code), None
    while i < n:
        c = code[i]
        if quote:
            out.append(c)
            if c == '\\':
                out.append(code[i + 1]); i += 2; continue
            if c == quote:
                quote = None
            i += 1
        elif c in '\'"`':
            quote = c; out.append(c); i += 1
        elif code.startswith('//', i):
            j = code.find('\n', i)
            i = n if j < 0 else j                                  # 换行留着
        elif code.startswith('/*', i):
            j = code.find('*/', i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c); i += 1
    return ''.join(out)


def _strip_css_comments(css):
    return re.sub(r'/\*.*?\*/', '', css, flags=re.S)


def _raw_css():
    return '\n'.join(re.search(r'(?s)<style\b[^>]*>(.*?)</style>', _html()).groups())


def _css():
    return _strip_css_comments(_raw_css())


def _brace(text, start):
    """text[start] 是一个左花括号，返回和它配对的右花括号的下标"""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return i
    raise AssertionError('花括号不配对')


def _decl(css, selector):
    """选择器对应的声明块（样式表里第一处「选择器{」，也就是媒体查询之外的那条）"""
    m = re.search(re.escape(selector) + r'\{([^}]*)\}', css)
    if m is None:
        raise AssertionError('样式表里找不到规则 ' + selector)
    return m.group(1)


def _media_block(css, condition):
    k = css.index('@media ' + condition + '{')
    return css[k:_brace(css, css.index('{', k)) + 1]


def _px(decl, prop):
    m = re.search(r'(?:^|;)' + re.escape(prop) + r':(\d+)px', decl)
    if m is None:
        raise AssertionError('声明里没有 ' + prop + '：' + decl)
    return int(m.group(1))


def _function_body(script, signature):
    a = script.index(signature)
    return _strip_js_comments(script[a:_brace(script, script.index('{', a)) + 1])


class TemplateIsStillAValidTemplateTests(unittest.TestCase):
    """index.html 是 Jinja 模板：样式和脚本里出现 Jinja 的记号，整页就是 500"""

    JINJA_OPENERS = ('{#', '{{', '{%')

    def test_every_template_in_the_app_parses(self):
        import jinja2
        env = jinja2.Environment()
        names = sorted(os.path.basename(p) for p in glob.glob(os.path.join(REAL_TEMPLATES, '*.html')))
        self.assertGreaterEqual(len(names), 5)
        for path in [os.path.join(REAL_TEMPLATES, n) for n in names] + [TEMPLATE]:
            with open(path, encoding='utf-8') as f:
                env.parse(f.read())                       # 语法不对会抛 TemplateSyntaxError

    def test_style_and_script_do_not_contain_jinja_openers(self):
        html = _html()
        for kind, body in (('style', _css()), ('script', _script())):
            for opener in self.JINJA_OPENERS:
                self.assertNotIn(opener, body, '%s 段里有 %r（媒体查询后面直接写 #id 选择器就会这样）' % (kind, opener))

    def test_the_opener_check_catches_the_mistake_that_shipped_this_time(self):
        """对尺子：把一条媒体查询改回「){#editWrap」的写法，上面的检查必须报出来"""
        bad = _html().replace('@media (min-width:901px){\n', '@media (min-width:901px){#editWrap.cc{min-height:1px}}\n', 1)
        self.assertNotEqual(bad, _html())
        self.assertIn('{#', re.search(r'(?s)<style\b[^>]*>(.*?)</style>', bad).group(1))


class ShortViewportLayoutTests(unittest.TestCase):

    def setUp(self):
        self.html = _html()
        self.css = _css()
        self.script = _script()

    def test_the_middle_keeps_a_minimum_height(self):
        decl = _decl(self.css, '.cc-main')
        self.assertEqual(_px(decl, 'min-height'), 254)                 # 预览最小高度 150 + 它上下的几行
        self.assertIn('flex:1', decl.split(';'))                        # 有富余时仍然中部吃

    def test_the_timeline_is_not_squeezed(self):
        self.assertNotIn('overflow-y:hidden', _decl(self.css, '.cc-scroll'), '轨道区被压矮时露不出来的部分会直接裁掉')
        self.assertIn('flex:1 1 auto', _decl(self.css, '.cc-scroll').split(';'))   # 高度 = 轨道区的内容
        self.assertIn('flex:none', _decl(self.css, '.cc-tltop').split(';'))

    def test_rows_around_the_preview_do_not_shrink(self):
        # 否则空间不够时导出进度条先被压扁（实测 10 高 → 2 高），工作台的最小高度跟着只长 2
        self.assertIn('.cc-pmeta,.cc-transport,.cc-progbar{flex:none}', self.css)

    def test_a_tighter_tier_below_700(self):
        block = _media_block(self.css, '(max-height:700px)')
        self.assertEqual(_px(_decl(block, '.cc-pv'), 'min-height'), 120)
        self.assertEqual(_px(_decl(block, '.cc-main'), 'min-height'), 202)
        above = _media_block(self.css, '(max-height:800px)')
        self.assertEqual(_px(_decl(above, '.cc-pv') if '.cc-pv{' in above else _decl(self.css, '.cc-pv'), 'min-height'), 150)

    def test_workbench_minimum_height_fallbacks(self):
        # 脚本没跑时的保底值：不小于在浏览器里量到的值（三条轨道、没有导出进度条：534 / 480 / 437），
        # 且窗口越矮保底值越小（否则高窗口档的值会让矮窗口白白多滚）
        def fallback(condition):
            block = _media_block(self.css, condition)
            return _px(re.search(r'#editWrap\.cc\{([^}]*)\}', block).group(1), 'min-height')
        tall, mid, short = fallback('(min-width:901px)'), fallback('(min-width:901px) and (max-height:800px)'), fallback('(min-width:901px) and (max-height:700px)')
        self.assertGreaterEqual(tall, 534)
        self.assertGreaterEqual(mid, 480)
        self.assertGreaterEqual(short, 437)
        self.assertGreater(tall, mid)
        self.assertGreater(mid, short)
        for condition in ('(min-width:901px)', '(min-width:901px) and (max-height:800px)', '(min-width:901px) and (max-height:700px)'):
            self.assertEqual(self.css.count('@media ' + condition + '{'), 1, condition)

    def test_the_workbench_area_scrolls_when_the_viewport_is_too_short(self):
        m = re.search(r'<div id="viewEdit" style="([^"]*)"', self.html)
        self.assertIsNotNone(m)
        props = m.group(1).split(';')
        for prop in ('overflow:hidden auto', 'min-height:0', 'flex:1'):
            self.assertIn(prop, props, prop)                            # 桌面布局下页面自己不滚动，滚动发生在这一块里

    def test_the_apply_button_gets_a_shadow_while_the_panel_has_more(self):
        self.assertRegex(self.css, r'\.cc-insp\.cc-more \.cc-apply\{box-shadow:')

    def test_minimum_heights_are_measured_from_the_real_content(self):
        body = _function_body(self.script, 'function edMainMin(){')
        self.assertIn("if(!w.offsetParent)return false;", body)          # 没进工作台时量出来全是 0
        self.assertIn("p.scrollHeight-v.offsetHeight+pv", body)          # 中部：预览区换成它的最小高度，其余各行按实际高度
        self.assertIn('sc.scrollHeight', body)                           # 时间轴：轨道区的全部内容（标尺 + 所有轨道），不是一条
        self.assertIn('t.borderTopWidth', body)                          # 时间轴有 1 像素上边框
        self.assertIn('w.style.minHeight=', body)
        self.assertIn('return changed;', body)

    def test_measuring_runs_after_every_timeline_render_and_settles(self):
        self.assertIn('edLayoutSoon();', _function_body(self.script, 'function edRenderTimeline(){'))
        tabs = self.script[self.script.index("document.querySelector('.cc-itabs').addEventListener('click'"):]
        end = _brace(tabs, tabs.index('{', tabs.index('function(e)')))
        self.assertIn('edLayoutSoon();', tabs[:end + 1])                 # 切页签后重量
        body = _function_body(self.script, 'function edLayoutSoon(')
        self.assertIn("typeof retry==='number'?retry:2", body)           # 当事件监听器用时参数是事件对象
        self.assertIn('if(edMainMin()&&left>0)edLayoutSoon(left-1)', body)   # 改了值布局会变，再量到稳定为止
        self.assertIn('edInspMore()', body)

    def test_layout_is_remeasured_when_the_window_or_the_content_changes(self):
        self.assertIn("window.addEventListener('resize',edLayoutSoon)", self.script)
        self.assertIn('ResizeObserver(edLayoutSoon)', self.script)
        self.assertIn("'.cc-pmeta','.cc-transport','#edProg','.cc-tltop','#ccScroll'", self.script)   # 轨道区：横向滚动条出现 / 消失
        self.assertIn("p.addEventListener('scroll',function(){try{edInspMore()}catch(e){}}", self.script)
        self.assertIn('new MutationObserver(edLayoutSoon).observe(p,{childList:true,subtree:true', self.script)

    def test_css_comments_do_not_confuse_the_brace_count(self):
        # 体检脚本靠花括号配对找规则（不剥注释）；注释里写了孤立的半个花括号会让它读错（这次写过一次）。所以量的是原文
        raw = _raw_css()
        self.assertEqual(raw.count('{'), raw.count('}'), '样式注释里有不配对的花括号')


class NarrowPoolCardTests(unittest.TestCase):
    """手机宽度下素材池的卡片只有 54 像素宽：英文的「Imported」角标比卡片宽，右边被裁掉 2 像素（2026-12-20，0069 的检查漏了——
    那次量的时候时间轴里没有导入过的片段，角标没出现）"""

    def test_the_imported_badge_cannot_outgrow_its_card(self):
        css = _css()
        decl = _decl(css, '.pool-card .inbin')
        self.assertIn('max-width:calc(100% - 10px)', decl)            # 和 left:5px 对称，两边各留 5
        self.assertIn('text-overflow:ellipsis', decl)                  # 真放不下（别的语言、更宽的字体）时用省略号，不裁半个字母
        self.assertIn('white-space:nowrap', decl)
        self.assertIn('overflow:hidden', decl)
        narrow = _media_block(css, '(max-width:700px)')
        small = _decl(narrow, '.pool-card .inbin')
        self.assertLess(_px(small, 'font-size'), _px(decl, 'font-size'))   # 窄卡片里字号收一档，英文「Imported」放得下


class ScrollingPageTopBarTests(unittest.TestCase):
    """页面自己会滚动的布局（宽 900 以下）下，吸顶的页面顶栏要不透明：半透明时滚到底下的内容会透出一层很淡的文字重影
    （2026-12-20 看手机截图发现的；桌面布局下页面不滚动，保留半透明）"""

    def test_the_sticky_top_bar_is_opaque_where_the_page_scrolls(self):
        block = _media_block(_css(), '(max-width:900px)')
        m = re.search(r'(?m)^\s*\.appbar\{background:(#[0-9a-f]{6})\}', block)
        self.assertIsNotNone(m, '900 像素以下的布局里顶栏没有写不透明的背景色')
        self.assertRegex(m.group(1), r'^#[fF][0-9a-fA-F]{5}$')           # 取的是它原来实际显示出来的颜色（接近白）


class LibraryViewShortViewportTests(unittest.TestCase):
    """媒体库（「本地已下载」）在矮视口下：内容区从上到下是 相册行 + 筛选工具栏（英文折成三行）+ 项目横幅 + 标签行，剩下的才给素材网格。
    以前这一块不滚动，窗口矮时网格被挤没了（英文 1366×604 选中项目后 0 像素、还伸出面板；中文 604 下只剩 59 像素）——2026-12-20 矮视口巡检。
    现在：桌面布局下内容区可以上下滚动，网格 / 表格 / 时间轴保底 200 像素；700 以下工具栏的留白再收一档"""

    def setUp(self):
        self.css = _css()

    def test_the_library_area_scrolls_and_the_grid_keeps_a_minimum_height(self):
        block = _media_block(self.css, '(min-width:901px)')
        decl = re.search(r'#viewLocal\{([^}]*)\}', block)
        self.assertIsNotNone(decl, '桌面布局里没有给 #viewLocal 写滚动')
        props = decl.group(1).split(';')
        self.assertIn('overflow-y:auto', props)                          # 放不下时上下滚，工具栏可以滚上去
        self.assertIn('overflow-x:hidden', props)                        # 横向仍然不滚
        mins = re.search(r'\.wall,\.table-wrap,\.timeline\{min-height:(\d+)px\}', block)   # 三种视图一起保底
        self.assertIsNotNone(mins)
        self.assertGreaterEqual(int(mins.group(1)), 172)                 # 一整排卡片 140 + 内边距 32
        # 窗口够高时和原来一样：这几条只在桌面布局里，手机布局（页面自己滚动）不受影响
        self.assertIn('overflow:hidden', _decl(self.css, '#viewLocal'))
        for cond in ('(max-width:900px)', '(max-width:980px)'):
            self.assertNotIn('#viewLocal{', _media_block(self.css, cond))

    def test_toolbar_spacing_is_tighter_on_short_viewports(self):
        short = _media_block(self.css, '(min-width:901px) and (max-height:700px)')
        # 两行（相册行、筛选工具栏）的上下留白一起收：平时是简写「padding:11px 20px」这类
        tight = re.search(r'\.albumbar,\.locbar\{([^}]*)\}', short)
        self.assertIsNotNone(tight, '700 像素以下的桌面布局里没有收紧相册行 / 工具栏的留白')
        self.assertEqual(sorted(x.split(':')[0] for x in tight.group(1).split(';')), ['padding-bottom', 'padding-top'])   # 只动留白，不动控件
        for sel in ('.albumbar', '.locbar'):
            base = re.search(r'(?:^|;)padding:(\d+)px \d+px', _decl(self.css, sel))
            self.assertIsNotNone(base, sel)
            self.assertLess(_px(tight.group(1), 'padding-top'), int(base.group(1)), sel)
        gap = re.search(r'(?m)^\s*\.locbar\{gap:(\d+)px (\d+)px\}', short)      # 行距也收一点
        self.assertIsNotNone(gap)
        self.assertLess(int(gap.group(1)), int(re.search(r'gap:(\d+)px', _decl(self.css, '.locbar')).group(1)))

if __name__ == '__main__':
    unittest.main()
