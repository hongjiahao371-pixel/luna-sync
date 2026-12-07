"""三条布局规则的守护测试（2026-12-07，多分辨率巡检发现的三类问题各一条）。

背景：巡检把主界面每个页签 / 菜单 / 面板在 6 种窗口宽度 × 中英文下都真实点开量了一遍（clip_audit_test.js），
除了量出「被裁掉 / 点不到」的元素，还量出「页面比窗口宽」和「卡片被压扁」。这两类是样式规则层面的问题，
这里把规则本身钉住；浏览器里的实际效果由 clip_audit_test.js 负责量。

LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用：拿去掉修复的版本跑，测试必须失败）。
"""
import os
import re
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')


LOGIN = os.environ.get('LUNA_TEST_LOGIN') or os.path.join(REPO, 'app', 'templates', 'login.html')
SHARE = os.environ.get('LUNA_TEST_SHARE') or os.path.join(REPO, 'app', 'templates', 'share.html')


def _media_block(max_width, path=None):
    """取出 @media (max-width:Npx){…} 这一段里的规则文本（只认行首就是 @media 的写法）"""
    with open(path or TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    m = re.search(r'(?m)^@media \(max-width:%dpx\)\{(.*?)^\}' % max_width, html, re.S)
    if m is None:
        raise AssertionError('找不到 @media (max-width:%dpx) 这一段' % max_width)
    return m.group(1)


def _rule(selector, path=None):
    """取某个选择器的那条规则（只认行首就是选择器的写法），返回 {属性: 值}"""
    with open(path or TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    m = re.search(r'(?m)^%s\{([^}]*)\}' % re.escape(selector), html)
    if m is None:
        raise AssertionError('找不到样式规则 %s' % selector)
    return dict(d.split(':', 1) for d in m.group(1).split(';') if ':' in d)


def _declarations(selector, path=None):
    return {k.strip(): v.strip() for k, v in _rule(selector, path).items()}


class LayoutRuleTests(unittest.TestCase):

    def test_the_top_bar_wraps_instead_of_stretching_the_page(self):
        """顶栏以前固定一行 56px、不换行。英文界面三段（品牌 / 状态 / 按钮）合计约 1385px、中文约 1041px，
        窗口比这窄时状态标签互相重叠、整页被撑宽：英文 1280 / 1100 宽整页右侧被切掉，中文 920～980 也会超 8～38px。"""
        d = _declarations('.appbar-inner')
        self.assertEqual(d.get('flex-wrap'), 'wrap', d)
        self.assertNotIn('height', d, '高度不能写死（放不下时要长高）：%s' % d)
        self.assertEqual(d.get('min-height'), '56px', '放得下时还是 56px 高，和以前一样：%s' % d)

    def test_status_pills_and_buttons_keep_their_size_and_the_button_group_stays_on_one_line(self):
        """换行时是按钮组整体换到第二行靠右，不是把按钮也拆开、也不是把状态标签挤到互相重叠。"""
        actions = _declarations('.actions')
        self.assertEqual(actions.get('margin-left'), 'auto', '换到第二行后靠右：%s' % actions)
        self.assertNotEqual(actions.get('flex-wrap'), 'wrap', '按钮组自己不折行（窄到 900px 以下另有手机布局）：%s' % actions)

    def test_result_grids_keep_each_row_at_its_content_height(self):
        """「添加照片到项目」「自动选片」的结果区（.as-results）是一个网格，卡片带「溢出隐藏」。
        网格在容器不够高时会把这种卡片压得比内容还矮：卡片下面的文件名整行被挤掉，素材越多压得越扁
        （1440 宽裁 4px、1280 宽 21px、手机宽度 68px）。每行必须保持内容高度，放不下就滚动。"""
        d = _declarations('.as-results')
        self.assertEqual(d.get('grid-auto-rows'), 'max-content', d)
        self.assertEqual(d.get('overflow'), 'auto', d)
        self.assertEqual(d.get('align-content'), 'start', d)

    def test_the_consent_buttons_take_a_row_each_when_they_do_not_fit_side_by_side(self):
        """登录页的授权面板：两个按钮固定一行、各占一半、高度写死 40px。手机宽度的英文界面里「Agree and continue」
        比一半还宽，被挤成两行、第二行被按钮高度裁掉（2026-12-07 首次使用流程巡检，亲眼看截图才发现）。"""
        actions = _declarations('.c-actions', LOGIN)
        buttons = _declarations('.c-actions button', LOGIN)
        self.assertEqual(actions.get('flex-wrap'), 'wrap', actions)
        self.assertEqual(buttons.get('white-space'), 'nowrap', '按钮里的字不折行（折了就会被高度裁掉）：%s' % buttons)
        self.assertTrue(buttons.get('flex', '').startswith('1 0 auto'), '放不下一行时整个按钮换行，而不是把字挤成两行：%s' % buttons)

    def test_the_language_button_stays_on_top_and_the_card_leaves_room_for_it_on_phones(self):
        """登录页右上角的语言按钮是固定定位的。手机宽度的英文授权面板内容一长，居中的卡片就盖住了它，按钮点不到
        （2026-12-07 首次使用流程巡检）。按钮提到最上层；手机宽度下页面顶部给它留出位置。"""
        lang = _declarations('.lang', LOGIN)
        self.assertNotIn('none', lang.get('z-index', 'none'), lang)
        phone = _media_block(600, LOGIN)
        self.assertRegex(phone, r'(?m)^\s*body\{[^}]*padding:64px 0 24px', phone)
        self.assertRegex(phone, r'(?m)^\s*\.card\{[^}]*max-height:calc\(100vh - 96px\)', phone)

    def test_the_editor_properties_toggle_only_shows_when_the_panel_is_an_overlay(self):
        """剪辑工作台播放控制条右端的「属性」开关，只在 980px 以下（属性面板变成浮层）才有用。控制条对按钮的通用样式
        优先级更高，把它在所有宽度下都显示成了 34px 的方按钮——桌面下面板一直显示，按钮多余；34px 是按两个汉字设计的，
        英文的「Properties」溢出（2026-12-07 多分辨率巡检）。"""
        self.assertEqual(_declarations('.cc-transport #edInspToggle').get('display'), 'none')
        self.assertRegex(_media_block(980), r'\.cc-transport #edInspToggle\{[^}]*display:inline-flex[^}]*width:auto')

    def test_the_share_viewer_buttons_wrap_as_a_group_and_never_break_words(self):
        """分享页的查看器多半是手机打开的。底部一排按钮（上一张 / 下一张 / 保存此图 / 关闭）以前不换行，
        手机宽度下每个都被挤成两行，连「关\n闭」都拆开（2026-12-07 分享页巡检，亲眼看截图才发现）。"""
        nav = _declarations('.viewer .nav', SHARE)
        self.assertEqual(nav.get('flex-wrap'), 'wrap', nav)
        with open(SHARE, encoding='utf-8') as f:
            rule = re.search(r'(?m)^\.viewer \.nav button,\.viewer \.nav a,\.viewer \.nav span\{([^}]*)\}', f.read())   # 按钮 / 链接 / 页码三个一起
        self.assertIsNotNone(rule, '找不到给查看器按钮 / 链接 / 页码设 white-space 的规则')
        self.assertIn('white-space:nowrap', rule.group(1), rule.group(1))


if __name__ == '__main__':
    unittest.main()
