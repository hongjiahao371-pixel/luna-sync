# -*- coding: utf-8 -*-
"""字体清单：这台机器上剪辑引擎实际能用的字体，以及每个字体能画哪些字。

Concat 引擎渲染文字时只认两类字体的族名：装在系统字体目录里的（照 /etc/fonts/fonts.conf 的目录列表）和它自己内嵌的；
名字要一字不差。填了别的名字（楷体、微软雅黑、PingFang SC、没装的英文字体……）它不报错，拿「最先登记的那个字面」
来画，字重也不跟。有界面的版本会提示「字体没找到」，无头模式下用户什么都看不到——「选了字体，有些字却没用上」
就是这么来的。

这里做五件事：
  1. 扫出引擎能用的全部字体（系统字体目录 + 随应用打包的 + 引擎内嵌的），读出族名、字重、倾斜、能画哪些字；
  2. 把常见的中英文字体名对到实际有的字体上（楷体 → 霞鹜文楷，微软雅黑 → 思源黑体……）；
  3. 发给引擎之前，把文字样式里的 fontFamily 换成实际可用的族名，对不上的去掉；
  4. 定下「所选字体缺的字由谁来画」：启动引擎之前把思源黑体的简体中文字面备到引擎最先扫的目录里（install_first）；
  5. 给界面用：列出字体、查一段文字里哪些字不在所选字体里、会由哪个字体来画（和引擎挑字面的规则一致）、渲染一张样张。

字体文件只读 name / cmap / OS/2 / post / fvar 这几张表，不依赖 fonttools。

引擎的规矩（Concat 0.2.9 + fontdb 0.23：读源码，再在成品镜像里用 tools/font_verify.py 让引擎逐项画出来量过，2026-12；
Mac 上 0.2.8、0.2.9 两个引擎另用 tools/font_verify_mac.py 量过）：
  · 登记：照 fonts.conf 的目录列表扫（macOS 上是 fontdb 自己定的那几个目录，见 mac_font_dirs），一个目录里按文件系统的
    顺序（不排序，机器之间不一样），最后登记内嵌的字体。没有 PostScript 名字的字体不登记。
  · 族名：首尾的引号、空格先去掉；认排版族名（nameID 16）的各种写法，没有才是老族名（nameID 1），一字不差。
    别的名字一概不认，也不报错：按名字找不到 → 找「无衬线」这一类的通用字体 → 拿「最先登记的那个字面」来画，
    字重也不跟（成品镜像里没有那几款通用字体，所以落到最后一个；见 Catalog.fallback_family）。
    实测站酷小薇体的排版族名只有中文一条：填「ZCOOL XiaoWei」引擎不认，填「站酷小薇体」才认。
  · 停用的名字（Helvetica Neue、Synonym）：引擎不找系统里同名的字体，直接用内嵌的 Hanken Grotesk。
  · 默认字体：不给 fontFamily 时，0.2.9 起存进工程的是内嵌的 Hanken Grotesk；0.2.8 存的是 "Cabinet Grotesk"，
    可它并没有这个字体，画出来是兜底的字面。Mac、Windows 上引擎是机器上自己装的，版本不受控——所以启动后问它一次。
  · 主字面：在这个族自己的字面里按 CSS 的规矩挑（fontdb 的 find_best_match）——先字宽，再倾斜
    （要斜体：斜体 → 倾斜体 → 正体；要正体：正体 → 倾斜体 → 斜体），再字重就近，打平取先登记的。
    字体只有一张字面时选「粗体」也不会加粗；可变字体也只按它声明的那个字重画。见 Family.face。
  · 缺的字一行一行地借（concat-text 的 assign）：组合符号跟着前一个字符的字面走；主字面有这个字就用主字面；
    上一个字符刚借来的字面能画就沿用（一行外文不拆成好几种字体）；不然在这段文字借过的字面里找；
    再不然现借——能自己上色的字面优先（表情总是借彩色表情字体），其次倾斜一致、字重最近，打平取先登记的。
    见 Catalog.cast。
  · 程序里内嵌的字体并不都登记（Cantarell 嵌在里面、引擎不认这个名字），所以按 ENGINE_FAMILIES 收。
"""

import bisect
import io
import json
import logging
import os
import re
import shutil
import struct
import sys
import tempfile
import threading
import unicodedata

log = logging.getLogger('luna.fonts')

# 引擎最先扫的目录（fonts/fonts.conf 的第一项）：里面只有从系统思源黑体里原样取出来的简体中文字面（常规、粗体），
# 见 install_first。所选字体缺的字，引擎向「字重最接近、登记在先」的字面借——这一项排在最前，借到的总是中性的
# 简体思源黑体。系统的思源黑体是一个集合文件，日文字面排在最前：只放一个指向它的链接，借到的就是日文写法
# （基本汉字区有 8600 多个字和简体写法不同）
FIRST_DIR = '/usr/share/fonts/luna-fallback'
# (系统里的集合文件, 取出来存成, 要取的族名)
FIRST_FACES = (('NotoSansCJK-Regular.ttc', 'NotoSansCJKsc-Regular.otf', 'Noto Sans CJK SC'),
               ('NotoSansCJK-Bold.ttc', 'NotoSansCJKsc-Bold.otf', 'Noto Sans CJK SC'))
# 引擎在 Linux 上扫的就是这几个目录：它读 /etc/fonts/fonts.conf 的目录列表，我们带的那份（fonts/fonts.conf）
# 是 Ubuntu 默认的那份在最前面多一项 FIRST_DIR。这个顺序、加上每个目录里文件系统的顺序，就是引擎登记字体的先后
FONT_DIRS = tuple(d for d in (
    FIRST_DIR,
    '/usr/share/fonts',
    '/usr/local/share/fonts',
    os.environ.get('LUNA_EXTRA_FONT_DIR', '').strip(),
    os.path.expanduser('~/.local/share/fonts'),
    os.path.expanduser('~/.fonts'),
) if d)
FONT_EXTS = ('.ttf', '.otf', '.ttc', '.otc')

ENGINE_DEFAULT = 'Hanken Grotesk'      # 引擎内嵌的默认字体族（concat-text 的 BUNDLED_FAMILY：只有英文数字，中文退回思源黑体）。
                                       # 0.2.9 起引擎不给 fontFamily 时存进工程的就是它；0.2.8 存的却是 "Cabinet Grotesk"，
                                       # 而 Mac、Windows 上用的又是机器上自己装的引擎——所以默认名字正式运行时还会问引擎一次（learn_default）
# 引擎曾经内嵌、后来拿掉的名字（concat-text 的 RETIRED）：填了它，引擎不找系统里同名的字体，直接用内嵌的 Hanken Grotesk。
# 0.2.8 的程序里找不到这两个字符串，实测（Mac）却也是这样画的
ENGINE_RETIRED = ('Helvetica Neue', 'Synonym')
# fontdb 给「无衬线」这一类定的名字（macOS、Windows 上就是它）
GENERIC_SANS = 'Arial'


def mac_font_dirs():
    """macOS 上引擎扫的目录（fontdb 的 load_system_fonts，和 CoreText 无关），顺序照它：用户装的 → 系统的 →
    「字体册」里下载的（位置随系统大版本变，按目录名前缀找，文件系统顺序）→ 网络的 → 当前用户的"""
    dirs = ['/Library/Fonts', '/System/Library/Fonts']
    try:
        base = '/System/Library/AssetsV2'
        dirs += [os.path.join(base, n) for n in os.listdir(base) if n.startswith('com_apple_MobileAsset_Font')]
    except OSError:
        pass
    dirs.append('/Network/Library/Fonts')
    home = os.path.expanduser('~')
    if home and home != '~':
        dirs.append(os.path.join(home, 'Library', 'Fonts'))
    return dirs

# 引擎程序里内嵌的字体，它的文字库只登记这些（concat-text 的 BUNDLED、BASE_FONTS、SCRIPT_FALLBACKS）。程序里还嵌着
# 别的字体文件——实测 Cantarell 在里面、引擎却不认这个名字，填了就退回别的字体——所以按名字限定，扫到别的不要。
# 每次升级引擎都要对一遍（核实脚本会让引擎把下拉里的字体逐个认一遍）
ENGINE_FAMILIES = frozenset((
    'Hanken Grotesk',
    'Inter', 'Montserrat', 'Space Grotesk', 'Archivo Black', 'Bebas Neue', 'Anton', 'DM Serif Display', 'Abril Fatface',
    'Bangers', 'Permanent Marker', 'Pacifico', 'Lobster', 'Caveat Brush', 'Staatliches', 'Black Ops One', 'Germania One',
    'Atomic Age', 'Hammersmith One', 'Secular One', 'Londrina Solid', 'Bungee Hairline', 'Rubik Scribble',
    'Shadows Into Light Two', 'Pixelify Sans', 'Google Sans Code', 'Kosugi Maru', 'Frijole', 'Emilys Candy', 'Mystery Quest',
    'Zen Tokyo Zoo',
    'Noto Sans CJK SC', 'Noto Sans Arabic UI', 'Noto Sans Hebrew', 'Noto Sans Devanagari', 'Noto Sans Bengali', 'Noto Sans Thai',
))

# 界面里的字重档位：值 → 中文名
STANDARD_WEIGHTS = ((400, '常规'), (500, '中等'), (600, '半粗'), (700, '粗体'), (900, '特粗'))

# 字体的中文名。没写的用字体自己 name 表里的中文族名，再没有就显示英文族名
ZH_LABELS = {
    'Noto Sans CJK SC': '思源黑体', 'Noto Serif CJK SC': '思源宋体', 'Noto Sans Mono CJK SC': '思源等宽',
    'Noto Sans CJK TC': '思源黑体（繁体）', 'Noto Serif CJK TC': '思源宋体（繁体）',
    'Noto Sans CJK JP': '思源黑体（日文字形）', 'Noto Sans CJK KR': '思源黑体（韩文）', 'Noto Sans CJK HK': '思源黑体（香港）',
    'LXGW WenKai': '霞鹜文楷（楷体）', 'Smiley Sans': '得意黑', 'Ma Shan Zheng': '马善政毛笔楷书',
    'ZCOOL QingKe HuangYou': '站酷庆科黄油体', 'ZCOOL KuaiLe': '站酷快乐体', '站酷小薇体': '站酷小薇体',
    'Zhi Mang Xing': '钟齐志莽行书', 'Long Cang': '龙藏手写体', 'Noto Color Emoji': '彩色表情',
}
# 「中文」一组里排在最前面的（常用的在前）
ZH_ORDER = ('Noto Sans CJK SC', 'Noto Serif CJK SC', 'LXGW WenKai', 'Smiley Sans', 'ZCOOL QingKe HuangYou',
            'Ma Shan Zheng', 'ZCOOL KuaiLe', '站酷小薇体', 'Zhi Mang Xing', 'Long Cang',
            'Noto Sans CJK TC', 'Noto Serif CJK TC')
GROUP_ORDER = (('zh', '中文', 'Chinese'), ('emoji', '表情', 'Emoji'), ('display', '英文花字', 'Latin display'),
               ('mono', '等宽', 'Monospace'), ('other', '其它', 'Other'))

# 常见字体名 → 对应的字体。左边是用户可能填的、或老工程里存的；右边是这台机器上应该有的那个。
# 比对时忽略大小写、空格和各种连字符。右边的字体不在时这条不生效，改走下面的关键词
ALIASES = (
    ('LXGW WenKai', '楷体 kaiti kaiti_sc kaititc kaiti_gb2312 stkaiti 华文楷体 华文楷体_gb2312 华文楷体简体 '
                    '方正楷体 方正楷体简体 霞鹜文楷 霞鹜新晴 文楷 楷书'),
    ('Noto Serif CJK SC', '宋体 simsun simsun_extb nsimsun songti songti_sc stsong 华文宋体 华文中宋 明体 细明体 '
                          'sourcehanserif sourcehanserifsc notoserifsc notoserifcjksc 思源宋体 仿宋 fangsong'),
    ('Noto Sans CJK SC', '微软雅黑 microsoftyahei yahei msyh pingfang pingfangsc 苹方 苹方简 黑体 simhei heiti '
                         'heiti_sc stheiti 华文黑体 sourcehansans sourcehansanssc notosanssc notosanscjksc 思源黑体 '
                         'arial arialunicodems helvetica helveticaneue roboto segoeui systemui sansserif'),
    ('Noto Sans CJK TC', 'microsoftjhenghei 微软正黑体 pingfanghk pingfangtc 苹方繁'),
    ('Noto Serif CJK TC', 'pmingliu 新细明体'),
    ('Noto Sans Mono CJK SC', 'consolas monaco menlo courier couriernew monospace 等宽'),
    ('Smiley Sans', '得意黑 smileysansoblique smiley'),
    ('Ma Shan Zheng', '马善政 马善政毛笔楷书'),
    ('ZCOOL QingKe HuangYou', '站酷庆科黄油体 黄油体 庆科黄油体'),
    ('ZCOOL KuaiLe', '站酷快乐体 快乐体 zcoolkuaile'),
    ('站酷小薇体', 'zcoolxiaowei xiaowei 小薇体 zcool xiaowei'),
    ('Zhi Mang Xing', '钟齐志莽行书 志莽行书'),
    ('Long Cang', '有字库龙藏体 龙藏体'),
    ('Noto Color Emoji', 'notocoloremoji emoji color emoji 表情 表情符号'),
)
# 精确对不上时按关键词猜一种相近的：从上往下，第一条命中的说了算。每一项是（类别, 关键词），类别对应的字体见
# ROLE_FAMILIES——那个字体不在就落到后面的，全都没有就不改。关键词比对的是去掉空格连字符的小写名字
GUESS_RULES = (
    ('kai', ('kai', '楷')),
    ('song', ('song', 'sung', '宋', '明体', '细明', 'ming', 'serif', 'times', 'roman', 'garamond', 'georgia',
              'baskerville', 'didot', '仿宋', 'fangsong')),
    ('mono', ('mono', 'consol', 'courier', 'menlo', 'code', '等宽', 'fixed')),
    ('yuan', ('round', '圆')),
    ('brush', ('brush', 'script', 'hand', 'cursive', '行书', '行楷', '草', '毛笔', '手写', '书法', 'marker', 'chalkboard')),
    ('emoji', ('emoji', '表情', 'symbol')),
    ('display', ('impact', 'fantasy')),
    ('hei', ('hei', '黑', 'yahei', '雅黑', 'jhenghei', 'pingfang', '苹方', 'gothic', 'sans', 'arial', 'helvetica',
             'roboto', 'segoe', 'ubuntu', 'noto', '思源', 'source', 'systemui', '系统')),
)
ROLE_FAMILIES = {
    'kai': ('LXGW WenKai', 'Ma Shan Zheng', 'Noto Serif CJK SC'),
    'song': ('Noto Serif CJK SC', 'Noto Serif CJK TC'),
    'hei': ('Noto Sans CJK SC', 'Noto Sans CJK TC', 'DejaVu Sans'),
    'mono': ('Noto Sans Mono CJK SC', 'DejaVu Sans Mono'),
    'yuan': ('ZCOOL QingKe HuangYou', 'Noto Sans CJK SC'),
    'brush': ('Ma Shan Zheng', 'Zhi Mang Xing', 'LXGW WenKai'),
    'emoji': ('Noto Color Emoji',),
    'display': ('Anton', 'Bebas Neue', 'Archivo Black', 'Montserrat', 'Noto Sans CJK SC'),
}
# 参数里可能带 fontFamily 的工具，别的工具不动
FONT_TOOLS = frozenset(('edit_apply', 'captions_add', 'title_add', 'clip_update', 'title_style_words',
                        'template_instantiate'))
# 字体里本来就不会有、也不用有的码位：零宽连接符（表情组合序列里用）、零宽空格这类
_SKIP_CODES = frozenset((0x00AD, 0x180E, 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF))
SAMPLE_ZH = '汉字 Aa 123'
SAMPLE_LATIN = 'Aa 123'
SAMPLE_EMOJI = '😀🌟👍'


# ---------------------------------------------------------------- 字体文件解析

def _clean_name(s):
    """name 表里的一条文本：带控制字符、替换字符、私用区字符或过长的都当没有"""
    if not s or len(s) > 80:
        return ''
    for ch in s:
        o = ord(ch)
        if o < 0x20 or o == 0x7F or 0x80 <= o <= 0x9F or o in (0xFFFD, 0xFFFE) \
                or 0xD800 <= o <= 0xDFFF or 0xE000 <= o <= 0xF8FF:
            return ''
    return s.strip()


def _has_cjk(s):
    return any('\u3400' <= ch <= '\u9fff' or '\u3040' <= ch <= '\u30ff' or '\uf900' <= ch <= '\ufaff' or ch >= '\U00020000'
               for ch in s)


def _name_records(tbl):
    """name 表 → [(nameID, 平台, 语言, 文本)]，只留能正确解码的记录"""
    try:
        _fmt, count, str_off = struct.unpack_from('>HHH', tbl, 0)
    except struct.error:
        return []
    out = []
    for i in range(count):
        try:
            pid, eid, lid, nid, ln, off = struct.unpack_from('>HHHHHH', tbl, 6 + i * 12)
            raw = bytes(tbl[str_off + off: str_off + off + ln])
        except struct.error:
            continue
        if pid in (0, 3):                      # Unicode 平台
            if len(raw) % 2:
                continue
            try:
                txt = raw.decode('utf-16-be')
            except UnicodeDecodeError:
                continue
        elif pid == 1 and eid == 0:            # Mac Roman：只认纯英文的（有的中文字体把 GBK 字节记在这里）
            try:
                txt = raw.decode('mac_roman')
            except UnicodeDecodeError:
                continue
            if not txt.isascii():
                continue
        else:
            continue
        txt = _clean_name(txt)
        if txt:
            out.append((nid, pid, lid, txt))
    return out


def _pick_name(records, nids):
    """从 records 里挑一个当「正名」。先要非中文的（英文族名是各界面的通用叫法），同一语言里排版族名
    （nameID 16）优先于老的族名（nameID 1），再按 Windows 英文 → Mac 英文 → 其它记录；全只有中文时才用中文"""
    cands = [r for r in records if r[0] in nids]
    if not cands:
        return ''

    def key(rec):
        nid, pid, lid, txt = rec
        return (1 if _has_cjk(txt) else 0, nids.index(nid), 0 if pid == 3 and lid == 0x409 else 1 if pid == 1 else 2)
    return min(cands, key=key)[3]


def _subtable_codes(data, base, end, fmt):
    """一张码位表子表里能画的码位（映射到 0 号字形的算没有）"""
    codes = set()
    if fmt == 0:
        codes.update(c for c in range(256) if data[base + 6 + c])
    elif fmt == 6:
        first, count = struct.unpack_from('>HH', data, base + 6)
        ids = struct.unpack_from('>%dH' % count, data, base + 10)
        codes.update(first + i for i, g in enumerate(ids) if g)
    elif fmt == 10:
        first, count = struct.unpack_from('>II', data, base + 12)
        if count <= 0x20000:
            ids = struct.unpack_from('>%dH' % count, data, base + 20)
            codes.update(first + i for i, g in enumerate(ids) if g)
    elif fmt in (12, 13):
        ng = struct.unpack_from('>I', data, base + 12)[0]
        if ng <= 0x20000:
            for g in range(ng):
                s, e, g0 = struct.unpack_from('>III', data, base + 16 + g * 12)
                if e < s or e - s > 0x30000 or not g0:
                    continue
                codes.update(range(s, e + 1))
    elif fmt == 4:
        seg_x2 = struct.unpack_from('>H', data, base + 6)[0]
        seg = seg_x2 // 2
        ends = struct.unpack_from('>%dH' % seg, data, base + 14)
        starts = struct.unpack_from('>%dH' % seg, data, base + 16 + seg_x2)
        deltas = struct.unpack_from('>%dH' % seg, data, base + 16 + 2 * seg_x2)
        range_offs = struct.unpack_from('>%dH' % seg, data, base + 16 + 3 * seg_x2)
        for i in range(seg):
            s, e = starts[i], ends[i]
            if s == 0xFFFF and e == 0xFFFF:
                continue
            e = min(e, 0xFFFE)
            if e < s:
                continue
            if range_offs[i] == 0:
                # 字形号 = (码位 + delta) & 0xFFFF：整段都能画，只有恰好加成 0 的那一个码位是空的
                zero = (-deltas[i]) & 0xFFFF
                if s <= zero <= e:
                    codes.update(range(s, zero))
                    codes.update(range(zero + 1, e + 1))
                else:
                    codes.update(range(s, e + 1))
            else:
                # 字形号在后面的数组里：从这一段的 idRangeOffset 自己的位置起算（OpenType 规范的写法）
                off_i = base + 16 + 3 * seg_x2 + 2 * i
                for c in range(s, e + 1):
                    pos = off_i + range_offs[i] + 2 * (c - s)
                    if pos + 2 > end:
                        break
                    if struct.unpack_from('>H', data, pos)[0]:
                        codes.add(c)
    return codes


def _cmap_codes(data, off, ln):
    """cmap 表 → 能画的码位集合（映射到 0 号字形的算没有）。

    和引擎一个认法（它用的 ttf-parser 的 Face::glyph_index）：按文件里的顺序过一遍「Unicode 编码」的子表，哪张查得到
    都算有。Unicode 编码 = Unicode 平台的子表，加上 Windows 的 BMP（3,1）和全字库（3,10）两种；别的平台、编码的子表不看
    """
    try:
        end, codes = off + ln, set()
        n = struct.unpack_from('>H', data, off + 2)[0]
        if n > 1024:
            return set()
        for i in range(n):
            pid, eid, soff = struct.unpack_from('>HHI', data, off + 4 + i * 8)
            base = off + soff
            if base + 2 > end:
                continue
            fmt = struct.unpack_from('>H', data, base)[0]
            if pid != 0 and not (pid == 3 and (eid == 1 or (eid == 10 and fmt in (12, 13)))):
                continue
            try:
                codes |= _subtable_codes(data, base, end, fmt)
            except (struct.error, IndexError):
                continue            # 这张子表读不完整：用别的子表的结果
        return codes
    except (struct.error, IndexError):
        return set()


# OS/2 的 usWidthClass → fontdb 的字宽（百分比）。别的值、没有 OS/2 表都按 100（正常）
_STRETCH = {1: 50.0, 2: 62.5, 3: 75.0, 4: 87.5, 5: 100.0, 6: 112.5, 7: 125.0, 8: 150.0, 9: 200.0}


def _to_ranges(codes):
    """码位集合 → 升序且互不相接的 [(起, 止)]，查一个码位在不在用二分"""
    out = []
    for c in sorted(codes):
        if out and out[-1][1] + 1 == c:
            out[-1][1] = c
        else:
            out.append([c, c])
    return [(a, b) for a, b in out]


_SUB_WEIGHT = (('black', 900), ('heavy', 900), ('extrabold', 800), ('ultrabold', 800), ('semibold', 600),
               ('demibold', 600), ('bold', 700), ('medium', 500), ('light', 300), ('thin', 100),
               ('extralight', 200), ('ultralight', 200))


def parse_sfnt(data, base=0, absolute=False):
    """解析 data[base:] 上的一个字体文件（TTF / OTF / TTC），返回各字面的信息；不是字体返回 ()。

    集合文件（TTC）里每张字面的表偏移是相对整个文件开头的（absolute）；单独一个字体（包括嵌在引擎程序里的）
    表偏移相对它自己的开头。

    每个字面：family（族名，优先排版族名 nameID 16）、names（这个字面的全部族名，含中文）、sub（子族名）、
    weight（OS/2 声明的字重；可变字体也只按这个画）、style（italic / oblique / normal，和 fontdb 的认法一致）、
    slant（引擎算不算倾斜的字面：style 不是 normal）、italic（style 是 italic）、stretch（字宽，正常是 100）、
    wght（可变字体的字重范围，只是记下来）、ranges（能画的码位）、mono、color、color_table、
    end（这个字体文件在 data 里到哪结束）
    没有 PostScript 名字（nameID 6）的字体返回 ()：引擎不登记它。
    """
    n = len(data)
    if base < 0 or base + 12 > n:
        return ()
    sig = bytes(data[base:base + 4])
    if sig == b'ttcf':
        try:
            num = struct.unpack_from('>I', data, base + 8)[0]
            if not 1 <= num <= 64:
                return ()
            offsets = struct.unpack_from('>%dI' % num, data, base + 12)
        except struct.error:
            return ()
        faces = []
        for off in offsets:
            faces.extend(parse_sfnt(data, off, absolute=True))
        return tuple(faces)
    if sig not in (b'\x00\x01\x00\x00', b'OTTO', b'true'):
        return ()
    try:
        num_tables = struct.unpack_from('>H', data, base + 4)[0]
        if not 2 <= num_tables <= 48:
            return ()
        origin = 0 if absolute else base
        tables, end = {}, origin + 12 + num_tables * 16
        for i in range(num_tables):
            tag, _cks, off, ln = struct.unpack_from('>4sIII', data, base + 12 + i * 16)
            if off > 0x40000000 or ln > 0x20000000 or origin + off + ln > n:
                return ()
            tables[tag] = (origin + off, ln)              # 存成 data 里的绝对位置
            end = max(end, origin + off + ln)
        if b'name' not in tables or b'cmap' not in tables:
            return ()
        if tables[b'name'][1] > 200000 or tables[b'cmap'][1] > 80000000:
            return ()
        n_off, n_len = tables[b'name']
        records = _name_records(data[n_off: n_off + n_len])
        # 引擎认的族名：有排版族名（nameID 16）就只认它在各语言下的写法，没有才认老族名（nameID 1）。
        # 实测站酷小薇体的排版族名只有中文一条：填「ZCOOL XiaoWei」引擎不认，填「站酷小薇体」才认——
        # 所以正名必须从引擎认的那一组里挑，另一个 ID 下的名字只当别名
        primary_id = 16 if any(nid == 16 for nid, _pid, _lid, _t in records) else 1
        family = _pick_name([r for r in records if r[0] == primary_id], (primary_id,))
        if not family:
            return ()
        # 没有 PostScript 名字（第 6 号）的字体引擎不登记（fontdb：UnnamedFont）
        if not any(nid == 6 for nid, _pid, _lid, _t in records):
            return ()
        sub = _pick_name(records, (17, 2))
        weight, mono, style, stretch = 0, False, 'normal', 100.0
        o_off, o_len = tables.get(b'OS/2', (0, 0))
        if o_len >= 40:
            weight = struct.unpack_from('>H', data, o_off + 4)[0]          # usWeightClass
            fs_selection = struct.unpack_from('>H', data, o_off + 62)[0]
            # 样式（ttf-parser、fontdb 的认法）：斜体位（第 0 位）→ 斜体；OS/2 版本不低于 4 时的倾斜位（第 9 位）→ 倾斜体；
            # 都没设、post 表的倾角不为 0 → 斜体
            oblique = struct.unpack_from('>H', data, o_off)[0] >= 4 and bool(fs_selection & 0x0200)
            italic = bool(fs_selection & 0x0001)
            if o_len >= 8:
                stretch = _STRETCH.get(struct.unpack_from('>H', data, o_off + 6)[0], 100.0)   # usWidthClass
            if data[o_off + 35] == 9:                                      # panose 的比例：9 = 等宽
                mono = True
        else:
            italic, oblique = False, False
        p_off, p_len = tables.get(b'post', (0, 0))
        slanted = p_len >= 8 and data[p_off + 4:p_off + 8] != b'\0\0\0\0'    # post 表的倾角不为 0
        if p_len >= 16 and struct.unpack_from('>I', data, p_off + 12)[0]:  # isFixedPitch
            mono = True
        style = 'italic' if italic or (slanted and not oblique) else 'oblique' if oblique else 'normal'
        slant = style != 'normal'
        if p_len >= 16 and struct.unpack_from('>I', data, p_off + 12)[0]:  # isFixedPitch
            mono = True
        if not weight:
            low = sub.lower()
            weight = next((w for key, w in _SUB_WEIGHT if key in low), 400)
        wght = None
        f_off, f_len = tables.get(b'fvar', (0, 0))
        # 表头 16 字节：主版本、次版本、轴数组偏移、保留、轴数、每条轴记录的字节数、实例数、每条实例记录的字节数
        if f_len >= 16:
            head = struct.unpack_from('>8H', data, f_off)
            axis_off, axis_count, axis_size = head[2], min(head[4], 32), head[5]
            for i in range(axis_count if axis_size >= 20 else 0):
                pos = f_off + axis_off + i * axis_size
                if data[pos:pos + 4] == b'wght':
                    lo, _d, hi = struct.unpack_from('>iii', data, pos + 4)
                    wght = (int(round(lo / 65536.0)), int(round(hi / 65536.0)))
        color_table = next((t for t in (b'CBDT', b'COLR', b'sbix') if t in tables), b'')
        codes = _cmap_codes(data, tables[b'cmap'][0], tables[b'cmap'][1])
        # primary：引擎直接认的那几个写法；names：再加老族名（LXGW WenKai Medium、Smiley Sans Oblique）、另一种 ID 下的英文名，
        # 只当别名留着——实测引擎不认它们
        return ({'family': family, 'names': sorted({t for nid, pid, lid, t in records if nid in (1, 16)}),
                 'primary': sorted({t for nid, pid, lid, t in records if nid == primary_id}),
                 'sub': sub, 'weight': weight, 'style': style, 'italic': style == 'italic', 'stretch': stretch,
                 'wght': wght, 'slant': slant,
                 'ranges': _to_ranges(codes), 'n_codes': len(codes), 'mono': mono,
                 'color': bool(color_table), 'color_table': color_table.decode('latin1'), 'end': end},)
    except (struct.error, IndexError):
        return ()


def _in(ranges, code):
    """码位在不在 [(起, 止)] 里（升序且互不相接，二分）"""
    i = bisect.bisect_right(ranges, (code, 0x110000)) - 1
    return i >= 0 and ranges[i][1] >= code


def _checksum(data):
    data = bytes(data) + b'\0' * (-len(data) % 4)
    return sum(struct.unpack('>%dI' % (len(data) // 4), data)) & 0xFFFFFFFF


def _face_at(data, index):
    """集合文件（ttcf）里第 index 个字面的表目录在 data 里的位置；单个字体文件就是 0。取不了抛 ValueError"""
    try:
        if data[:4] == b'ttcf':
            num = struct.unpack_from('>I', data, 8)[0]
            if not 0 <= index < num:
                raise ValueError('集合里没有第 %d 个字面' % index)
            base = struct.unpack_from('>I', data, 12 + 4 * index)[0]
        else:
            if index:
                raise ValueError('这不是集合文件')
            base = 0
        if data[base:base + 4] not in (b'\x00\x01\x00\x00', b'OTTO', b'true'):
            raise ValueError('不是 TrueType / OpenType 字体')
        num_tables = struct.unpack_from('>H', data, base + 4)[0]
        if not 1 <= num_tables <= 64:
            raise ValueError('不是 TrueType / OpenType 字体')
        tables = []
        for i in range(num_tables):
            tag, _sum, off, ln = struct.unpack_from('>4sIII', data, base + 12 + 16 * i)
            if off + ln > len(data):
                raise ValueError('表超出了文件')
            tables.append((tag, data[off:off + ln]))
    except struct.error:
        raise ValueError('文件不完整') from None
    return data[base:base + 4], tables


def extract_face(data, index):
    """把集合文件（.ttc / .otc）里的第 index 个字面原样取出来，返回单独一个字体文件的字节。
    各张表按字节照抄，只重写文件头和表目录；数字签名表（DSIG）不带——它签的是原来那个文件；
    head 表里的整体校正值按新文件重算"""
    magic, tables = _face_at(bytes(data), index)
    tables = [(tag, raw) for tag, raw in tables if tag != b'DSIG']
    tables.sort(key=lambda t: t[0])                  # 表目录按标签排序（OpenType 的建议）
    head, body, directory, where = 12 + 16 * len(tables), b'', b'', {}
    for tag, raw in tables:
        where[tag] = head + len(body)
        directory += tag + struct.pack('>III', _checksum(raw), head + len(body), len(raw))
        body += raw + b'\0' * (-len(raw) % 4)
    out = bytearray(magic + struct.pack('>HHHH', len(tables), 0, 0, 0) + directory + body)
    if b'head' in where:
        pos = where[b'head'] + 8                     # checkSumAdjustment：整个文件按 32 位求和应为 0xB1B0AFBA
        struct.pack_into('>I', out, pos, 0)
        struct.pack_into('>I', out, pos, (0xB1B0AFBA - _checksum(out)) & 0xFFFFFFFF)
    return bytes(out)


def _installed_face_ok(path, family):
    try:
        with open(path, 'rb') as f:
            faces = parse_sfnt(f.read())
    except OSError:
        return False
    return len(faces) == 1 and faces[0]['family'] == family


def install_first(directory=FIRST_DIR, system_dir='/usr/share/fonts'):
    """把「思源黑体简体中文」的两张字面（常规、粗体）放进 directory——fonts.conf 里引擎最先扫的那一项。
    系统里的思源黑体是集合文件，直接取其中的简体中文字面原样存成单独的文件（见 extract_face）。
    已经取好的不动。返回这次新写出的文件；做不了（目录写不了、系统里没有思源黑体）返回 []，不抛异常"""
    made = []
    try:
        for src_name, dst_name, family in FIRST_FACES:
            dst = os.path.join(directory, dst_name)
            if _installed_face_ok(dst, family):
                continue
            src = None
            for root, _dirs, files in os.walk(system_dir):
                if src_name in files:
                    src = os.path.join(root, src_name)
                    break
            if src is None:
                continue
            with open(src, 'rb') as f:
                data = f.read()
            faces = parse_sfnt(data)
            index = next((i for i, face in enumerate(faces) if face['family'] == family), None)
            if index is None:
                continue
            blob = extract_face(data, index)
            got = parse_sfnt(blob)
            # 写之前自己验一遍：取出来的必须正是集合文件里的那一面（码位、字重、倾斜都一样），验不过就不写
            want = faces[index]
            if (len(got) != 1 or got[0]['family'] != family or got[0]['n_codes'] != want['n_codes']
                    or got[0]['ranges'] != want['ranges'] or got[0]['weight'] != want['weight']
                    or got[0]['slant'] != want['slant']):
                log.warning('font face: %s 取出来的字面对不上，没有写出', src_name)
                continue
            os.makedirs(directory, exist_ok=True)
            with open(dst + '.part', 'wb') as f:
                f.write(blob)
            os.replace(dst + '.part', dst)
            made.append(dst)
    except Exception as e:
        log.warning('font face: %s', str(e)[:160])
    return made


def _real_binary(path):
    """容器里的 /usr/bin/concat 只是个两行的启动脚本，带内嵌字体的是它 exec 的那个文件"""
    try:
        with open(path, 'rb') as f:
            head = f.read(4)
        if head == b'\x7fELF' or head in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xfe\xed\xfa\xcf'):
            return path
        with open(path, 'rb') as f:
            text = f.read(8192).decode('utf-8', 'replace')
        m = re.search(r'^\s*exec\s+(\S+)', text, re.M)
        if m and os.path.isfile(m.group(1)):
            return m.group(1)
    except OSError:
        pass
    return ''


def scan_file(path):
    """一个字体文件 → 各字面（TTC 里每个字面一条）"""
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        return []
    out = []
    for i, face in enumerate(parse_sfnt(data)):
        face['path'], face['index'] = path, i
        out.append(face)
    return out


def scan_dirs(dirs):
    """字体目录 → 各字面，按引擎登记的先后：目录按 dirs 的顺序（就是 fonts.conf 的目录列表）；一个目录里按文件系统的
    顺序、不排序，文件和子目录混在一起，碰到子目录就地往下扫（fontdb 的 load_fonts_dir）。
    引擎和这里读的是同一个目录的同一份顺序，所以打平的时候谁先谁后说得准。只读 ttf / otf / ttc / otc"""
    faces, seen = [], set()

    def walk(d):
        try:
            names = os.listdir(d)
        except OSError:
            return
        for name in names:
            p = os.path.join(d, name)
            if os.path.isdir(p):
                walk(p)
            elif name.lower().endswith(FONT_EXTS):
                real = os.path.realpath(p)      # 两个目录里的文件指向同一个实际文件（链接）时，只算第一次扫到的
                if real in seen:
                    continue
                seen.add(real)
                faces.extend(scan_file(p))
    for d in dirs:
        if d:
            walk(d)
    return faces


def scan_engine(binary):
    """引擎可执行文件里内嵌的字体 → 各字面（path / offset / length 指向文件里的位置）"""
    real = _real_binary(binary)
    if not real or os.path.getsize(real) < 20 << 20:
        return []
    try:
        with open(real, 'rb') as f:
            data = f.read()
    except OSError:
        return []
    faces = []
    for sig in (b'\x00\x01\x00\x00', b'OTTO'):
        pos = 0
        while True:
            pos = data.find(sig, pos)
            if pos < 0:
                break
            pos += 1
            for face in parse_sfnt(data, pos - 1):
                length = face['end'] - (pos - 1)
                if not 1000 <= length <= 120000000:
                    continue
                face.update(path=real, index=-1, offset=pos - 1, length=length)
                faces.append(face)
    # 程序里嵌着、文字库却不登记的（见 ENGINE_FAMILIES）不算引擎能用的
    faces = [f for f in faces if f['family'] in ENGINE_FAMILIES]
    # 同一张字面可能在文件里出现不止一次：按内容特征去重
    out, seen = [], set()
    for f in faces:
        key = (f['family'], f['sub'], f['weight'], f['slant'], f['n_codes'], f['length'])
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


# ---------------------------------------------------------------- 字宽、字重

def pick_stretch(stretches):
    """字宽匹配（fontdb 的第一步；要的固定是「正常」）：有正常宽度的就用它；没有取比它窄的里面最宽的；
    再没有取比它宽的里面最窄的"""
    s = sorted(set(stretches)) or [100.0]
    if 100.0 in s:
        return 100.0
    narrower = [x for x in s if x < 100.0]
    return max(narrower) if narrower else min(s)


def pick_weight(weights, want):
    """字重匹配（fontdb 的 find_best_match，CSS 的规矩）：正好有这一档就用它；要的在 400 到 450 之间先看有没有 500 的，
    在 450 到 500 之间先看有没有 400 的；不大于 500 时先取不大于它的最近一档、没有再取比它粗的里面最细的；
    大于 500 时先取不小于它的最近一档、没有再取比它细的里面最粗的（字体只有一张字面时选「粗体」也不会加粗）"""
    ws = sorted(set(int(w) for w in weights)) or [400]
    try:
        want = min(900, max(100, int(round(float(want if want is not None else 400)))))
    except (TypeError, ValueError):
        want = 400
    if want in ws:
        return want
    if 400 <= want < 450 and 500 in ws:
        return 500
    if 450 <= want <= 500 and 400 in ws:
        return 400
    if want <= 500:
        below = [w for w in ws if w <= want]
        return below[-1] if below else ws[0]
    above = [w for w in ws if w >= want]
    return above[0] if above else ws[-1]


def weight_options(weights):
    """界面该给这个字体列哪几档字重。标准档位里落到同一张字面的只留一档（取最贴近那张字面的档位）；
    标准档位够不着的字面（细体之类）只在字重很少的字体里才按实际值列出。返回 [(值, 是不是标准档)]"""
    ws = sorted(set(int(w) for w in weights)) or [400]
    by_face = {}
    for w, _name in STANDARD_WEIGHTS:
        by_face.setdefault(pick_weight(ws, w), []).append(w)
    out = [(face_w if face_w in stds else min(stds, key=lambda s: (abs(s - face_w), s)), True)
           for face_w, stds in sorted(by_face.items())]
    if len(ws) <= 4:
        out.extend((w, False) for w in ws if w not in by_face)
    return sorted(out)


# ---------------------------------------------------------------- 清单

def _norm(s):
    return re.sub(r'[\s_\-–—·,，、:：\'"“”‘’()（）\[\]【】]+', '', str(s or '')).lower()


_RETIRED_KEYS = frozenset(_norm(x) for x in ENGINE_RETIRED)


def joins(ch):
    """引擎让这些字符跟着前一个字符的字面走（concat-text 的 joins）：组合符号（变音符号、声调）、肤色修饰符、
    连接符、变体选择符这类"""
    o = ord(ch)
    return (unicodedata.category(ch) in ('Mn', 'Me') or 0x1F3FB <= o <= 0x1F3FF or 0xFE00 <= o <= 0xFE0F
            or 0xE0020 <= o <= 0xE007F or 0xE0100 <= o <= 0xE01EF)


def is_skip_code(o):
    """字体里本来就不会有、也不用有的码位：控制符、连接符、变体选择符"""
    return (o < 0x20 or o == 0x7F or 0x80 <= o <= 0xA0 or o in _SKIP_CODES or 0xFE00 <= o <= 0xFE0F
            or 0xE0100 <= o <= 0xE01EF or o > 0x10FFFF)


class Family(object):
    """一个字体族：界面里的一项。every 是这个族的全部字面（按登记的先后），ranges 是整个族能画的码位"""

    def __init__(self, family):
        self.family = family
        self.han = self.latin = self.emoji = False
        self.names = set()         # 各种语言、新老两套族名：都能用来找这个字体
        self.primary = set()       # 其中引擎直接认的那些（正名的各种写法）
        self.faces = {}            # 不带倾斜的字面：字重 → (字面, 0 系统的 / 1 引擎内嵌的)；整个族都是倾斜的时就是那些字面
        self.italic_only = []      # 带倾斜的字面：[(字面, 0 / 1)]
        self.every = []            # 全部字面，按登记的先后：[(字面, 0 系统的 / 1 引擎内嵌的)]
        self.ranges, self.weights = [], []
        self.wght = None
        self.mono = self.color = False
        self.sources = set()

    def add(self, face, source):
        self.names.update(face['names'])
        self.primary.update(face['primary'])
        self.mono = self.mono or face['mono']
        self.color = self.color or face['color']
        self.sources.add(source)
        if face['wght']:
            lo, hi = self.wght or face['wght']
            self.wght = (min(lo, face['wght'][0]), max(hi, face['wght'][1]))
        rank = 0 if source != 'engine' else 1
        self.every.append((face, rank))
        if face['slant']:
            self.italic_only.append((face, rank))
            return
        cur = self.faces.get(face['weight'])
        if cur is None or cur[1] > rank:
            self.faces[face['weight']] = (face, rank)

    def finish(self):
        if not self.faces:
            for face, rank in self.italic_only:
                self.faces.setdefault(face['weight'], (face, rank))
        codes = set()
        for face, _rank in self.every:             # 这个族「有哪张字面能画」：带倾斜的字面也算
            for a, b in face['ranges']:
                codes.update(range(a, b + 1))
        self.ranges = _to_ranges(codes)
        self._starts = [a for a, _b in self.ranges]
        # 界面列哪几档字重：按字面实际有的（可变字体引擎也只按它声明的那个字重画，列多了选了也没变化）
        self.weights = sorted(self.faces)
        # macOS 的内部字体（族名以点开头：.AppleSystemUIFont、.LastResort、.Aqua Kana……）系统自己的应用都不列出来，
        # 这里也不列进下拉。引擎照样登记它们（缺字可能借到），所以清单里留着，只是不列
        self.hidden = self.family.startswith('.')
        self.han = self.covers(0x6C38) and self.covers(0x65E5)
        self.latin = self.covers(ord('A')) and self.covers(ord('0'))
        # 彩色表情字体才算表情字体：DejaVu Sans 里也有几个单色的象形符号，它是拉丁字体
        self.emoji = self.color and (self.covers(0x1F600) or self.covers(0x1F389))

    def covers(self, code):
        return _in(self.ranges, code)

    @property
    def zh(self):
        cands = [n for n in self.names if _has_cjk(n)]
        return min(cands, key=len) if cands else ''

    @property
    def en(self):
        """英文界面上显示的名字：族名本身不是中文就是它；是中文的（站酷小薇体）用另一个 ID 下的英文名"""
        if not _has_cjk(self.family):
            return self.family
        latin = [n for n in self.names if not _has_cjk(n)]
        return min(latin, key=len) if latin else self.family

    @property
    def label(self):
        return ZH_LABELS.get(self.family) or self.zh or self.en or self.family

    @property
    def group(self):
        if self.emoji and not self.han:
            return 'emoji'
        if self.mono:
            return 'mono'
        if self.han:
            return 'zh'
        if not self.latin:
            return 'other'            # 别的文字用的回退字体（阿拉伯文、泰文……），不进下拉
        return 'other' if 'engine' not in self.sources or len(self.sources) > 1 else 'display'

    @property
    def listed(self):
        return not self.hidden and (self.han or self.latin or self.emoji)

    def face(self, weight=400, italic=False):
        """引擎按这个字重、倾斜给这个族挑的那张字面——主字面。引擎让 fontdb 在这个族自己的字面里按 CSS 的规矩挑
        （find_best_match）：先字宽，再倾斜（要斜体：斜体 → 倾斜体 → 正体；要正体：正体 → 倾斜体 → 斜体），
        再字重就近（见 pick_weight），还剩几张取先登记的。实测 Inter 选「粗体 + 斜体」：它只有一张 400 的斜体字面，
        用的就是那张，字重不跟。没有字面返回 None"""
        pool = self.every
        if not pool:
            return None
        want = pick_stretch(f['stretch'] for f, _rank in pool)
        pool = [(f, rank) for f, rank in pool if f['stretch'] == want]
        for style in (('italic', 'oblique', 'normal') if italic else ('normal', 'oblique', 'italic')):
            if any(f['style'] == style for f, _rank in pool):
                pool = [(f, rank) for f, rank in pool if f['style'] == style]
                break
        want = pick_weight([f['weight'] for f, _rank in pool], weight)
        return next(f for f, _rank in pool if f['weight'] == want)


def default_font_dirs():
    dirs = [p for p in os.environ.get('LUNA_FONT_DIRS', '').split(':') if p]   # 测试时指到仓库的 fonts/
    base = mac_font_dirs() if sys.platform == 'darwin' else FONT_DIRS
    return dirs + [d for d in base if os.path.isdir(d)]


class Catalog(object):
    """这台机器上的字体清单。先 build() 再用；build 只做一遍，之后全是只读操作，不用加锁"""

    def __init__(self, font_dirs=None, engine_binary=''):
        self.families = {}
        self._index = {}         # 归一化后的族名 → 族
        self._alias = {}         # 归一化后的常见名字 → 族
        self._dirs = list(font_dirs if font_dirs is not None else default_font_dirs())
        self._binary = engine_binary or ''
        self._built = False
        self._lock = threading.Lock()
        self._font_cache = {}
        self._carved = {}
        self._default_name = ENGINE_DEFAULT      # 引擎不给 fontFamily 时存进工程的名字（见 set_default）
        self._learned = False                    # default_name 是问引擎问来的（不是按 ENGINE_DEFAULT 猜的）
        self.engine_version = ''

    def build(self):
        with self._lock:
            if self._built:
                return self
            sys_faces, eng_faces = [], []
            try:
                sys_faces = scan_dirs(self._dirs)
            except Exception as e:
                log.warning('font scan: %s', str(e)[:120])
            if self._binary:
                try:
                    eng_faces = scan_engine(self._binary)
                except Exception as e:
                    log.warning('engine font scan: %s', str(e)[:120])
            # 引擎登记字面的先后：字体目录按 self._dirs 的顺序（就是 fonts.conf 的目录列表，目录里照文件系统的顺序），
            # 引擎内嵌的最后。self._lenders 就是按这个顺序排的：引擎借字打平时取先登记的
            dirs = [os.path.realpath(d) for d in self._dirs]
            # 每张字面都留着（同一个文件从两条路扫到的在 scan_dirs 里已经去过重了）：族名各种写法分散在不同的字面上
            self._lenders = []
            for source, faces in (('system', sys_faces), ('engine', eng_faces)):
                for face in faces:
                    real = os.path.realpath(face['path'])
                    tier = len(dirs) if source == 'engine' else next(
                        (i for i, d in enumerate(dirs) if real == d or real.startswith(d.rstrip(os.sep) + os.sep)), len(dirs))
                    self._lenders.append({
                        'family': face['family'], 'weight': face['weight'], 'style': face['style'], 'slant': face['slant'],
                        'color': face['color'], 'starts': [a for a, _b in face['ranges']], 'ranges': face['ranges'],
                        'tier': tier, 'seq': len(self._lenders), 'face': face})
                    fam = self.families.get(face['family'])
                    if fam is None:
                        fam = self.families[face['family']] = Family(face['family'])
                    fam.add(face, source)
            for fam in self.families.values():
                fam.finish()
            self._index, self._alias = {}, {}
            for fam in self.families.values():
                for name in fam.names | {fam.family}:
                    self._index.setdefault(_norm(name), fam)
            for target, names in ALIASES:
                fam = self.families.get(target)
                if fam is None or not fam.faces:
                    continue
                for name in names.split():
                    self._alias.setdefault(_norm(name), fam)
            self._built = True
            return self

    @property
    def ready(self):
        return bool(self.families)

    # ---- 名字 → 字体

    def _resolve_one(self, name):
        key = _norm(name)
        if not key or key == _norm(self._default_name):
            return None, 'default'       # 没填，或者等于引擎默认字体的名字（引擎把它存进工程了）
        if key in _RETIRED_KEYS:
            # 引擎停用的名字：不找系统里同名的字体，用内嵌的 Hanken Grotesk。清单里没有它（没指引擎）就说不清
            return (ENGINE_DEFAULT, 'ok') if ENGINE_DEFAULT in self.families else (None, 'unknown')
        fam = self._index.get(key)
        if fam is not None:
            # 和引擎认的名字一字不差才算「本来就有」；老族名、差个大小写引号空格的都换成正名再交给引擎
            return fam.family, ('ok' if name in fam.primary else 'alias')
        fam = self._alias.get(key)
        if fam is not None:
            return fam.family, 'alias'
        for role, keys in GUESS_RULES:
            if any(k in key for k in keys):
                for cand in ROLE_FAMILIES.get(role, ()):
                    if cand in self.families:
                        return cand, 'guess'
                break
        return None, 'unknown'

    def resolve(self, raw):
        """一个 fontFamily 的值 → (实际用的族名, 怎么来的)。怎么来的：
        'default' 没填；'ok' 本来就有；'alias' 常见名字对上的；'guess' 按关键词猜的；'unknown' 没对上任何字体。
        写成一串「A, B, serif」时按 CSS 的规矩取第一个用得上的"""
        if raw is None or not str(raw).strip():
            return None, 'default'
        parts = [p for p in (x.strip().strip('"\'“”‘’') for x in re.split(r'[,，]', str(raw))) if p]
        if not parts:
            return None, 'default'
        if not self.ready:
            return parts[0], 'ok'       # 清单没建起来：原样放行，不乱改用户填的名字
        first = None
        for p in parts:
            fam, status = self._resolve_one(p)
            if status in ('ok', 'alias'):
                return fam, status
            if first is None:
                first = (fam, status)
        return first

    def get(self, family):
        return self.families.get(family) if family else None

    # ---- 引擎的默认字体、兜底字体

    def set_default(self, name, version=''):
        """引擎不给 fontFamily 时存进工程的名字——问引擎问来的（learn_default）。问之前按 ENGINE_DEFAULT 算"""
        with self._lock:
            self._default_name = str(name or '').strip().strip('"\'').strip() or ENGINE_DEFAULT
            self._learned = bool(name)
            self.engine_version = str(version or '')

    @property
    def default_name(self):
        return self._default_name

    def is_default(self, raw):
        """这个 fontFamily 的值对引擎来说就是「默认」：没填，或者等于引擎默认字体的名字（引擎把它存进工程了）"""
        return self.resolve(raw)[1] == 'default'

    @staticmethod
    def is_retired(raw):
        """引擎停用的名字（ENGINE_RETIRED）：引擎把它画成内嵌的 Hanken Grotesk"""
        return _norm(raw) in _RETIRED_KEYS

    def default_family(self):
        """引擎的默认字体在这台机器上由哪个族画：默认名字是它有的字体（0.2.9 起内嵌的 Hanken Grotesk）就是它；
        问过引擎、它的默认名字却不是清单里的字体（0.2.8 存的是 "Cabinet Grotesk"，可它并没有这个字体），那就和写了
        个不认识的名字一样，走兜底。没问过、清单里也没有：说不清引擎会怎么画，返回 None"""
        fam = self.families.get(self._default_name)
        if fam is not None and fam.faces:
            return fam
        return self.fallback_family() if self._learned else None

    def _generic(self):
        """「无衬线」这一类的通用字体在这台机器上对应的族：有就是它（按字重、倾斜挑字面），没有走第一个登记的字面"""
        if sys.platform != 'linux':
            fam = self.families.get(GENERIC_SANS)
            if fam is not None and fam.faces:
                return fam
        return None

    def fallback_family(self):
        """引擎遇到不认识的字体名时拿哪个族来画。它的查找顺序是（concat-text 的 pick_face）：按名字找 → 找「无衬线」
        这一类的通用字体 → 库里第一个字面。通用字体在 macOS、Windows 上 fontdb 认的是 Arial；Linux 上取 fontconfig
        配置里的 sans-serif 别名（我们带的那套里是 FreeSans、Arial 这类），镜像里都没装——所以是第一个登记的字面
        （成品镜像里实测；tools/font_verify.py 每次都查这几款没被装进镜像）"""
        fam = self._generic()
        if fam is not None:
            return fam
        return self.families.get(self._lenders[0]['family']) if self._lenders else None

    def fallback_face(self, weight=400, italic=False):
        """兜底时用的那张字面：是通用字体时按字重、倾斜挑；是第一个登记的字面时就是它，字重不跟"""
        fam = self._generic()
        if fam is not None:
            return fam.face(weight, italic)
        return self._lenders[0]['face'] if self._lenders else None

    def default_labels(self):
        """字体下拉里「默认」那一项的文字（中文、英文）：默认的西文字体，和它缺的字借给谁的字体
        （「默认（思源黑体 / Hanken Grotesk）」）"""
        fam = self.default_family()
        if fam is None:
            return {'zh': '默认', 'en': 'Default'}
        west = (fam.label, fam.en)
        east = None
        if not fam.han:
            face = next((f for _ch, f, how in self.cast(fam, '永汉字', 400, False) if how == 'borrow'), None)
            lent = self.families.get(face['family']) if face is not None else None
            if lent is not None:
                east = (lent.label, lent.en)
        if east:
            return {'zh': '默认（%s / %s）' % (east[0], west[0]), 'en': 'Default (%s / %s)' % (east[1], west[1])}
        return {'zh': '默认（%s）' % west[0], 'en': 'Default (%s)' % west[1]}

    def own_face(self, fam, code, weight=400, italic=False):
        """引擎画这个码位时用不用 fam 自己的字面：主字面（见 Family.face）画得了就返回它，画不了返回 None——
        那就得向别的字面借（见 lender）。族里另一张字面（比如正体）有这个字也不算自己画：引擎只从主字面找，
        找不到就按「彩色、倾斜一致、字重最近、登记在先」在所有字面里挑"""
        face = fam.face(weight, italic) if fam is not None else None
        return face if face is not None and _in(face['ranges'], code) else None

    def missing(self, fam, text, weight=400, italic=False):
        """这段文字里 fam 这个族画不了的字符（去重，按出现顺序）——按这个字重、倾斜下它实际用的那张字面算"""
        out, seen = [], set()
        face = fam.face(weight, italic) if fam is not None else None
        if face is None:
            return out
        for ch in str(text or ''):
            o = ord(ch)
            if ch.isspace() or o in seen or is_skip_code(o):
                continue
            seen.add(o)
            if not _in(face['ranges'], o):
                out.append(ch)
        return out

    def _covers(self, entry, code):
        i = bisect.bisect_right(entry['starts'], code) - 1
        return i >= 0 and entry['ranges'][i][1] >= code

    def _nearest(self, code, weight, italic):
        """引擎（concat-text 的 nearest）现借来画这个码位的那张字面；哪个字面都没有返回 None。
        能自己上色的字面排在所有别的字面前面（表情总是借彩色表情字体，字重再重也是）；其余按（倾斜与否一致， 字重差）
        最小，打平取先登记的。字重按字面声明的那个算：可变字体引擎也只按声明的字重画"""
        try:
            weight = min(900, max(100, int(round(float(weight or 400)))))
        except (TypeError, ValueError):
            weight = 400
        best = None
        for e in self._lenders:
            if not self._covers(e, code):
                continue
            key = (0 if e['color'] else 1, e['slant'] != bool(italic), abs(e['weight'] - weight))
            if best is None or key < best[0]:
                best = (key, e)
        return best[1] if best else None

    def lender(self, ch, weight=400, italic=False):
        """所选字体没有的一个字，单独放在开头时引擎会交给哪个字面的族；哪个字体都没有时返回 None。
        放在一句话中间时还可能沿用前面刚借来的字面，那个见 cast"""
        e = self._nearest(ord(ch), weight, italic)
        return e['family'] if e else None

    def fallback_of(self, chars, weight=400, italic=False):
        """这些字符引擎会交给谁来画：全部落到同一个字体时返回它，否则 None（界面说「系统里别的字体」）"""
        hit = None
        for ch in chars:
            fam = self.lender(ch, weight, italic)
            if fam is None or (hit is not None and hit != fam):
                return None
            hit = fam
        return hit

    def own_face(self, fam, code, weight=400, italic=False):
        """引擎画这个码位时用不用 fam 自己的字面：主字面（见 Family.face）画得了就返回它，画不了返回 None——
        那就得向别的字面借（见 cast）。族里另一张字面（比如正体）有这个字也不算自己画：引擎只看主字面"""
        face = fam.face(weight, italic) if fam is not None else None
        return face if face is not None and _in(face['ranges'], code) else None

    def cast(self, fam, text, weight=400, italic=False, own=None):
        """引擎画这段文字时每个字符用哪张字面——照它的流程走一遍（concat-text 的 assign）。
        返回 [(字符, 字面 或 None, 怎么画的)]，怎么画的：
          'own'    这个族自己的主字面
          'borrow' 向别的字面借的（或跟着前一个借来的字走的组合符号）
          'tofu'   跟着前一个字符走的组合符号，那张字面里也没有它：引擎不去借，拿那张字面的缺字框画（方框或空白）
          'none'   哪个字面都没有（引擎画成空框）
        fam 是兜底的族时（引擎不认识的字体名）字面不是从这个族里挑的，用 own 直接给（见 fallback_face）。
        规则，一行一行来：
          · 组合符号（声调、变音符号）、肤色、连接符跟着前一个字符的字面走；
          · 主字面有这个字就用主字面；
          · 上一个字符刚借来的字面能画这个字 → 沿用它（一行外文不要拆成好几种字体）；
          · 不然在这段文字前面借过的字面里（按借的先后）找能画的；
          · 再不然现借一个：彩色的优先，其次倾斜一致、字重最近，打平取先登记的（见 lender）"""
        if own is None:
            own = fam.face(weight, italic) if fam is not None else None
        try:
            want = min(900, max(100, int(round(float(weight or 400)))))
        except (TypeError, ValueError):
            want = 400
        lines = str(text or '').split('\n')
        if lines and lines[-1] == '':
            lines.pop()
        out, borrowed = [], []
        for line in lines:
            if line.endswith('\r'):
                line = line[:-1]
            last = 0                      # 这一行上一个字符用的：0 = 自己的字面，k = borrowed[k - 1]
            for at, ch in enumerate(line):
                o = ord(ch)
                has = own is not None and _in(own['ranges'], o)
                follows = at > 0 and joins(ch)
                if follows:
                    k = last
                    if k and not _in(borrowed[k - 1]['ranges'], o):
                        out.append((ch, borrowed[k - 1], 'tofu'))
                        continue
                    if not k and not has:
                        out.append((ch, own, 'tofu' if own is not None else 'none'))
                        continue
                elif has:
                    k = 0
                elif last and _in(borrowed[last - 1]['ranges'], o):
                    k = last
                else:
                    k = next((i + 1 for i, b in enumerate(borrowed) if _in(b['ranges'], o)), 0)
                    if not k:
                        e = self._nearest(o, want, italic)
                        if e is not None:
                            borrowed.append(e['face'])
                            k = len(borrowed)
                last = k
                out.append((ch, borrowed[k - 1], 'borrow') if k else (ch, own, 'own' if has or follows else 'none'))
        return out

    def missing(self, fam, text, weight=400, italic=False):
        """这段文字里 fam 这个族画不了的字符（去重，按出现顺序）"""
        out, seen = [], set()
        if fam is None or not fam.every:
            return out
        for ch, _face, how in self.cast(fam, text, weight, italic):
            o = ord(ch)
            if how == 'own' or ch.isspace() or o in seen or is_skip_code(o):
                continue
            seen.add(o)
            out.append(ch)
        return out

    @staticmethod
    def show_mark(ch):
        """单独列出组合符号时前面垫一个虚线圆（◌́），不然它只是飘着的一撇"""
        return '\u25cc' + ch if joins(ch) and unicodedata.category(ch) in ('Mn', 'Me') else ch

    def _lender_font(self, font_of, code, weight, italic):
        """样张用：引擎会借来画这个码位的那张字面对应的 Pillow 字体；哪个字体都没有时 None"""
        e = self._nearest(code, weight, italic)
        return font_of(e['face']) if e else None

    # ---- 发给引擎之前

    def fix_args(self, tool, args):
        """把参数里所有 fontFamily 换成实际可用的族名：对得上的常见名字换成它对应的字体；什么都不对的去掉
        （引擎用它自己的默认字体），免得被它拿最先登记的字面来画、随机器变。清单没建起来时原样返回"""
        if tool not in FONT_TOOLS or not isinstance(args, dict) or not self.ready:
            return args
        try:
            return self._fix(args, 0)[0]
        except Exception as e:
            log.warning('font fix: %s', str(e)[:120])
            return args

    def _fix(self, node, depth):
        if isinstance(node, dict):
            out, changed = None, False
            fam = node.get('fontFamily')
            if isinstance(fam, str):
                target, status = self.resolve(fam)
                if status in ('alias', 'guess', 'unknown'):
                    out = dict(node)
                    if target:
                        out['fontFamily'] = target
                    else:
                        out.pop('fontFamily', None)
                    changed = True
            if depth < 8:
                for k, v in node.items():
                    if isinstance(v, (dict, list)):
                        nv, c = self._fix(v, depth + 1)
                        if c:
                            out = dict(node) if out is None else out
                            out[k] = nv
                            changed = True
            return (out if changed else node), changed
        if isinstance(node, list) and depth < 8:
            out, changed = None, False
            for i, v in enumerate(node):
                if isinstance(v, (dict, list)):
                    nv, c = self._fix(v, depth + 1)
                    if c:
                        out = list(node) if out is None else out
                        out[i] = nv
                        changed = True
            return (out if changed else node), changed
        return node, False

    # ---- 给界面

    def api_list(self):
        def order(fam):
            g = fam.group
            if g == 'zh':
                return (0, ZH_ORDER.index(fam.family) if fam.family in ZH_ORDER else len(ZH_ORDER), fam.label, fam.family)
            return ([g0 for g0, _a, _b in GROUP_ORDER].index(g), 0, fam.label, fam.family)
        out = []
        # 引擎停用的名字不列：选了也是画成 Hanken Grotesk（Mac 上系统里就装着 Helvetica Neue）
        for fam in sorted((f for f in self.families.values() if f.listed and f.faces and _norm(f.family) not in _RETIRED_KEYS),
                          key=order):
            out.append({'family': fam.family, 'en': fam.en, 'label': fam.label, 'group': fam.group,
                        'weights': fam.weights, 'han': fam.han, 'latin': fam.latin, 'emoji': fam.emoji})
        default = self.default_family()
        return {'default': (default.family if default else ''), 'default_label': self.default_labels(),
                'groups': [{'id': g, 'zh': a, 'en': b} for g, a, b in GROUP_ORDER],
                'families': out}

    def _font_for(self, raw, weight, italic):
        """一个 fontFamily 的值 → (画它的族, 主字面, 怎么来的)。没填、等于引擎默认字体的名字：引擎的默认字体；
        引擎不认识的名字：兜底的族和字面（引擎就是这样画的，样张和提示照它来）；别的就是对的那个族"""
        fam_name, status = self.resolve(raw)
        own = None
        if status == 'default':
            fam = self.families.get(self._default_name)
            if fam is None or not fam.faces:
                # 默认名字不是引擎有的字体（0.2.8 的 "Cabinet Grotesk"）：引擎拿兜底字面画，字重不跟
                fam, own = self.fallback_family(), self.fallback_face(weight, italic)
                if not self._learned:
                    fam, own = None, None
        elif status == 'unknown':
            fam, own = self.fallback_family(), self.fallback_face(weight, italic)
        else:
            fam = self.families.get(fam_name) if fam_name else None
        return fam, own, status

    def check(self, raw, text, weight=400, italic=False):
        """界面用：这个字体名实际对应哪个字体、这段文字里哪些字它画不了、会由哪个字体来画（照引擎的流程，见 cast）"""
        fam, own, status = self._font_for(raw, weight, italic)
        miss, seen, lent, lenders, boxes, gone = [], set(), [], set(), [], []
        if fam is not None and fam.every:
            for ch, face, how in self.cast(fam, text, weight, italic, own):
                o = ord(ch)
                if how == 'own' or ch.isspace() or o in seen or is_skip_code(o):
                    continue
                seen.add(o)
                miss.append(ch)
                if how == 'borrow':
                    lent.append(self.show_mark(ch))       # 组合符号前面垫一个虚线圆，不然列表里只是飘着的一撇
                    lenders.add(face['family'])
                elif how == 'tofu':
                    boxes.append(self.show_mark(ch))    # 组合符号：不去借，画成缺字框
                else:
                    gone.append(ch)                # 哪个字体都没有：引擎拿主字面的缺字框画（方框，或者空白）
        fb_name = lenders.pop() if len(lenders) == 1 and not gone and lent else None
        fb = self.families.get(fb_name) if fb_name else None
        # missing：这个族自己画不了的全部字符（原样）；lent：其中由别的字面画的；boxes：其中画成缺字框的组合符号；
        # undrawable：其中哪个字体都没有的。lent、boxes 是给界面显示的：组合符号前面垫了虚线圆（◌̄）
        return {'requested': raw or '', 'status': status, 'family': (fam.family if fam else ''),
                'label': (fam.label if fam else ''), 'en': (fam.en if fam else ''), 'weights': (fam.weights if fam else []),
                'missing': miss[:80], 'missing_total': len(miss), 'lent': lent[:80], 'lent_total': len(lent), 'boxes': boxes[:40],
                'undrawable': gone[:40], 'undrawable_total': len(gone),
                'fallback': (fb.label if fb else ''), 'fallback_family': (fb.family if fb else '')}

    # ---- 样张

    cache_dir = ''

    def _font_path(self, face):
        """字面对应的字体文件：系统里的直接用；引擎内嵌的抠出来存成文件（抠过一次就记住）"""
        if face['index'] >= 0:
            return face['path'], face['index']
        key = (face['path'], face['offset'])
        if key not in self._carved:
            with open(face['path'], 'rb') as f:
                f.seek(face['offset'])
                blob = f.read(face['length'])
            out_dir = os.path.join(self.cache_dir or tempfile.gettempdir(), 'fonts')
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, 'embedded-%08x.ttf' % ((face['offset'] * 2654435761) & 0xFFFFFFFF))
            part = path + '.part'
            with open(part, 'wb') as f:
                f.write(blob)
            os.replace(part, path)
            self._carved[key] = (path, 0)
        return self._carved[key]

    def _font(self, face, px):
        """Pillow 的字体对象，按（文件、字面、字号）缓存。返回 (字体, 是不是彩色字体, 缩放比例)。

        位图格式的彩色表情字体（Noto Color Emoji）只有固定的几档字号，Pillow 按 109 磅打开、再按比例缩放
        """
        from PIL import ImageFont
        path, index = self._font_path(face)
        key = (path, index, px)
        f = self._font_cache.get(key)
        if f is None:
            if len(self._font_cache) > 96:
                self._font_cache.clear()
            scale, size = 1.0, px
            try:
                font = ImageFont.truetype(path, px, index=index)
            except OSError:
                if not face['color']:
                    raise
                size = next(n for n in (109, 128, 136) if _loads(ImageFont, path, index, n))
                font = ImageFont.truetype(path, size, index=index)
                scale = float(px) / size
            f = self._font_cache[key] = (font, bool(face['color']), scale)
        return f

    def _cast_rows(self, fam, lines, weight, italic, own=None):
        """把各行连成一段文字交给 cast（引擎在这段文字里借过的字面跨行留着），再按行拆回来 → [[(字符, 字面, 怎么画的)]]"""
        rows, plan = [], self.cast(fam, '\n'.join(lines), weight, italic, own)
        for line in lines:
            rows.append(plan[:len(line)])
            plan = plan[len(line):]
        return rows

    def _sample_layout(self, fam, weight, italic, text, px, max_w, min_px, own=None):
        """样张怎么排：每行画哪些字、各用哪张字面、字号多大。返回
        (各行, 字号, 空格多宽, 最宽的一行多宽, 从末尾截掉过没有, 行的上下沿)；一个字都画不了时返回 None
        （全是借来的也照画，引擎就是这样画的；缺字框、哪个字体都没有的字留空）。
        每行是一串 (字符, (字体, 彩色, 缩放) 或 None)。哪个字面画哪个字符照引擎的流程算（见 cast）；own 是兜底时直接给的主字面。
        文字太宽放不下时缩小字号，行高不变（界面按固定高度显示样张，行高跟着变的话缩小的字又被拉回原样）；
        缩到 min_px 还放不下才从末尾截掉、换成省略号"""
        if own is None:
            own = fam.face(weight, italic)
        if own is None:
            return None
        lines = [ln[:80] for ln in str(text or '').replace('\r', '').split('\n') if ln.strip()]
        if len(lines) > 2:
            lines = lines[:2] + ['…']
        if not lines:
            lines = [SAMPLE_EMOJI if fam.emoji and not fam.han else SAMPLE_ZH if fam.han else SAMPLE_LATIN]
        pad = 6

        def build(lines, size):
            rows, drew = [], False
            for plan in self._cast_rows(fam, lines, weight, italic, own):
                row = []
                for ch, face, how in plan:
                    item = None
                    if not ch.isspace() and not is_skip_code(ord(ch)) and how in ('own', 'borrow'):
                        item = self._font(face, size)
                        drew = True
                    row.append((ch, item))
                rows.append(row)
            return rows, drew

        def measure(rows, size):
            """(最宽的一行多宽, 空格多宽)。空格的宽窄不影响最宽一行的算法，各算各的"""
            space = self._font(own, size)[0].getlength(' ')
            return max(sum(_advance(ch, it, space, size) for ch, it in row) for row in rows), space

        rows, drew = build(lines, px)
        if not drew:
            return None
        size, cut = px, False
        widest, space = measure(rows, size)
        if widest + pad * 2 > max_w:
            size = max(min_px, int(px * (max_w - pad * 2) / widest))     # 放不下：按比例缩小字号重来，行高不变
            rows, _drew = build(lines, size)
            widest, space = measure(rows, size)
            if widest + pad * 2 > max_w:
                # 缩到下限还放不下：从最长的那一行末尾一个一个截掉，最后一个字换成省略号
                cut = True
                parts = [list(ln) for ln in lines]
                while widest + pad * 2 > max_w and max(len(x) for x in parts) > 1:
                    longest = max(range(len(parts)), key=lambda i: len(parts[i]))
                    parts[longest].pop()
                    lines = [''.join(x) for x in parts]
                    rows, _drew = build(lines, size)
                    widest, space = measure(rows, size)
                parts[-1][-1] = '…'
                trial_lines = [''.join(x) for x in parts]
                trial, drew = build(trial_lines, size)
                if drew and measure(trial, size)[0] + pad * 2 <= max_w:
                    lines, rows = trial_lines, trial
                    widest, space = measure(rows, size)
        return rows, size, space, widest, cut, _line_box(build(lines, px)[0])

    def render_sample(self, raw, weight, text, px=40, max_w=640, italic=False, min_px=36):
        """用这个字体把一段文字画成透明底、白字的图（PNG 字节）。哪个字面画哪个字符照引擎的流程算（见 cast）。
        一个字都画不了时返回 None。
        文字太宽放不下时先缩小字号，缩到 min_px 还放不下才从末尾截掉、换成省略号（见 _sample_layout）"""
        fam, own, _status = self._font_for(raw, weight, italic)
        if fam is None:
            return None
        layout = self._sample_layout(fam, weight, italic, text, px, max_w, min_px, own)
        if layout is None:
            return None
        rows, size, space, widest, _cut, (ascent, descent) = layout
        from PIL import Image, ImageDraw
        pad, gap, margin = 6, 4, px
        line_h = ascent + descent
        box_w = min(widest + pad * 2, max_w + pad * 2)
        box_h = len(rows) * line_h + (len(rows) - 1) * gap + pad * 2
        # 画布四周多留一个字号，画完再按实际墨迹裁回来：有的字比字体自己报的上下沿还高（站酷小薇体），
        # 按申报的尺寸建画布，超出的部分就被裁掉了（2026-12-13 核实时样张里的「嗯」缺了头尾）。行高照旧按原字号算
        img = Image.new('RGBA', (int(box_w + margin * 2), int(box_h + margin * 2)), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        for n, row in enumerate(rows):
            x, base = float(margin + pad), margin + pad + ascent + n * (line_h + gap)
            for ch, item in row:
                x += _advance(ch, item, space, size)
                if item is None:
                    continue
                font, color, scale = item
                if color and scale != 1:
                    _paste_bitmap_glyph(img, draw, ch, font, scale, x, base)
                elif color:
                    draw.text((x, base), ch, font=font, anchor='rs', embedded_color=True)
                else:
                    draw.text((x, base), ch, font=font, anchor='rs', fill=(255, 255, 255, 255))
        bb = img.getchannel('A').getbbox()
        if bb is None:
            return None
        left, top, right, bottom = margin, margin, margin + int(box_w), margin + int(box_h)
        img = img.crop((max(0, min(left, bb[0] - pad)), max(0, min(top, bb[1] - pad)),
                        min(img.width, max(right, bb[2] + pad)), min(img.height, max(bottom, bb[3] + pad))))
        buf = io.BytesIO()
        img.save(buf, 'PNG')
        return buf.getvalue()


def _line_box(rows):
    """样张一行的上下沿：按这一行用到的字体各自量（彩色表情按缩放后的算）。传入的行要按原字号排"""
    used = [it for row in rows for _ch, it in row if it]
    return (max(f.getmetrics()[0] * k for f, _c, k in used), max(f.getmetrics()[1] * k for f, _c, k in used))


def _advance(ch, item, space, size):
    """样张里一个字符占多宽：有字体的按字体量的算；空格按主字体的空格；画不出来的（哪个字体都没有）留三分之一格"""
    if item:
        return item[0].getlength(ch) * item[2]
    return space if ch.isspace() else size // 3


def _loads(ImageFont, path, index, size):
    try:
        ImageFont.truetype(path, size, index=index)
        return True
    except OSError:
        return False


def _paste_bitmap_glyph(img, draw, ch, font, scale, x, baseline):
    """位图彩色表情：先按字体自己的大字号画在一张小图上，缩小后贴到基线上"""
    from PIL import Image, ImageDraw
    asc, desc = font.getmetrics()
    w = int(font.getlength(ch)) + 8
    big = Image.new('RGBA', (max(w, 4), asc + desc + 8), (0, 0, 0, 0))
    ImageDraw.Draw(big).text((2, asc + 4), ch, font=font, anchor='ls', embedded_color=True)
    small = big.resize((max(1, int(round(big.width * scale))), max(1, int(round(big.height * scale)))), Image.LANCZOS)
    img.alpha_composite(small, (max(0, int(round(x - small.width + 2 * scale))), max(0, int(round(baseline - (asc + 4) * scale)))))


# ---------------------------------------------------------------- 问引擎：它的默认字体

DEFAULT_CACHE = 'engine-default.json'


def _engine_key(binary):
    """引擎文件的身份：路径、大小、改动时间。换了引擎（升级、改指到别的版本）就重新问"""
    real = _real_binary(binary)
    try:
        st = os.stat(real)
    except OSError:
        return ''
    return '%s|%d|%d' % (real, st.st_size, st.st_mtime_ns)


def _probe_default(binary, work, timeout=90):
    """起一个一次性的引擎：建一个临时工程、加一条不写字体的标题，读回引擎自己填的 fontFamily。
    返回 (名字, 引擎版本)；问不到抛异常"""
    import queue
    import subprocess
    import time
    env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy')}
    env['CONCAT_MCP_ROOTS'] = work
    p = subprocess.Popen([binary, '--mcp', 'headless'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env)
    q = queue.Queue()

    def pump():
        try:
            for raw in p.stdout:
                q.put(raw)
        finally:
            q.put(None)

    threading.Thread(target=pump, daemon=True, name='font-probe-io').start()
    end = time.monotonic() + timeout
    rid = [0]

    def send(obj):
        p.stdin.write((json.dumps(obj) + '\n').encode('utf-8'))
        p.stdin.flush()

    def call(method, params):
        rid[0] += 1
        send({'jsonrpc': '2.0', 'id': rid[0], 'method': method, 'params': params})
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise OSError('engine timeout')
            try:
                raw = q.get(timeout=left)
            except queue.Empty:
                raise OSError('engine timeout')
            if raw is None:
                raise OSError('engine exited')
            try:
                m = json.loads(raw)
            except ValueError:
                continue                       # 引擎偶尔在 stdout 上写一行别的
            if m.get('id') == rid[0]:
                if 'error' in m:
                    raise OSError('engine error: %s' % str(m['error'])[:80])
                return m.get('result') or {}

    def tool(name, args):
        res = call('tools/call', {'name': name, 'arguments': args})
        text = '\n'.join(c.get('text', '') for c in res.get('content', []) if c.get('type') == 'text')
        if res.get('isError'):
            raise OSError('%s: %s' % (name, text[:80]))
        try:
            return json.loads(text)
        except ValueError:
            return None

    try:
        send({'jsonrpc': '2.0', 'method': 'initialize', 'params': {
            'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'luna-sync', 'version': '1.0'}}})
        send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        version = str((tool('concat_version', {}) or {}).get('concat') or '')
        tool('project_create', {'location': work, 'name': 'font-probe'})
        path = os.path.join(work, 'font-probe')
        # 和工作台加标题是同一个调用：style 里不写 fontFamily
        tool('edit_apply', {'path': path, 'command': {'op': 'addTextClip', 'start': 1, 'duration': 1, 'above': True,
                                                      'style': {'content': 'A', 'fontSize': 0.1}}})
        doc = tool('project_get', {'path': path}) or {}
        name = ''
        for tl in (doc.get('project') or doc).get('timelines') or []:
            for c in tl.get('clips') or []:
                if c.get('kind') == 'text':
                    name = str((c.get('text') or {}).get('fontFamily') or '')
        if not name:
            raise OSError('engine gave no default font')
        try:
            tool('project_close', {'path': path, 'save': False})
        except OSError:
            pass
        return name, version
    finally:
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()


def learn_default(binary, cache_dir, timeout=90):
    """引擎不给 fontFamily 时把标题存成哪个字体——问引擎。引擎版本不同答案不同（0.2.8 存的是 "Cabinet Grotesk"，
    0.2.9 起是 Hanken Grotesk），Mac、Windows 上用的又是机器上自己装的引擎，所以不写死。
    答案按引擎文件记在 cache_dir 里，之后启动直接读；没有记录才起一个一次性的引擎问（几秒）。问不到就按
    ENGINE_DEFAULT，返回 ('', '')"""
    key = _engine_key(binary)
    if not key:
        return '', ''
    path = os.path.join(cache_dir or tempfile.gettempdir(), DEFAULT_CACHE)
    try:
        with open(path, encoding='utf-8') as f:
            hit = json.load(f)
        if isinstance(hit, dict) and hit.get('key') == key and hit.get('family'):
            return str(hit['family']), str(hit.get('version') or '')
    except (OSError, ValueError):
        pass
    work = os.path.join(cache_dir or tempfile.gettempdir(), 'font-probe')
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    try:
        try:
            name, version = _probe_default(binary, work, timeout)
        except Exception as e:                  # 引擎起不来、超时、答非所问：都当没问到，下次启动再试
            log.warning('font default probe: %s', str(e)[:160])
            return '', ''
    finally:
        shutil.rmtree(work, ignore_errors=True)
    part = path + '.part'
    with open(part, 'w', encoding='utf-8') as f:
        json.dump({'key': key, 'family': name, 'version': version}, f)
    os.replace(part, path)
    return name, version


# ---------------------------------------------------------------- 全局的一份

_lock = threading.Lock()
_state = {'catalog': None, 'dirs': None, 'binary': '', 'cache_dir': '', 'install': False}


def configure(engine_binary='', cache_dir='', font_dirs=None, install=False):
    """记下引擎和字体目录的位置。已经建好的清单作废，下次用时重建。
    install=True：建清单之前先把排最前面的思源黑体字面备好（install_first）——正式运行时开着，测试不开"""
    with _lock:
        if _state['catalog'] is not None and _state['binary'] == engine_binary and _state['cache_dir'] == cache_dir:
            return
        # 没有引擎就没有要备的
        _state.update(catalog=None, dirs=font_dirs, binary=engine_binary, cache_dir=cache_dir,
                      install=bool(install and engine_binary))


def get():
    """字体清单（第一次用时建；之后直接返回）。清单要建在字面备好之后：清单里记的引擎登记顺序才和引擎看到的一样"""
    with _lock:
        cat = _state['catalog']
        if cat is None:
            if _state['install']:
                install_first()
            cat = Catalog(_state['dirs'], _state['binary'])
            cat.cache_dir = _state['cache_dir']
            _state['catalog'] = cat
    return cat.build()


def warm():
    """服务启动后在后台先把清单建好，省得用户第一次用字体时等；正式运行时再问一次引擎它的默认字体"""
    try:
        cat = get()
        if _state['install'] and _state['binary']:
            name, version = learn_default(_state['binary'], _state['cache_dir'])
            if name:
                cat.set_default(name, version)
    except Exception as e:
        log.warning('font warm: %s', str(e)[:160])


def start_background():
    threading.Thread(target=warm, daemon=True, name='font-catalog').start()


def fix_args(tool, args):
    """见 Catalog.fix_args；清单没建起来时原样返回"""
    try:
        return get().fix_args(tool, args)
    except Exception as e:
        log.warning('font fix: %s', str(e)[:120])
        return args


if __name__ == '__main__':
    # python3 font_catalog.py install-first [目录]：镜像构建时取一次。热补丁升级上来的镜像里没有，应用起引擎之前自己会补
    _args = [a for a in sys.argv[1:] if a != 'install-first']
    _made = install_first(*_args[:2])
    print('font faces: ' + (', '.join(os.path.basename(p) for p in _made) or 'nothing to do'))
