"""静态审计：页面脚本里所有「写进界面」的中文字面量，在英文界面下是否都有英文。

英文界面的文字有两条来路：主界面走 tr('键') 查 TEXT 表；剪辑工作台和主界面里漏掉的地方走 ED_EN 对照表，
在文字渲染进界面时替换（整句精确匹配，带变量的句子由 ED_EN_RE 的模式匹配）。
这里把显示出口（textContent / title / placeholder / innerHTML 的赋值，alert / confirm / prompt / uiToast /
uiAlert / uiConfirm / uiPrompt 的参数）里没经过 tr() 的中文字面量全部取出来，逐个过一遍翻译函数。

2026-11-30 首次审计：68 条整句里 10 条没有英文（挑选模式、AI 搜索、相似素材、AI 抠像下载确认……），
都是走查没点到的状态。拼接出来的片段不在这里判断（拼成整句后才能匹配，由走查和模式覆盖）。
"""
import json
import os
import re
import shutil
import subprocess
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# 明确不翻译的：「精选-朋友圈」是导出时在素材目录里真实创建的文件夹名；「相机: 」只用于逻辑判断，不显示
ALLOWED = {'精选-朋友圈', '相机: '}
QUOTES = '\'"`'
SINKS = re.compile(
    r"(\.textContent\s*=|\.title\s*=|\.placeholder\s*=|\.innerHTML\s*="
    r"|(?<![.\w])(?:alert|confirm|prompt)\s*\(|uiToast\s*\(|uiAlert\s*\(|uiConfirm\s*\(|uiPrompt\s*\()")


def _strip_comments(src):
    out = []
    i, q = 0, None
    while i < len(src):
        c = src[i]
        if q:
            out.append(c)
            if c == '\\':
                out.append(src[i + 1])
                i += 2
                continue
            if c == q:
                q = None
        else:
            if c in QUOTES:
                q = c
                out.append(c)
            elif src.startswith('//', i):
                j = src.find('\n', i)
                i = j if j >= 0 else len(src)
                continue
            elif src.startswith('/*', i):
                j = src.find('*/', i)
                i = j + 2 if j >= 0 else len(src)
                continue
            else:
                out.append(c)
        i += 1
    return ''.join(out)


def _parts(text):
    """HTML 模板取里面的文字节点与 title/placeholder 属性；普通字符串就是它自己"""
    if '<' in text and '>' in text:
        found = [x.strip() for x in re.findall(r'>([^<>]+)<', text)] + re.findall(r'(?:title|placeholder)="([^"]*)"', text)
        return [x for x in found if re.search(r'[\u4e00-\u9fff]', x)] or [text]
    return [text]


class DisplayLiteralAuditTests(unittest.TestCase):

    def test_every_chinese_literal_shown_to_the_user_has_english(self):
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
        body = _strip_comments(script).replace(text, ' ').replace(table, ' ').replace(fn, ' ')

        whole = []
        for m in SINKS.finditer(body):
            seg = body[m.end():m.end() + 900]
            stop = re.search(r";|\n", seg)
            seg = seg[:stop.start()] if stop else seg
            # 已经走 tr('键') 的不算
            seg = re.sub(r"\btr\('(?:[^'\\]|\\.)*'(?:\s*,[^()]*(?:\([^()]*\))?[^()]*)?\)", "''", seg)
            seg = re.sub(r"edTr\((?:[^()]|\([^()]*\))*\)", "''", seg)
            for lit in re.finditer(r"'((?:[^'\\]|\\.)*)'", seg):
                before = seg[max(0, lit.start() - 2):lit.start()].rstrip()
                after = seg[lit.end():lit.end() + 2].lstrip()
                if not re.search(r'[\u4e00-\u9fff]', lit.group(1)):
                    continue
                if after.startswith('+') or before.endswith('+'):
                    continue        # 拼接片段：拼成整句后才能匹配，由走查和模式覆盖
                whole.append(lit.group(1))

        items = sorted({p for t in whole for p in _parts(t)})
        self.assertGreater(len(items), 40, '审计不应什么都没找到')
        script_js = ("const LANG='en';\n" + table + fn + '\nconst L=' + json.dumps(items, ensure_ascii=False)
                     + ';console.log(JSON.stringify(L.map(s=>[s,edTr(s)!==s])));')
        out = subprocess.run(['node', '-e', script_js], capture_output=True, text=True, check=True).stdout
        missing = [s for s, has_english in json.loads(out) if not has_english and s not in ALLOWED]
        self.assertEqual(missing, [], '这些文字在英文界面下仍显示中文')


if __name__ == '__main__':
    unittest.main()
