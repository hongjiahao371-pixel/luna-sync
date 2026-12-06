"""静态文案审计：页面标记（<script> 之外）里的每一条中文，在英文界面下都必须有英文。

主界面的文字有两条来路：applyLang() 用 tr('键') 把元素文字换成 TEXT 表里的英文；剪辑工作台和主界面里
漏掉的地方靠 ED_EN 对照表在渲染时替换。写死在标记里、两边都没覆盖的，英文界面下就还是中文。

2026-12-01 首次审计（先用浏览器对全文档扫了一遍）：25 条，都在平时不常打开的对话框里——精选分享、
自动剪辑的「成片时长 / 配乐」、自动选片面板、挑选模式的按钮、按位置归入表单、对比视图的关闭提示。
靠一个个对话框去点总会漏，这里直接对标记做静态检查。
"""
import json
import os
import re
import shutil
import subprocess
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
QUOTES = '\'"`'


def _strip_scripts(html):
    """去掉 <script>（JS 字面量由 test_i18n_literals 管）、<style>、<title> 和注释"""
    html = re.sub(r'(?s)<script.*?</script>', ' ', html)
    html = re.sub(r'(?s)<style.*?</style>', ' ', html)
    # <title> 由 applyLang() 用 document.title 显式赋值，不靠对照表
    html = re.sub(r'(?s)<title>.*?</title>', ' ', html)
    html = re.sub(r'(?s)<!--.*?-->', ' ', html)
    return html


def _static_chinese(html):
    out = []
    for text in re.findall(r'>([^<>]+)<', html):
        t = ' '.join(text.split())
        if t and re.search(r'[\u4e00-\u9fff]', t):
            out.append(t)
    for attr in re.findall(r'\b(?:title|placeholder|aria-label|data-tip)="([^"]*)"', html):
        if re.search(r'[\u4e00-\u9fff]', attr):
            # &#10; 是换行实体（多行占位文字），按浏览器解析后的样子比对
            out.append(' '.join(attr.replace('&#10;', '\n').split('\n')))
    return sorted(set(out))


class StaticMarkupI18nTests(unittest.TestCase):

    def test_every_chinese_string_in_the_markup_has_english(self):
        if shutil.which('node') is None:
            self.skipTest('node is not installed in this environment')
        with open(os.path.join(REPO, 'app', 'templates', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        script = re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', html).group(1)
        table = (re.search(r'var ED_EN=\{[\s\S]*?\n\};\n', script).group(0)
                 + re.search(r'var ED_EN_TAG=\{[\s\S]*?\n\}\n', script).group(0)
                 + re.search(r'var ED_EN_RE=\[[\s\S]*?\n\];\n', script).group(0))
        fn = (re.search(r'function edTrCore\(t,ctx\)\{[\s\S]*?\n\}\n', script).group(0)
              + re.search(r'function edTr\(s,ctx\)\{[\s\S]*?\n\}\n', script).group(0))
        text = re.search(r'var TEXT\s*=\s*\{[\s\S]*?\n\};\n', script).group(0)

        items = _static_chinese(_strip_scripts(html))
        self.assertGreater(len(items), 80, '审计不应什么都没找到')
        # 对照表（ED_EN）在英文界面下能把哪些换成英文
        script_js = ("const LANG='en';\n" + table + fn
                     + '\nconst L=' + json.dumps(items, ensure_ascii=False)
                     + ';console.log(JSON.stringify(L.map(s=>[s,edTr(s)!==s])));')
        out = subprocess.run(['node', '-e', script_js], capture_output=True, text=True, check=True).stdout
        has_english = {s: ok for s, ok in json.loads(out)}
        # applyLang() 会用 tr() 换成英文的：文字本身是中文表里的一个值
        zh_values = set(' '.join(v.split()) for v in re.findall(r"[A-Za-z0-9_]+:'((?:[^'\\]|\\.)*)'", re.search(r'zh:\{[\s\S]*?\n  \},', text).group(0)))
        missing = [s for s in items if not has_english.get(s) and s not in zh_values]
        self.assertEqual(missing, [], '这些写死在页面标记里的中文，在英文界面下没有英文')


if __name__ == '__main__':
    unittest.main()
