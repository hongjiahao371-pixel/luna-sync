#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字体核实（Mac 开发机）：清单（app/font_catalog.py）说的和机器上装的 Concat 引擎实际画出来的是不是一回事。

Mac、Windows 上引擎不随应用走，用的是机器上自己装的（版本不受控），默认字体名随版本变：
0.2.8 存的是 "Cabinet Grotesk"（引擎并没有这个字体），0.2.9 起是 Hanken Grotesk。成品镜像里那份核实是
tools/font_verify.py；这份在 Mac 上对着真引擎量清单里和版本、平台有关的那几条。

    python3 tools/font_verify_mac.py                 # 量 /Applications/Concat.app 里的引擎
    python3 tools/font_verify_mac.py 0.2.9=/path/to/concat [0.2.8=/another/concat]

每一条都有硬断言，任何一条不过退出码就是 1：
  1 问引擎它的默认字体（名字、版本；答案按引擎文件记在缓存里，第二次不再起引擎）
  2 默认字体（西文、汉字、各字重）、不认识的名字、停用的名字、带引号空格的名字——样张和引擎画的逐字对得上
  3 Arial（fontdb 给「无衬线」定的通用字体）各字重、斜体、缺的汉字借给谁
  4 系统里的中文字体（苹方、冬青黑体、宋体……有哪款量哪款）：自己的字、缺的字借给谁

比图的方法（尺子）和成品镜像那份一样：裁到字形为止、二值化、按高度归一，算交并比。两处不一样：
  · 引擎字大了会把标题折成两行，先按行（横向的空白带）切开，再按竖向空白切成一个个字形
  · 「囍」这种字里面有竖向空隙，按空隙切会碎成几段——带这种字的整行比
"""
import io
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'app'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import font_catalog as fc  # noqa: E402
import font_verify as fv  # noqa: E402
from PIL import Image  # noqa: E402

DEFAULT_ENGINES = [('/Applications/Concat.app/Contents/MacOS/concat',
                    os.path.expanduser('~/Applications/Concat.app/Contents/MacOS/concat'))]
GLYPH_CUT, LINE_CUT = 0.75, 0.80          # 逐字比、整行比的及格线
WHOLE = '囍龘靐'                           # 里面有竖向空隙的字：整行比
RARE = [chr(c) for c in (0x2B746, 0x2A6E0, 0x2B5E8, 0x30EDD, 0x2B750, 0x2B7D9, 0x9FC4, 0x9FF9, 0x28A1C)]   # 中文字体常缺的字
CJK = ('PingFang SC', 'Hiragino Sans GB', 'Songti SC', 'STHeiti', 'Heiti SC', 'Apple SD Gothic Neo',
       'Yuanti SC', 'Kaiti SC', 'Lantinghei SC', 'Libian SC', 'Xingkai SC', 'Hannotate SC', 'Weibei')
failures = []


class Engine(fv.Engine):
    """核实脚本里的引擎，换成指定的那个文件（原来是写死的 /usr/bin/concat）"""

    def __init__(self, binary):
        base = '/tmp/fontverify-mac-' + str(os.getpid())
        shutil.rmtree(base, ignore_errors=True)
        os.makedirs(base + '/root')
        os.makedirs(base + '/home')
        self.root, self.n, self.k, self.base = base + '/root', 0, 0, base
        self.log = open(base + '/engine.log', 'ab')
        self.p = subprocess.Popen([binary, '--mcp', 'headless'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=self.log,
                                  env=dict(os.environ, **fv.ENGINE_ENV, CONCAT_MCP_ROOTS=self.root, HOME=base + '/home'))
        self._id = 0
        self.project()


def sample_mask(cat, raw, weight, italic, text):
    """清单按引擎的规矩画出来的样张 → 字形蒙版"""
    png = cat.render_sample(raw, weight, text, px=80, italic=italic, max_w=3000)
    if png is None:
        return None
    m = Image.open(io.BytesIO(png)).getchannel('A').point(lambda v: 255 if v > 128 else 0)
    bb = m.getbbox()
    return m.crop(bb) if bb else None


def lines_runs(m):
    """一张字的蒙版 → 按行切开，每行再按竖向空白切成一个个字形"""
    if m is None:
        return []
    px, w, h = m.load(), m.width, m.height
    rows = [any(px[x, y] for x in range(w)) for y in range(h)]
    out, start = [], None
    for y, on in enumerate(rows + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            band = m.crop((0, start, w, y))
            out += fv.runs(band.crop(band.getbbox()))
            start = None
    return out


def check(ok, label, detail=''):
    print('%s %s%s' % ('PASS' if ok else 'FAIL', label, (' — ' + detail) if detail else ''), flush=True)
    if not ok:
        failures.append('%s — %s' % (label, detail))
    return ok


def one_engine(ver, binary):
    print('\n=========== 引擎 %s（%s）' % (ver, binary), flush=True)
    work = '/tmp/fontverify-mac-cache-' + ver
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    t1 = time.time()
    name, version = fc.learn_default(binary, work, timeout=120)
    probe_s = time.time() - t1
    t1 = time.time()
    again = fc.learn_default(binary, work)
    cached = os.path.isfile(os.path.join(work, fc.DEFAULT_CACHE))
    check(bool(name) and again == (name, version) and cached and not os.path.exists(os.path.join(work, 'font-probe')),
          '问引擎它的默认字体：%r（引擎 %s）；第一次 %.1f 秒，再问读记录 %.2f 秒' % (name, version, probe_s, time.time() - t1))
    if not name:
        return
    cat = fc.Catalog(engine_binary=binary).build()
    cat.cache_dir = work
    cat.set_default(name, version)
    print('清单：%d 张字面 %d 个族；目录 %s' % (len(cat._lenders), len(cat.families), cat._dirs), flush=True)
    default, fallback = cat.default_family(), cat.fallback_family()
    print('默认字体由 %s 画；不认识的名字由 %s 画；下拉「默认」项 %s' % (
        default.family if default else None, fallback.family if fallback else None, json.dumps(cat.default_labels(), ensure_ascii=False)))
    check(version == ver and cat.resolve('Synonym') == (fc.ENGINE_DEFAULT, 'ok') and cat.resolve(name)[1] == 'default',
          '引擎版本对得上；停用的名字对到内嵌的 %s；引擎存的默认名字算「默认」' % fc.ENGINE_DEFAULT,
          '%s / %s / %s' % (version, cat.resolve('Synonym'), cat.resolve(name)))

    # (标签, 文字, fontFamily 原样, 字重, 斜体, 逐字比 g / 整行比 w)
    cases = [('默认 西文', 'A g 1', '', 400, False, 'g'), ('默认 西文粗', 'A g 1', '', 700, False, 'g'),
             ('默认 汉字', '永 日', '', 400, False, 'g'), ('默认 汉字粗', '永 日', '', 700, False, 'g'),
             ('不认识 西文', 'A g 1', 'NoSuchFont', 700, False, 'g'), ('不认识 汉字', '永 日', 'NoSuchFont', 400, False, 'g'),
             ('不认识 斜体', 'A g', 'NoSuchFont', 400, True, 'g'),
             ('停用名 Helvetica Neue', 'A g', 'Helvetica Neue', 400, False, 'g'),
             ('停用名 Synonym', 'A g', 'Synonym', 700, False, 'g'),
             ('引号和空格 " Arial "', 'A g', ' " Arial " ', 700, False, 'g')]
    has = lambda f: f in cat.families
    if has('Arial'):
        cases += [('Arial 常规', 'A g 1', 'Arial', 400, False, 'g'), ('Arial 粗体', 'A g 1', 'Arial', 700, False, 'g'),
                  ('Arial 斜体', 'A g', 'Arial', 400, True, 'g'), ('Arial + 汉字', 'A永', 'Arial', 700, False, 'g')]
    for cjk in CJK:
        if not has(cjk):
            continue
        cases.append((cjk + ' 常规', '永 日 A', cjk, 400, False, 'g'))
        miss = next((c for c in RARE if not cat.families[cjk].covers(ord(c))
                     and any(f.covers(ord(c)) for f in cat.families.values())), None)
        if miss:
            cases.append((cjk + ' 缺的字 ' + miss, '永' + miss, cjk, 700, False, 'w'))
    api = cat.api_list()
    check(not any(f['family'].startswith('.') for f in api['families']),
          '下拉里没有 macOS 的内部字体（族名以点开头的那几十个）', str([f['family'] for f in api['families'] if f['family'].startswith('.')][:5]))
    eng = Engine(binary)
    try:
        for label, text, raw, weight, italic, mode in cases:
            whole = mode == 'w'
            theirs = fv.mask_of(eng.shot(text, raw, weight, italic, size=0.3 if whole else 0.4, px=800))
            mine = sample_mask(cat, raw, weight, italic, text)
            a = [theirs] if whole else lines_runs(theirs)
            b = [mine] if whole else lines_runs(mine)
            sims = [fv.iou(x, y) for x, y in zip(a, b)]
            # 逐字比：两边切出的段数要一样、不少于字数（笔画断开的字两边都会多切出一段），再一段一段比
            want = 1 if whole else len([c for c in text if not c.isspace()])
            fam, own, _status = cat._font_for(raw, weight, italic)
            plan = cat.cast(fam, text, weight, italic, own) if fam is not None else []
            who = ' '.join('%s←%s%s' % (ch, f['family'] if f else '无', '' if how == 'own' else '(' + how + ')')
                           for ch, f, how in plan if not ch.isspace())
            check(len(a) == len(b) and len(a) >= want and sims and min(sims) >= (LINE_CUT if whole else GLYPH_CUT),
                  '%s（%s）' % (label, '整行比' if whole else '逐字比'),
                  '引擎 %d / 样张 %d 段，相似度 %s；清单说 %s' % (len(a), len(b), ' '.join('%.2f' % s for s in sims) or '—', who))
    finally:
        eng.p.terminate()
        shutil.rmtree(eng.base, ignore_errors=True)


def main():
    engines = []
    for arg in sys.argv[1:]:
        if '=' not in arg:
            sys.exit('参数写成 版本=引擎路径，例如 0.2.9=/path/to/concat')
        ver, path = arg.split('=', 1)
        engines.append((ver, path))
    if not engines:
        engines = [('安装的', p) for p in DEFAULT_ENGINES if os.path.isfile(p)]
        if not engines:
            sys.exit('没找到 Concat 引擎（/Applications/Concat.app），用 参数指定')
    for ver, binary in engines:
        if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
            sys.exit('引擎不存在或不能执行：%s' % binary)
        one_engine(ver, binary)
    print('\n==== 对不上的：%d 处' % len(failures))
    for f in failures:
        print('  ' + f)
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
