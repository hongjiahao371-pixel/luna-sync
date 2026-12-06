"""商店更新说明（upk/RELEASE-NOTES.md）当前版本段的格式检查（2026-12-07）。

这个文件出过三次问题：英文超过开发者门户 5000 字符上限（压了四轮才回到线内）、新条目插错了位置
（第 26 条排在第 20 条后面，中英文都是——提交给商店的话用户看到的就是错序）。提交前人工数容易漏，交给测试。
LUNA_TEST_NOTES：换一份文件来跑（做反向对照用）。
"""
import os
import re
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
NOTES = os.environ.get('LUNA_TEST_NOTES') or os.path.join(REPO, 'upk', 'RELEASE-NOTES.md')
LIMIT = 5000          # 开发者门户「版本更新说明」字段上限


def _current_section():
    """最上面那个 ## 段 = 准备提交商店的版本。返回 (标题, {语言: 正文})。"""
    with open(NOTES, encoding='utf-8') as f:
        text = f.read()
    heads = [m.start() for m in re.finditer(r'(?m)^## ', text)]
    section = text[heads[0]:heads[1]] if len(heads) > 1 else text[heads[0]:]
    title, _, body = section.partition('\n')
    langs = {}
    parts = re.split(r'(?m)^(zh-CN|en-US):\s*$', body)
    for i in range(1, len(parts), 2):
        langs[parts[i]] = parts[i + 1].strip()
    return title, langs


def _items(block):
    """按行首的「数字. 」取条目，返回 [(编号, 正文)]；两个编号之间夹了非条目行也算错。"""
    return [(int(m.group(1)), m.group(2)) for m in re.finditer(r'(?m)^(\d+)\. (.+)$', block)]


class ReleaseNotesTests(unittest.TestCase):

    def setUp(self):
        self.title, self.langs = _current_section()
        self.zh, self.en = _items(self.langs['zh-CN']), _items(self.langs['en-US'])

    def test_items_are_numbered_in_order_in_both_languages(self):
        for name, items in (('zh-CN', self.zh), ('en-US', self.en)):
            numbers = [n for n, _ in items]
            self.assertEqual(numbers, list(range(1, len(items) + 1)),
                             '%s 的条目编号不是 1 起连续递增：%s' % (name, numbers))

    def test_both_languages_list_the_same_number_of_items(self):
        self.assertEqual(len(self.zh), len(self.en), (len(self.zh), len(self.en)))

    def test_each_language_fits_the_portal_limit(self):
        # 连编号一起算：粘贴到门户的就是这一段
        for name, items in (('zh-CN', self.zh), ('en-US', self.en)):
            size = len('\n'.join('%d. %s' % it for it in items))
            self.assertLessEqual(size, LIMIT, '%s 共 %d 字符，超过上限 %d' % (name, size, LIMIT))

    def test_title_names_the_build(self):
        self.assertRegex(self.title, r'^## v\d+\.\d+\.\d+ \(build \d+\)')


if __name__ == '__main__':
    unittest.main()
