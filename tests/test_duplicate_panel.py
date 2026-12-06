"""重复清理面板的分组卡片不能借用素材卡片的样式（2026-12-07）。

素材卡片 .card 带固定高度 140px 和溢出隐藏。重复清理面板里「一组重复文件」的分组卡片借用了它：
缩略图下面的文件名和「保留 / 重复」标记整行被裁掉——从 fa77fca 给素材卡片加固定高度起就是这样，
一直没被发现（走查打开这个面板时只查了有没有漏翻的中文，没看缩略图下面有没有字；多分辨率巡检量「被裁掉」才看到）。

这里查页面源码里的三处约定；浏览器里的实际效果由 clip_audit_test.js 的「更多 ▸ 重复清理」状态量。
LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用）。
"""
import os
import re
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')

NAME_ROW = "'<div style=\"font-size:11px;margin-top:4px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap\">'+nm+'</div>'"
LABEL_ROW = "'<div style=\"font-size:11px;color:'+badgeColor(badge)+'\">'+label+'</div>'"


def _html():
    with open(TEMPLATE, encoding='utf-8') as f:
        return f.read()


def _script():
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', _html()).group(1)


class DuplicatePanelTests(unittest.TestCase):

    def test_group_cards_do_not_use_the_fixed_height_media_card_class(self):
        script = _script()
        self.assertIn("var card=document.createElement('div');card.className='dup-group';", script)
        self.assertNotIn("card.className='card';card.style.cssText='margin-bottom:14px;padding:12px'", script)

    def test_the_group_style_has_no_fixed_height_and_clips_nothing(self):
        rule = re.search(r'(?m)^\.dup-group\{([^}]*)\}', _html())
        self.assertIsNotNone(rule, '找不到 .dup-group 样式规则')
        decls = [d.split(':')[0].strip() for d in rule.group(1).split(';') if d.strip()]
        self.assertNotIn('height', decls, decls)
        self.assertNotIn('max-height', decls, decls)
        self.assertNotIn('overflow', decls, decls)
        self.assertNotIn('cursor', decls, '分组卡片本身不可点（里面每个文件的复选框才可点）：%s' % decls)

    def test_each_thumbnail_has_its_file_name_and_keep_or_duplicate_label_below_it(self):
        script = _script()
        i = script.index('var nm=rel.split')                  # 重复清理面板里每个文件那一格的渲染函数
        body = script[i:i + 1500]
        self.assertIn(NAME_ROW, body)
        self.assertIn(LABEL_ROW, body)
        self.assertLess(body.index('c.innerHTML=\'<img'), body.index(NAME_ROW))
        self.assertLess(body.index(NAME_ROW), body.index(LABEL_ROW))

    def test_each_thumbnail_also_shows_its_folder_and_the_full_path_on_hover(self):
        """相机文件常常同名（同一张照片被复制进「精选」等文件夹后文件名完全一样）：只显示文件名的话，
        两格看起来一模一样，没法判断该删哪一个。所以每格还要显示所在文件夹，鼠标悬停显示完整路径。"""
        body = _script()
        i = body.index('var nm=rel.split(\'/\').pop();')
        mk = body[i:i + 1200]
        self.assertIn('c.title=rel;', mk)
        self.assertIn("'+esc(rel.slice(0,rel.length-nm.length-1))+'</div>'", mk)


if __name__ == '__main__':
    unittest.main()
