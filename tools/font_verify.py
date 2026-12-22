#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字体核实：清单（app/font_catalog.py）说的和剪辑引擎实际画出来的是不是一回事。
在成品镜像的一次性容器里跑（python3、引擎、系统字体都在镜像里）：

    python3 font_verify.py [--out /out] [--quick]

查这些（每一条都有硬断言，任何一条不过退出码就是 1）：
  1 环境：fonts.conf 相对系统原版只多排最前的一行目录、排最前面的两张思源黑体字面（缺了就用 install_first
    现取，记下花了多久）、打包字体的位置和数量、授权文件；镜像里没有引擎会当成「无衬线」通用字体的那几款；
    问引擎它的默认字体（存的是 Hanken Grotesk、答案记在缓存里）、下拉「默认」项的文字、停用的名字
  2 引擎认每个字体：下拉里的每个字体、每一档字重，选它画出来的样子和拿同一个字体文件直接渲染对得上，
    和别的字体对不上（不是退回了别的字体）；引擎内嵌的族和允许名单对得上
  3 缺的字由谁来画：每个字体 × 字重 × 正体/斜体 × 一批测试字——
      清单说「字体自己有」的：引擎画的必须是它自己的字形
      清单说「借某个字体」的：引擎画的必须和显式选那个字体画出来的一样
  4 简体写法：日文字面和简体字面写法不同的字，缺字借到的是简体的
  5 表情是彩色的；不认识的字体名落到第一个登记的字面，不落到花字体上；停用的名字画成内嵌的 Hanken Grotesk
  6 界面用的样张在真实字体上画得出来（引擎不认识的名字照兜底的字体画）；缺字提示和引擎一致

Mac、Windows 上引擎是机器上自己装的（版本不受控，默认字体名随版本变），那边的对照脚本是另一份：
qa 目录里的 mac_model_check.py（0.2.8、0.2.9 两个引擎各 26 项）。

比图的方法（尺子）：把图裁到字形为止、二值化、按高度归一，算交并比；像的再按比例（±8%）和对齐（±6 像素）
小范围搜索取最大。2026-12-13 踩过的坑都写在这里：
  · 引擎把画好的标题缓存在 ~/.local/share/app.concat.editor/titles，键只有标题样式、不含字体环境——
    每个引擎实例必须各用一份 HOME（见 Engine），否则改了字体环境之后拿到的还是旧图
  · 内嵌字体都是从同一个文件里抠出来的，「字面序号」都是 -1：参照图的缓存键必须带抠出来的文件路径
"""
import hashlib
import io
import json
from bisect import bisect_right
import os
import shutil
import subprocess
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET

sys.path.insert(0, os.environ.get('LUNA_APP', '/app'))
import font_catalog as fc  # noqa: E402
from PIL import Image, ImageChops, ImageDraw  # noqa: E402

ARGS = sys.argv[1:]
OUT = ARGS[ARGS.index('--out') + 1] if '--out' in ARGS else '/out'
QUICK = '--quick' in ARGS
DISTRO_CONF = os.environ.get('LUNA_DISTRO_CONF', '/work/fonts.conf.distro')
REPORT = {'checks': [], 'failures': [], 'stats': {}}


def check(name, ok, detail=''):
    REPORT['checks'].append({'name': name, 'ok': bool(ok), 'detail': detail})
    if not ok:
        REPORT['failures'].append('%s: %s' % (name, detail))
    print('%s %s%s' % ('PASS' if ok else 'FAIL', name, (' — ' + detail) if detail else ''), flush=True)
    return ok


def info(section):
    print('\n---- %s（%.0f 秒）' % (section, time.time() - T0), flush=True)


# ---------------------------------------------------------------- 引擎

_engines = [0]
ENGINE_ENV = {}          # 诊断时给引擎进程加的环境变量


class Engine(object):
    """一个 concat --mcp headless 进程（JSON-RPC over stdio），每 40 张图换一个工程。
    每个实例用自己的临时目录，HOME 也各自一份：引擎把画好的标题缓存在
    ~/.local/share/app.concat.editor/titles，键只有标题样式、不含字体环境——共用的话，改了字体之后后起的引擎
    拿到的还是旧图（2026-12-13 实测，为此白做了一下午变体实验）"""

    def __init__(self):
        _engines[0] += 1
        base = '/tmp/fontverify%d' % _engines[0]
        shutil.rmtree(base, ignore_errors=True)
        os.makedirs(base + '/root')
        os.makedirs(base + '/home')
        self.root, self.n, self.k, self.base = base + '/root', 0, 0, base
        self.log = open(base + '/engine.log', 'ab')
        self.p = subprocess.Popen(['/usr/bin/concat', '--mcp', 'headless'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=self.log,
                                  env=dict(dict(os.environ, **ENGINE_ENV), CONCAT_MCP_ROOTS=self.root, HOME=base + '/home'))
        self._id = 0
        self.project()

    def rpc(self, method, params=None):
        self._id += 1
        msg = {'jsonrpc': '2.0', 'id': self._id, 'method': method}
        if params is not None:
            msg['params'] = params
        self.p.stdin.write((json.dumps(msg) + '\n').encode())
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError('引擎退出了，见 ' + self.base + '/engine.log')
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get('id') == self._id:
                return m

    def tool(self, name, args):
        m = self.rpc('tools/call', {'name': name, 'arguments': args})
        res = m.get('result') or {}
        text = '\n'.join(c.get('text', '') for c in res.get('content', []) if c.get('type') == 'text')
        if res.get('isError') or 'error' in m:
            raise RuntimeError('%s: %s' % (name, text[:300]))
        try:
            return json.loads(text)
        except ValueError:
            return None

    def project(self):
        self.k += 1
        name = 'p%d' % self.k
        self.tool('project_create', {'location': self.root, 'name': name})
        self.path = self.root + '/' + name
        tid = None
        for _try in range(10):
            tl = self.tool('timeline_read', {'path': self.path}) or {}
            ts = tl.get('timelines') or []
            tid = ts[0].get('id') if ts else ((tl.get('timeline') or {}).get('id') or tl.get('id'))
            if tid:
                break
            time.sleep(0.3)
        self.tool('timeline_background', {'path': self.path, 'timelineId': tid, 'background': {'kind': 'color', 'color': '#000000'}})
        self.in_project = 0

    def shot(self, text, family, weight, italic=False, size=0.6, px=640):
        """一个标题（黑底白字、不描边不投影），返回裁到字形为止的 RGB 图；什么都没画出来返回 None。
        size 是字号（画面高的几分之几），px 是画面边长——笔画密的字（龘靐）要大一点才画得清楚"""
        if self.in_project >= 40:
            self.project()
        st = {'content': text, 'fontSize': size, 'color': '#ffffff', 'strokeWidth': 0, 'shadow': False,
              'fontWeight': weight, 'italic': bool(italic)}
        if family:
            st['fontFamily'] = family
        t = 1.0 + self.in_project
        self.in_project += 1
        self.tool('title_add', {'path': self.path, 'start': t, 'duration': 1, 'above': True, 'style': st})
        out = '%s/f%d.png' % (self.root, self.n)
        self.n += 1
        self.tool('preview_frame', {'path': self.path, 'time': t + 0.5, 'width': px, 'height': px, 'output': out})
        im = Image.open(out).convert('RGB')
        os.remove(out)
        bb = im.convert('L').point(lambda v: 255 if v > 24 else 0).getbbox()
        return im.crop(bb) if bb else None


# ---------------------------------------------------------------- 比图的尺子

H = 220


def mask_of(im):
    """RGB 图 → 字形蒙版（亮度 > 128 的算字），裁到字为止"""
    if im is None:
        return None
    m = im.convert('L').point(lambda v: 255 if v > 128 else 0)
    bb = m.getbbox()
    return m.crop(bb) if bb else None


def _fit(m, h):
    return m.resize((max(1, int(round(m.width * h / m.height))), h), Image.BILINEAR).point(lambda v: 255 if v > 128 else 0)


def _area(m):
    return m.histogram()[255]


def _iou_at(a, b, dx, dy):
    w, h = max(a.width, b.width) + abs(dx) + 2, max(a.height, b.height) + abs(dy) + 2
    ca = Image.new('L', (w, h), 0)
    ca.paste(a, (1, 1))
    cb = Image.new('L', (w, h), 0)
    cb.paste(b, (1 + dx, 1 + dy))
    inter = ImageChops.multiply(ca, cb).histogram()[255]
    return inter / float(_area(a) + _area(b) - inter) if inter else 0.0


def _canvas(m, w, h, x, y):
    c = Image.new('L', (w, h), 0)
    c.paste(m, (x, y))
    return c


def iou(a, b, h=H):
    """两张蒙版的交并比。按高度归一后直接比；已经挺像（不低于 0.7）的再按比例（±8%）和对齐（±6 像素）小范围
    搜索取最大——借来的字形按所选字体的字号排，和显式选那个字体时的大小差几个百分点。不像的不搜，省时间"""
    if a is None or b is None:
        return 0.0
    a = _fit(a, h)
    area = _area(a)
    w, hh = a.width + 8, a.height + 8
    ca = _canvas(a, w, hh, 4, 4)
    best = 0.0
    for scale in (1.0, 0.96, 1.04, 0.92, 1.08):
        b2 = _fit(b, int(round(h * scale)))
        b_area = _area(b2)
        for dx, dy in ((0, 0), (-3, 0), (3, 0), (-6, 0), (6, 0), (0, -3), (0, 3)):
            inter = ImageChops.multiply(ca, _canvas(b2, w, hh, 4 + dx, 4 + dy)).histogram()[255]
            best = max(best, inter / float(area + b_area - inter) if inter else 0.0)
        if scale == 1.0 and best < 0.70:
            return best
    return best


def runs(m):
    """一行字的蒙版 → 按竖向空白切开的一个个字形（每一段再裁到自己的墨迹为止，不然矮的字被按整行的高度归一）"""
    if m is None:
        return []
    w, h = m.size
    px = m.load()
    out, start = [], None
    for x in range(w):
        ink = any(px[x, y] for y in range(h))
        if ink and start is None:
            start = x
        elif not ink and start is not None:
            out.append(_tight(m.crop((start, 0, x, h))))
            start = None
    if start is not None:
        out.append(_tight(m.crop((start, 0, w, h))))
    return out


def _tight(m):
    bb = m.getbbox()
    return m.crop(bb) if bb else None


_pil_cache = {}


def pil_text(cat, face, text):
    """用清单找到的那个字体文件（和字面）直接渲染一段文字。键带抠出来的文件路径：内嵌字面的序号都是 -1"""
    path, index = cat._font_path(face)
    key = (id(cat), path, index, text)
    if key not in _pil_cache:
        font = cat._font(face, 300)[0]
        img = Image.new('L', (900 + 300 * len(text), 900), 0)
        ImageDraw.Draw(img).text((300, 300), text, fill=255, font=font)
        bb = img.point(lambda v: 255 if v > 128 else 0).getbbox()
        _pil_cache[key] = img.crop(bb) if bb else None
    return _pil_cache[key]


def colour_pixels(im):
    if im is None:
        return 0
    hsv = im.convert('HSV').split()
    return sum(1 for s, v in zip(hsv[1].getdata(), hsv[2].getdata()) if s > 60 and v > 90)


def strip_ours(lines):
    """我们带的 fonts.conf（逐行）去掉文件头说明里多的一行、排最前面的目录和它的注释 → 系统原版"""
    i = next(n for n, line in enumerate(lines) if 'luna-sync：' in line)
    assert lines[i - 1] == '<!--'
    j = next(n for n in range(i, len(lines)) if lines[n].startswith('<dir>'))
    assert lines[j] == '<dir>%s</dir>' % fc.FIRST_DIR
    assert lines[2] == '<!-- /etc/fonts/fonts.conf file to configure system font access'
    return lines[:2] + [lines[2] + ' -->'] + lines[4:i - 1] + lines[j + 1:]


# ---------------------------------------------------------------- 正文

T0 = time.time()


def main():
    os.makedirs(OUT, exist_ok=True)

    # ---- 1 环境
    info('1 环境')
    conf = open('/etc/fonts/fonts.conf', encoding='utf-8').read()
    dirs = [(d.text or '').strip() for d in ET.fromstring(conf.encode()).findall('dir')]
    check('fonts.conf 第一项目录是 ' + fc.FIRST_DIR, dirs[:2] == [fc.FIRST_DIR, '/usr/share/fonts'], str(dirs))
    if os.path.isfile(DISTRO_CONF):
        distro = open(DISTRO_CONF, encoding='utf-8').read().split('\n')
        same = strip_ours(conf.split('\n')) == distro
        check('fonts.conf 和 ubuntu:24.04 原版比，只多文件头的说明和排最前面的那一行目录', same, '' if same else DISTRO_CONF)
    else:
        check('fonts.conf 和系统原版逐行比（没找到原版文件 %s）' % DISTRO_CONF, False, '参照文件没挂进来')
    there = [os.path.isfile(os.path.join(fc.FIRST_DIR, f[1])) for f in fc.FIRST_FACES]
    if not all(there):
        t1 = time.time()
        made = fc.install_first()
        check('install_first 现取两张字面', len(made) == 2, '%s，%.1f 秒' % ([os.path.basename(p) for p in made], time.time() - t1))
    sizes = {f[1]: os.path.getsize(os.path.join(fc.FIRST_DIR, f[1])) for f in fc.FIRST_FACES if os.path.isfile(os.path.join(fc.FIRST_DIR, f[1]))}
    check('排最前面的两张思源黑体字面在', len(sizes) == 2 and all(v > 10 << 20 for v in sizes.values()), json.dumps(sizes))
    t1 = time.time()
    again = fc.install_first()
    dt = time.time() - t1
    check('install_first 重复调用不动已有的', again == [], '%s，%.2f 秒' % (again, dt))
    REPORT['stats']['install_first again seconds'] = round(dt, 3)
    bundled = sorted(f for f in os.listdir('/usr/local/share/fonts/luna') if f.endswith('.ttf'))
    check('打包字体在 /usr/local/share/fonts/luna，10 个', len(bundled) == 10 and not os.path.exists('/usr/share/fonts/truetype/luna'), str(bundled))
    lic = os.listdir('/usr/share/doc/luna-sync-fonts')
    check('授权文件 9 份', len([f for f in lic if f.lower().endswith(('-ofl.txt', '-copyright.txt'))]) == 9, str(lic))

    # ---- 清单
    cat = fc.Catalog(engine_binary='/usr/bin/concat').build()
    cat.cache_dir = os.path.join(OUT, 'cache')
    tier0 = sorted({(e['family'], e['weight']) for e in cat._lenders if e['tier'] == 0})
    check('清单里登记在最前的是思源黑体简体字面（常规、粗体）', tier0 == [('Noto Sans CJK SC', 400), ('Noto Sans CJK SC', 700)], str(tier0))
    sys_tier = [e['tier'] for e in cat._lenders if e['face']['path'].startswith('/usr/share/fonts/opentype')]
    bundled_tier = [e['tier'] for e in cat._lenders if e['face']['path'].startswith('/usr/local/share/fonts/luna')]
    check('系统字体排在打包字体前面，引擎内嵌的最后', sys_tier and bundled_tier and max(sys_tier) < min(bundled_tier),
          '%s < %s' % (sorted(set(sys_tier)), sorted(set(bundled_tier))))
    in_bin = {f['family'] for f in fc.scan_engine('/usr/bin/concat')}
    check('允许名单里的每个族引擎程序里都有（%d 个）' % len(fc.ENGINE_FAMILIES), fc.ENGINE_FAMILIES <= in_bin,
          str(sorted(fc.ENGINE_FAMILIES - in_bin)))
    from_bin = {e['family'] for e in cat._lenders if e['face']['index'] < 0}
    check('清单里算作引擎内嵌的只有允许名单里的', from_bin <= fc.ENGINE_FAMILIES and from_bin == fc.ENGINE_FAMILIES, str(sorted(from_bin ^ fc.ENGINE_FAMILIES)))
    # 引擎找字体名的顺序是：按名字找 → 找「无衬线」这一类的通用字体 → 库里第一个字面。我们带的那套 fontconfig 配置里，
    # 通用字体最后落到下面这几款，镜像里都没装——所以不认识的名字才落到第一个登记的字面。哪天镜像里有了，这条规则就得重新核
    generic = {'Arial', 'FreeSans', 'DejaVu LGC Sans', 'Noto Sans', 'Roya', 'Nachlieli'} & set(cat.families)
    check('镜像里没有引擎会当成「无衬线」通用字体的那几款（Arial、FreeSans……）', not generic, str(sorted(generic)))

    # 问引擎它的默认字体（正式运行时服务启动后在后台做）：0.2.9 起它存的是 Hanken Grotesk，0.2.8 存的是 "Cabinet Grotesk"，
    # 所以不写死。答案按引擎文件记在 cache_dir，第二次不再起引擎
    t1 = time.time()
    name, version = fc.learn_default('/usr/bin/concat', os.path.join(OUT, 'cache'))
    probe_s = time.time() - t1
    t1 = time.time()
    again = fc.learn_default('/usr/bin/concat', os.path.join(OUT, 'cache'))
    check('问引擎它的默认字体：存的是 %r（引擎 %s）；第一次 %.1f 秒，再问读记录 %.2f 秒' % (name, version, probe_s, time.time() - t1),
          (name, version) == (fc.ENGINE_DEFAULT, '0.2.9') and again == (name, version)
          and not os.path.exists(os.path.join(OUT, 'cache', 'font-probe')), '')
    REPORT['stats']['engine default probe seconds'] = round(probe_s, 2)
    cat.set_default(name, version)
    labels = cat.default_labels()
    check('默认字体：引擎存进工程的名字算「默认」；下拉「默认」那一项的文字照这台机器的实际情况',
          cat.is_default(name) and cat.is_default(' "%s" ' % name) and cat.api_list()['default'] == fc.ENGINE_DEFAULT
          and labels == {'zh': '默认（思源黑体 / Hanken Grotesk）', 'en': 'Default (Noto Sans CJK SC / Hanken Grotesk)'},
          json.dumps(labels, ensure_ascii=False))
    check('引擎停用的名字（Helvetica Neue、Synonym）对到内嵌的 Hanken Grotesk，不列进下拉',
          cat.resolve('Helvetica Neue') == (fc.ENGINE_DEFAULT, 'ok') and cat.resolve('"Synonym"') == (fc.ENGINE_DEFAULT, 'ok')
          and cat.is_retired('Synonym') and not any(f['family'] in fc.ENGINE_RETIRED for f in cat.api_list()['families']), '')

    def face_for(fam, code, weight, italic):
        """这个族自己画 code 时引擎用的那张字面（清单的两步模型：主字面画得了才算自己画），画不了返回 None"""
        return cat.own_face(fam, code, weight, italic)

    def rival_face(fam, code, weight, italic):
        """别的族拿来比的那张字面：它的主字面，画不了这个字就不比"""
        face = fam.face(weight, italic)
        return face if face is not None and fc._in(face['ranges'], code) else None

    eng = Engine()
    cache = {}

    def crop(text, family, weight, italic):
        """引擎画的一张图（带缓存）。画面 640 宽，字太大会被裁掉（Frijole 的「Ag」就是）：裁到了就缩小字号重画"""
        key = (text, family, weight, italic)
        if key not in cache:
            im, size = eng.shot(text, family, weight, italic), 0.6
            while (im is None or im.width >= 636) and size > 0.2:
                size /= 1.5
                im = eng.shot(text, family, weight, italic, size=round(size, 3))
            cache[key] = im
        return cache[key]

    _pair = {}

    def pair_sim(text, a_face, b_face):
        """两张字面写这段字的样子有多像（直接渲染，不经过引擎）。标点、简单的字、思源黑体的各地字面常常几乎一样"""
        key = (text,) + cat._font_path(a_face) + cat._font_path(b_face)
        if key not in _pair:
            _pair[key] = iou(pil_text(cat, a_face, text), pil_text(cat, b_face, text))
        return _pair[key]

    def same_shape(text, a_face, b_face, cut=0.85):
        return pair_sim(text, a_face, b_face) >= cut

    def rival_beats(mine, other, pair):
        """引擎画的这张图，「像别的字体」是不是超过了「这两个字体的这个字本来就有的相似度」所能解释的。
        只要求「比最像的别的字体高出一截」不行：省略号、破折号在哪家字体里都长得差不多（2026-12-13 完整版
        核实标出 16 处，全是这一类）"""
        return other > max(mine, pair) + 0.08

    # ---- 2 引擎认每个字体
    info('2 引擎认每个字体')
    api = cat.api_list()
    for g in api['groups']:
        print('  [%s] %s' % (g['zh'], ' | '.join(x['family'] for x in api['families'] if x['group'] == g['id'])), flush=True)
    REPORT['stats']['dropdown'] = {g['zh']: [x['family'] for x in api['families'] if x['group'] == g['id']] for g in api['groups']}
    check('下拉里没有引擎不认的 Cantarell', 'Cantarell' not in cat.families and 'Cantarell' not in {f['family'] for f in api['families']}, '')
    check('DejaVu Sans 不列在「表情」里（它只有几个单色的象形符号）',
          'DejaVu Sans' in cat.families and cat.families['DejaVu Sans'].group != 'emoji',
          cat.families['DejaVu Sans'].group if 'DejaVu Sans' in cat.families else '清单里没有 DejaVu Sans')
    def recognize(name, own, text, w, italic):
        """显式选 name 让引擎画 text：(和它自己字形的交并比, 最像的别的字体, 那个交并比, 参与比较的别的字体数)。
        和它写得几乎一样的字体（思源黑体的各地字面）不参与——分不出来"""
        m = mask_of(crop(text, name, w, italic))
        mine = iou(m, pil_text(cat, own, text))
        rivals = {}
        for o in cat.families:
            if o == name or cat.families[o].emoji or any(not cat.families[o].covers(ord(c)) for c in text):
                continue
            of = rival_face(cat.families[o], ord(text[0]), w, italic)
            if of is not None and not same_shape(text, own, of):
                rivals[o] = (iou(m, pil_text(cat, of, text)), pair_sim(text, own, of))
        best = max(rivals, key=lambda o: rivals[o][0]) if rivals else None
        return mine, best, rivals

    todo = [(x['family'], x['weights']) for x in api['families']] + [(fc.ENGINE_DEFAULT, cat.families[fc.ENGINE_DEFAULT].weights)]
    rec_bad, rec_rows, seen, keep = [], [], set(), []
    t1 = time.time()
    for name, weights in todo:
        if name in seen:
            continue
        seen.add(name)
        fam = cat.families[name]
        if fam.emoji:
            continue                                   # 表情是位图，另查颜色
        text = '永' if fam.han else 'Ag' if fam.covers(ord('g')) else 'A'
        slanted = any(e['slant'] for e in cat._lenders if e['family'] == name)
        passes = [(w, False) for w in weights] + ([(fc.pick_weight(weights, 400), True)] if slanted else [])
        for w, italic in passes:
            own = face_for(fam, ord(text[0]), w, italic)
            if own is None:
                rec_bad.append('%s %s%s：清单说它画不了「%s」' % (name, w, ' 斜体' if italic else '', text))
                continue
            mine, best, rivals = recognize(name, own, text, w, italic)
            other = rivals[best][0] if best else 0.0
            ok = mine >= 0.75 and (best is None or not rival_beats(mine, other, rivals[best][1]))
            rec_rows.append((name, w, italic, text, mine, best, other if best else None, len(rivals)))
            if not ok:
                rec_bad.append('%s %s%s「%s」：引擎画的和它自己的字形对不上（%.3f%s）' % (
                    name, w, ' 斜体' if italic else '', text, mine, ('；最像 %s %.3f' % (best, other)) if best else ''))
                keep.append(('%s %s%s' % (name, w, ' 斜体' if italic else ''), crop(text, name, w, italic), pil_text(cat, own, text)))
    check('下拉里每个字体引擎都认：%d 个字体 %d 行（%d 行有能分辨的别的字体），%.0f 秒' % (
        len(seen), len(rec_rows), sum(1 for r in rec_rows if r[7]), time.time() - t1), not rec_bad, '\n'.join(rec_bad))
    REPORT['stats'].update(recognized_rows=len(rec_rows), recognized_min=min(r[4] for r in rec_rows))
    print('  自己的交并比最低 %.3f；和最像的别的字体比，差距最小 %.3f' % (
        min(r[4] for r in rec_rows), min((r[4] - r[6]) for r in rec_rows if r[6] is not None)), flush=True)

    # 尺子再对一下：引擎画的和直接渲染的，换个字体就该低
    cal = []
    for fam in ('Ma Shan Zheng', 'LXGW WenKai', 'ZCOOL KuaiLe', 'Noto Sans CJK SC'):
        for ch in '永东国':
            m = mask_of(crop(ch, fam, 400, False))
            mine = iou(m, pil_text(cat, face_for(cat.families[fam], ord(ch), 400, False), ch))
            mine_face = face_for(cat.families[fam], ord(ch), 400, False)
            others = [iou(m, pil_text(cat, r, ch)) for o in
                      ('Ma Shan Zheng', 'LXGW WenKai', 'ZCOOL KuaiLe', 'Noto Sans CJK SC', 'Noto Serif CJK SC')
                      for r in [rival_face(cat.families[o], ord(ch), 400, False)] if r is not None and r is not mine_face
                      and not same_shape(ch, mine_face, r)]
            cal.append((mine, max(others) if others else 0.0))
    check('尺子：引擎画的和直接渲染对得上、和别的字体对不上', all(m >= 0.80 and m > o + 0.15 for m, o in cal),
          '同字体最低 %.3f；和别的字体比，差距最小 %.3f' % (min(m for m, _o in cal), min(m - o for m, o in cal)))

    # ---- 3 缺字由谁画
    info('3 缺字由谁画')
    RIVALS = tuple(cat.families)
    chars = list(dict.fromkeys('生日快乐旅行相机'      # 常用
                               '嗯囧喔嘛啡咖唷'        # GB 2312 之外、常用的
                               '軍龍臺灣媽愛國'        # 繁体
                               '丟亞與為醜爭京'        # 思源黑体里日文字面和简体字面写法不同
                               '龘靐𪚥㐂'             # 生僻
                               'AéñŒЖΩ한あ'          # 别的文字
                               'ǰȠءﬁﬂ'              # 只在正体或只在斜体字面里的字（DejaVu 等宽、DM Serif、Inter）
                               '😀👍🎉'              # 表情
                               '，！？…—'))           # 标点
    families = ['LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL QingKe HuangYou', 'ZCOOL KuaiLe', '站酷小薇体',
                'Zhi Mang Xing', 'Long Cang', 'Kosugi Maru', 'Noto Color Emoji', 'Noto Sans CJK SC', 'Noto Serif CJK SC',
                'Anton', 'Inter', 'DejaVu Sans', 'DejaVu Sans Mono', 'DM Serif Display', None]
    if QUICK:
        chars = list(dict.fromkeys('生嗯囧軍丟亞與龘AŒΩ한😀，ǰءﬁ'))
        families = ['Ma Shan Zheng', 'LXGW WenKai', '站酷小薇体', 'Anton', 'DejaVu Sans Mono', 'DM Serif Display', None]
    weights, italics = [400, 700], [False, True]

    def lender_key(e, weight, italic):
        return (0 if e['color'] else 1, e['slant'] != bool(italic), abs(e['weight'] - weight))

    def candidates(code, weight, italic, limit=8):
        """按引擎的规则可能被借来画这个码位的字面所属的族（排在前面的几个）"""
        rows = sorted(((lender_key(e, weight, italic), e['family']) for e in cat._lenders
                       if (lambda i: i >= 0 and e['ranges'][i][1] >= code)(bisect_right(e['starts'], code) - 1)), key=lambda r: r[0])
        out = []
        for _key, fam in rows:
            if fam not in out:
                out.append(fam)
            if len(out) >= limit:
                break
        return out

    total = own_n = borrowed_n = unknown_n = 0
    borrowed_min, own_min, own_margin = 1.0, 1.0, 1.0
    bad = []
    t1 = time.time()
    for fam in families:
        f = cat.families.get(fam) if fam else cat.families.get(fc.ENGINE_DEFAULT)
        name = fam or fc.ENGINE_DEFAULT
        for weight in weights:
            for italic in italics:
                for ch in chars:
                    if ch.isspace() or fc.is_skip_code(ord(ch)):
                        continue
                    total += 1
                    im = crop(ch, name, weight, italic)
                    own_face = face_for(f, ord(ch), weight, italic) if f is not None else None
                    if own_face is not None and not f.emoji:
                        own_n += 1
                        m = mask_of(im)
                        mine = iou(m, pil_text(cat, own_face, ch))
                        rivals = {}
                        for o in RIVALS:
                            if o == name or not cat.families[o].covers(ord(ch)) or cat.families[o].emoji:
                                continue
                            of = rival_face(cat.families[o], ord(ch), weight, italic)
                            if of is not None and not same_shape(ch, own_face, of):
                                rivals[o] = (iou(m, pil_text(cat, of, ch)), pair_sim(ch, own_face, of))
                        best = max(rivals, key=lambda o: rivals[o][0]) if rivals else None
                        own_min = min(own_min, mine)
                        if best:
                            own_margin = min(own_margin, max(mine, rivals[best][1]) - rivals[best][0])
                        if mine < 0.75 or (best and rival_beats(mine, rivals[best][0], rivals[best][1])):
                            bad.append('自己有：%s %s%s「%s」引擎画的和它自己的字形对不上（%.3f%s）' % (
                                name, weight, ' 斜体' if italic else '', ch, mine,
                                ('；最像 %s %.3f，这两个字体这个字本来就有 %.3f 像' % (best, rivals[best][0], rivals[best][1])) if best else ''))
                    else:
                        want = cat.lender(ch, weight, italic)
                        if want is None:
                            unknown_n += 1
                            continue
                        borrowed_n += 1
                        if cat.families[want].emoji:
                            continue                                # 表情：位图，另查颜色
                        m = mask_of(im)
                        cands = [o for o in candidates(ord(ch), weight, italic) if o in cat.families and not cat.families[o].emoji]
                        if want not in cands:
                            cands.append(want)
                        shape = {}
                        for o in cands:
                            # 这个字体在这个字重、倾斜下自己的字面没有这个字时，它画的也是借来的（2026-12-13「ǰ 斜体」
                            # 就是这样被误判成 DejaVu 等宽的）：不能算在它头上
                            own_its = [it for it in italics if cat.own_face(cat.families[o], ord(ch), weight, it) is not None]
                            if own_its:
                                shape[o] = max(iou(m, mask_of(crop(ch, o, weight, it))) for it in own_its)
                        best = max(shape, key=shape.get) if shape else None
                        borrowed_min = min(borrowed_min, shape.get(want, 0.0))
                        if shape.get(want, 0.0) < 0.85 or (best != want and shape[best] > shape.get(want, 0.0) + 0.04):
                            bad.append('缺字：%s %s%s「%s」清单说借「%s」（%.3f），引擎画的更像「%s」（%.3f）' % (
                                name, weight, ' 斜体' if italic else '', ch, want, shape.get(want, 0.0), best, shape.get(best, 0.0)))
    check('缺字由谁画：%d 个组合（自己有 %d、借 %d、哪个字体都没有 %d），%.0f 秒' % (total, own_n, borrowed_n, unknown_n, time.time() - t1),
          not bad, '\n'.join(bad[:40]) + ('\n……共 %d 处' % len(bad) if len(bad) > 40 else ''))
    REPORT['stats'].update(combos=total, own=own_n, borrowed=borrowed_n, unknown=unknown_n, bad=len(bad), shots=eng.n,
                           own_iou_min=round(own_min, 4), own_margin_min=round(own_margin, 4), borrowed_iou_min=round(borrowed_min, 4))
    print('  自己有的字：引擎画的和它自己的字形交并比最低 %.3f；「像别的字体」超出「本来就有多像」的余量最小 %.3f（要求不低于 -0.08）；'
          '借的字：和借的那个字体的交并比最低 %.3f' % (own_min, own_margin, borrowed_min), flush=True)
    for fam in ('Ma Shan Zheng', '站酷小薇体', 'LXGW WenKai'):
        for w in weights:
            for i in italics:
                parts = []
                for ch in ('囧', '軍', '丟', '龘', 'A', 'Œ', 'Ω', '😀'):
                    if cat.families[fam].covers(ord(ch)):
                        parts.append('「%s」自己' % ch)
                    else:
                        lender = cat.lender(ch, w, i)
                        parts.append('「%s」→%s' % (ch, cat.families[lender].label if lender else '—'))
                print('  借字 %s %s%s：%s' % (cat.families[fam].label, w, ' 斜体' if i else '', '  '.join(parts)), flush=True)

    # ---- 3b 一行里沿用前面借的字面
    info('3b 一行里沿用前面借的字面')

    def nearest_face(code, weight, italic):
        e = cat._nearest(code, weight, italic)
        return e['face'] if e else None

    seq_bad, seq_ok, seq_skip, seen_pairs = [], 0, 0, set()
    seq_rows = []
    t1 = time.time()
    for fam_name in ['Ma Shan Zheng', '站酷小薇体', 'DejaVu Sans Mono', 'DM Serif Display', None]:
        fam = cat.families.get(fam_name) if fam_name else cat.families.get(fc.ENGINE_DEFAULT)
        name = fam_name or fc.ENGINE_DEFAULT
        for weight, italic in ((400, False), (400, True), (700, True)):
            own = fam.face(weight, italic)
            # 只用从左到右、自己一个字一个形的文字：阿拉伯文这类引擎会重排顺序，组合符号跟着前一个字走，都不在这里比
            miss = [ch for ch in chars if not ch.isspace() and not fc.is_skip_code(ord(ch)) and not fc.joins(ch)
                    and unicodedata.bidirectional(ch) in ('L', 'ON')
                    and (own is None or not fc._in(own['ranges'], ord(ch)))]
            for x in miss:
                fx = nearest_face(ord(x), weight, italic)
                if fx is None:
                    continue
                for y in miss:
                    fy = nearest_face(ord(y), weight, italic)
                    # 要一对有区分度的：y 单独放在开头借的是另一张字面，而 x 借来的那张也能画 y；两张字面画的 y 还得分得开
                    if y == x or fy is None or fy is fx or not fc._in(fx['ranges'], ord(y)) or pair_sim(y, fx, fy) >= 0.85:
                        continue
                    if (name, weight, italic, fx['family'], fy['family']) in seen_pairs:
                        continue
                    seen_pairs.add((name, weight, italic, fx['family'], fy['family']))
                    for text in (x + y, x + ' ' + y):
                        plan = [(c, f) for c, f, how in cat.cast(fam, text, weight, italic) if not c.isspace()]
                        rs = runs(mask_of(eng.shot(text, name, weight, italic, size=0.28)))
                        if len(rs) != len(plan):
                            seq_skip += 1                 # 相邻的字墨迹连在一起，拆不开
                            continue
                        line = []
                        for (c, face), r in zip(plan, rs):
                            mine = iou(r, pil_text(cat, face, c))
                            ok = mine >= 0.80
                            if c == y:
                                ok = ok and (face is fy or mine > iou(r, pil_text(cat, fy, c)) + 0.08)
                            if ok:
                                seq_ok += 1
                            else:
                                seq_bad.append('%s %s%s「%s」第%d个字「%s」清单说用「%s」（%.3f）%s' % (
                                    name, weight, ' 斜体' if italic else '', text, [c0 for c0, _f in plan].index(c) + 1, c,
                                    face['family'], mine, '' if c != y else '，单独放时是「%s」%.3f' % (fy['family'], iou(r, pil_text(cat, fy, c)))))
                            line.append('%s→%s %.3f' % (c, face['family'], mine))
                        seq_rows.append('%s %s%s「%s」：%s' % (name, weight, ' 斜体' if italic else '', text, '  '.join(line)))
                    if len(seen_pairs) >= 36:
                        break
                if len(seen_pairs) >= 36:
                    break
            if len(seen_pairs) >= 36:
                break
        if len(seen_pairs) >= 36:
            break
    check('一行里沿用前面借的字面：%d 对有区分度的组合、%d 个字形，%.0f 秒' % (len(seen_pairs), seq_ok, time.time() - t1),
          len(seen_pairs) >= 6 and not seq_bad, '\n'.join(seq_bad[:30]))
    REPORT['stats'].update(sequence_pairs=len(seen_pairs), sequence_glyphs=seq_ok, sequence_bad=len(seq_bad), sequence_undeletable=seq_skip)
    for row in seq_rows[:14]:
        print('  ' + row, flush=True)

    # ---- 4 简体写法
    info('4 简体写法')
    sc = face_for(cat.families['Noto Sans CJK SC'], 0x6C38, 400, False)
    jp = face_for(cat.families['Noto Sans CJK JP'], 0x6C38, 400, False)
    diff = [ch for ch in '丟亞與為醜爭京軍龍臺灣媽愛國直真者角'
            if cat.families['Noto Sans CJK SC'].covers(ord(ch)) and cat.families['Noto Sans CJK JP'].covers(ord(ch))
            and iou(pil_text(cat, sc, ch), pil_text(cat, jp, ch)) < 0.80]
    check('找得到日文字面和简体字面写法明显不同的测试字', len(diff) >= 4, ''.join(diff))
    res, detail = [], []
    for ch in diff:
        for fam in ('Ma Shan Zheng', '站酷小薇体', 'ZCOOL KuaiLe'):
            if cat.families[fam].covers(ord(ch)):
                continue
            m = mask_of(crop(ch, fam, 400, False))
            a, c = iou(m, mask_of(crop(ch, 'Noto Sans CJK SC', 400, False))), iou(m, mask_of(crop(ch, 'Noto Sans CJK JP', 400, False)))
            res.append(a >= 0.85 and a > c + 0.08)
            detail.append('%s「%s」简 %.3f 日 %.3f' % (cat.families[fam].label, ch, a, c))
    check('缺的字借到的是简体写法（像简体思源黑体、不像日文字面）', res and all(res), '%d 个组合，%d 个符合；%s' % (len(res), sum(res), '; '.join(detail)))

    # ---- 5 表情、不认识的字体名
    info('5 表情、不认识的字体名')
    coloured = [colour_pixels(crop(ch, 'Ma Shan Zheng', 700, False)) for ch in '😀👍🎉']
    check('表情是彩色的', all(c > 200 for c in coloured), str(coloured))
    rows = []
    for ch in '军A囧':
        for w in weights:
            m = mask_of(crop(ch, '__NoSuchFont__', w, False))
            scores = {}
            for e in cat._lenders:
                fam = e['family']
                if cat.families[fam].emoji or not cat.families[fam].covers(ord(ch)):
                    continue
                scores[fam] = max(scores.get(fam, 0.0), max(iou(m, mask_of(crop(ch, fam, ww, False))) for ww in cat.families[fam].weights))
            top = max(scores.values())
            ties = sorted(f for f, v in scores.items() if v >= top - 0.01)
            rows.append((ch, w, top >= 0.85, ties))
    check('不认识的字体名落到最先登记的思源黑体简体（写法一样的几个思源黑体变体都算），不落到花字体上',
          all(r[2] and 'Noto Sans CJK SC' in r[3] and all(f.startswith('Noto Sans') for f in r[3]) for r in rows), str(rows))

    saved = fc.ENGINE_FAMILIES
    fc.ENGINE_FAMILIES = saved | {'Cantarell'}
    try:
        raw = [e for e in fc.scan_engine('/usr/bin/concat') if e['family'] == 'Cantarell']
    finally:
        fc.ENGINE_FAMILIES = saved
    cant = [recognize('Cantarell', raw[0], 'Ag', w, False) for w in weights] if raw else []
    REPORT['stats']['Cantarell'] = [(r[0], r[1], r[2][r[1]][0]) for r in cant if r[1]]
    check('引擎不认 Cantarell（它嵌在程序里、文字库没登记：显式写它，画出来的更像别的字体）',
          bool(cant) and all(r[1] is not None and rival_beats(r[0], r[2][r[1]][0], r[2][r[1]][1]) for r in cant),
          '; '.join('自己 %.3f，最像 %s %.3f' % (r[0], r[1], r[2][r[1]][0]) for r in cant if r[1]))
    if raw:
        keep.append(('Cantarell 400（清单不列它）', crop('Ag', 'Cantarell', 400, False), pil_text(cat, raw[0], 'Ag')))
    # 停用的名字引擎画成内嵌的 Hanken Grotesk（镜像里没装 Helvetica Neue，这里量的是 Synonym 这种系统里根本没有的）：
    # 不是「不认识的名字」那条路（那会落到第一个登记的思源黑体）
    same = iou(mask_of(crop('Ag', 'Synonym', 700, False)), mask_of(crop('Ag', fc.ENGINE_DEFAULT, 700, False)))
    other = iou(mask_of(crop('Ag', 'Synonym', 700, False)), mask_of(crop('Ag', '__NoSuchFont__', 700, False)))
    check('引擎把停用的名字（Synonym）画成内嵌的 Hanken Grotesk，不是兜底的那个字面', same >= 0.90 and other < 0.70,
          '和 Hanken Grotesk 比 %.3f，和不认识的名字比 %.3f' % (same, other))

    # ---- 6 样张、缺字提示
    info('6 样张、缺字提示')
    made = []
    for fam, text, kwargs in (('Ma Shan Zheng', '生日快乐囧軍丟', {}), ('Ma Shan Zheng', '生日快乐囉', {'italic': True}),
                              ('站酷小薇体', '嗯嗯好的😀', {'weight': 700}), ('得意黑', '生日快乐龘靐', {}),
                              (None, '生日快乐 Happy 123', {}), ('龙藏手写体', '生日快乐', {}),
                              ('Inter', '生日快乐 Happy 2026', {'italic': True, 'weight': 700}),
                              ('马善政毛笔楷书', '我们的云南之旅：大理、丽江、香格里拉 2026', {}),
                              ('Anton', '生日快乐 Happy', {}), ('Cantarell', 'Hello', {})):
        png = cat.render_sample(fam, kwargs.get('weight', 400), text, px=80, italic=kwargs.get('italic', False))
        if png:
            name = 'sample_%s.png' % hashlib.md5(('%s%s%s' % (fam, text, sorted(kwargs.items()))).encode()).hexdigest()[:8]
            open(os.path.join(OUT, name), 'wb').write(png)
        made.append(bool(png))
    check('样张画得出来（10 张都存到输出目录；引擎不认的 Cantarell 照兜底的字体画）', all(made), str(made))
    # 样张是拿字体文件自己排的（Pillow），引擎是用它自己的排版画的：同一个字体、同一段文字，两边得像。
    # 逐个字比：两边的图都按竖向空白切成一个个字形，一一对应；切不开（斜体的字会叠在一起）就整行比。
    # 引擎那边字号按字的个数缩小，免得放不下折了行（2026-12-13 第一次量时中文那几张只有 0.03，就是折行了）
    # 用例里的字体要写引擎认的族名（别的字体是英文族名，站酷小薇体只有中文族名）：引擎不认的名字它不报错，
    # 直接拿最先登记的字面来画（2026-12-13 两次把名字写错，都当成样张的问题查了半天）
    look, look_rows = [], []
    for fam, text, w, it in (('Inter', 'Ag', 400, False), ('Inter', 'Ag', 700, True), ('Hanken Grotesk', 'Ag', 600, True),
                             ('Ma Shan Zheng', '生日快乐', 400, False), ('Ma Shan Zheng', '生日快乐囧', 700, False),
                             ('Anton', 'Happy', 400, False), (None, 'Happy', 400, False), ('得意黑', '生日快乐', 400, False),
                             ('DejaVu Sans Mono', 'Ag', 700, True), ('DM Serif Display', 'Ag', 400, True),
                             ('Inter', 'éñ', 700, True), ('DejaVu Sans Mono', 'ǰ', 400, True), ('Ma Shan Zheng', '囧Œ', 400, True),
                             ('Ma Shan Zheng', '生日快乐龘靐', 400, False), ('站酷小薇体', '嗯嗯好的', 700, False),
                             # 引擎不认识的名字：样张照兜底的字面画（第一个登记的，字重斜体都不跟）；停用的名字照 Hanken 画
                             ('__NoSuchFont__', 'Ag永', 700, True), ('Synonym', 'Ag', 700, False)):
        png = cat.render_sample(fam, w, text, px=80, italic=it)
        label = '%s「%s」%s%s' % (cat.check(fam, text)['label'] or '默认', text, w, ' 斜体' if it else '')
        if not png:
            look.append((label, 0.0, '画不出样张'))
            continue
        im = Image.open(io.BytesIO(png)).convert('RGBA')
        whole = im.getchannel('A').point(lambda v: 255 if v > 128 else 0)
        bb = whole.getbbox()
        mine_whole = whole.crop(bb) if bb else None
        n = len([c for c in text if not c.isspace() and not fc.is_skip_code(ord(c))])
        eng_im = eng.shot(text, fam, w, it, size=round(min(0.6, 0.9 / max(1, n)), 3), px=1280)
        theirs_whole = mask_of(eng_im)
        # 两边墨迹的段数一样就一段一段比（左右结构的字会拆成两段，两边一样拆）；不一样就整行比
        a, b = runs(mine_whole), runs(theirs_whole)
        if a and len(a) == len(b):
            score, mode = min(iou(p, q) for p, q in zip(a, b)), '逐字'
        else:
            score, mode = iou(mine_whole, theirs_whole), '整行（%d/%d 段）' % (len(a), len(b))
        look.append((label, score, mode))
        look_rows.append('%s %s %.3f' % (label, mode, score))
        if mode != '逐字':
            mine_whole.save(os.path.join(OUT, 'look_%02d_sample_mask.png' % len(look)))
            theirs_whole.save(os.path.join(OUT, 'look_%02d_engine_mask.png' % len(look)))
            print('  整行比：%s 样张 %s、引擎 %s' % (label, mine_whole.size, theirs_whole.size), flush=True)
        # 留图：左样张、右引擎
        left = Image.new('RGB', mine_whole.size, (0, 0, 0))
        left.paste(im.crop(bb).convert('RGB'), (0, 0))
        right = eng_im if eng_im is not None else Image.new('RGB', (10, 10))
        pair_img = Image.new('RGB', (left.width + right.width + 30, max(left.height, right.height) + 10), (60, 60, 90))
        pair_img.paste(left, (10, 5))
        pair_img.paste(right, (left.width + 20, 5))
        pair_img.save(os.path.join(OUT, 'look_%02d.png' % len(look)))
    check('样张和引擎画的像（同一段文字逐个字比形状，最低 0.80；拆不开的整行比，最低 0.70）',
          all(v >= (0.80 if mode == '逐字' else 0.70) for _l, v, mode in look),
          '; '.join('%s %s %.3f' % (l, m, v) for l, v, m in look))
    REPORT['stats']['sample_vs_engine'] = [[l, round(v, 4), m] for l, v, m in look]
    for row in look_rows:
        print('  ' + row, flush=True)
    gone = [ch for ch in '囧軍丟嗯' if not cat.families['Ma Shan Zheng'].covers(ord(ch))]
    chk = cat.check('马善政毛笔楷书', '生日快乐' + ''.join(gone))
    check('缺字提示：马善政毛笔楷书 + %s → 思源黑体' % ''.join(gone),
          chk['missing'] == gone and (chk['fallback'], chk['fallback_family']) == ('思源黑体', 'Noto Sans CJK SC'), json.dumps(chk, ensure_ascii=False))
    slant_ch = next((ch for ch in '囧囉喔嘛唷嗯囗' if not cat.families['Ma Shan Zheng'].covers(ord(ch))
                     and cat.families['Smiley Sans'].covers(ord(ch))), None)
    chk = cat.check('马善政毛笔楷书', '生日' + (slant_ch or '囧'), 400, italic=True)
    check('缺字提示（斜体）：马善政毛笔楷书 + %s → 得意黑（带倾斜的字面优先）' % slant_ch,
          slant_ch is not None and chk['fallback_family'] == 'Smiley Sans', json.dumps(chk, ensure_ascii=False))
    chk = cat.check('Cantarell', 'Hello')
    check('缺字提示：Cantarell 这种引擎不认的名字，接口说它对不上任何字体、由兜底的思源黑体画',
          chk['status'] == 'unknown' and chk['family'] == 'Noto Sans CJK SC' and chk['fallback'] == '',
          json.dumps(chk, ensure_ascii=False))

    # 认不对的字体留图
    for cap, im, ref in keep:
        tiles = [x for x in (im, (Image.merge('RGB', [ref.point(lambda v: 255 - v)] * 3) if ref is not None else None)) if x is not None]
        if not tiles:
            continue
        for x in tiles:
            x.thumbnail((420, 300))
        row = Image.new('RGB', (sum(x.width for x in tiles) + 20, 330), (40, 40, 40))
        x = 10
        for t in tiles:
            row.paste(t, (x, 10))
            x += t.width
        row.save(os.path.join(OUT, 'notrecognized_%s.png' % hashlib.md5(cap.encode()).hexdigest()[:8]))

    # ---- 对照图：留着亲眼看
    W, Hh, pad = 190, 190, 10
    label = cat._font(face_for(cat.families['Noto Sans CJK SC'], 0x6C38, 400, False), 15)[0]
    rows = []
    for ch in (diff[:6] + ['囧', '龘', '囉', 'A', '😀']):
        rows.append((ch, [('马善政', crop(ch, 'Ma Shan Zheng', 400, False)), ('思源简', crop(ch, 'Noto Sans CJK SC', 400, False)),
                          ('思源日', crop(ch, 'Noto Sans CJK JP', 400, False)), ('马善政 斜体', crop(ch, 'Ma Shan Zheng', 400, True)),
                          ('马善政 粗体', crop(ch, 'Ma Shan Zheng', 700, False)), ('小薇体 粗体', crop(ch, '站酷小薇体', 700, False))]))
    rec = [(name, text, w, it) for name, w, it, text, *_r in rec_rows if name in ('Anton', 'Lobster', 'Hanken Grotesk', 'Inter', 'Kosugi Maru', 'Google Sans Code') and not it][:6]
    for name, text, w, it in rec:
        rows.append((text, [('%s' % name, crop(text, name, w, it))] + [('', None)] * 5))
    sheet = Image.new('RGB', (pad + (W + pad) * 6, pad + (Hh + 22 + pad) * len(rows)), (30, 30, 30))
    d = ImageDraw.Draw(sheet)
    for r, (ch, row) in enumerate(rows):
        y = pad + r * (Hh + 22 + pad)
        for c, (cap, im) in enumerate(row):
            if im is not None:
                im.thumbnail((W, Hh))
                sheet.paste(im, (pad + c * (W + pad) + (W - im.width) // 2, y + (Hh - im.height) // 2))
        d.text((pad, y + Hh + 3), '%s   |   %s' % (cap, ' | '.join(c0 for c0, _i in row)), fill=(200, 200, 200), font=label)
    sheet.save(os.path.join(OUT, 'sheet.png'))

    eng.p.terminate()
    REPORT['stats']['seconds'] = round(time.time() - T0)
    json.dump(REPORT, open(os.path.join(OUT, 'report.json'), 'w'), ensure_ascii=False, indent=1)
    print('\n%d 项检查，%d 项不过；用时 %.0f 秒' % (len(REPORT['checks']), len(REPORT['failures']), time.time() - T0), flush=True)
    for line in REPORT['failures']:
        print('  ✗ ' + line[:600])
    sys.exit(1 if REPORT['failures'] else 0)


if __name__ == '__main__':
    main()
