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


def _rule(selector):
    """取某个选择器的那条规则（只认行首就是选择器的写法），返回 {属性: 值}"""
    with open(TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    m = re.search(r'(?m)^%s\{([^}]*)\}' % re.escape(selector), html)
    if m is None:
        raise AssertionError('找不到样式规则 %s' % selector)
    return dict(d.split(':', 1) for d in m.group(1).split(';') if ':' in d)


def _declarations(selector):
    return {k.strip(): v.strip() for k, v in _rule(selector).items()}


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


if __name__ == '__main__':
    unittest.main()
