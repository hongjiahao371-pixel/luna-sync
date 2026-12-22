# -*- coding: utf-8 -*-
"""字体清单（app/font_catalog.py）：剪辑引擎能用的字体有哪些、每个字体能画哪些字、
常见字体名怎么对应、发给引擎之前怎么改写。

背景（2026-12，读 Concat 0.2.9 的源码并上机验证）：引擎只认装在字体目录里的字体和它内嵌的字体，族名一字不差才生效；
填了别的名字（楷体、微软雅黑……）不报错，直接拿它最先登记的那个字面来画——哪一款取决于 fonts.conf 和字体的扫描顺序。
用户说的「选了字体，有些字没用上」就是这个。

字体文件解析用手搓的最小字体来测（只有 name / cmap / OS/2 / post / fvar 几张表，够解析器读）；
解析器和 fontTools 逐字面对照过（随应用打包的 10 个字体、引擎内嵌的 53 个字面码位全部一致），
这里钉住的是规则本身。另外拿仓库 fonts/ 里随应用打包的真字体核对名字对应和覆盖范围的说法。
"""
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO, 'app')
BUNDLED = os.environ.get('LUNA_TEST_FONTS') or os.path.join(REPO, 'fonts')
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
import font_catalog as fc  # noqa: E402


def _u16(*v):
    return struct.pack('>%dH' % len(v), *v)


def _u32(*v):
    return struct.pack('>%dI' % len(v), *v)


def _sfnt(tables):
    """表目录 + 各张表 → 一个字体文件的字节"""
    tags = sorted(tables)
    body = b''
    directory = b''
    for tag in tags:
        data = tables[tag]
        directory += tag + _u32(0, 12 + 16 * len(tags) + len(body), len(data))
        body += data + b'\0' * (-len(data) % 4)
    return b'\x00\x01\x00\x00' + _u16(len(tags), 0, 0, 0) + directory + body


def _name_table(records, extra=()):
    """records: [(nameID, 文本)] 记成 Windows 英文；extra: [(nameID, 语言, 文本, 平台)]"""
    items = [(3, 1, 0x409, nid, txt) for nid, txt in records] + [(3, 1, lid, nid, txt) for nid, lid, txt in extra]
    strs, recs = b'', b''
    for pid, eid, lid, nid, txt in items:
        raw = txt.encode('utf-16-be')
        recs += _u16(pid, eid, lid, nid, len(raw), len(strs))
        strs += raw
    return _u16(0, len(items), 6 + 12 * len(items)) + recs + strs


def _name_table_mac(records):
    """[(nameID, 字节)] 记成 Mac Roman 平台（平台 1、编码 0）"""
    items = [(1, 0, 0, nid, raw) for nid, raw in records]
    strs, recs = b'', b''
    for pid, eid, lid, nid, raw in items:
        recs += _u16(pid, eid, lid, nid, len(raw), len(strs))
        strs += raw
    return _u16(0, len(items), 6 + 12 * len(items)) + recs + strs


def _cmap4(segments):
    """format 4：segments [(起, 止, idDelta)]，每段 idRangeOffset=0；末尾补 0xFFFF 段"""
    segs = list(segments) + [(0xFFFF, 0xFFFF, 1)]
    n = len(segs)
    sub = _u16(4, 16 + 8 * n, 0, 2 * n, 2, 0, 2 * n - 2)
    sub += _u16(*[e for _s, e, _d in segs]) + _u16(0) + _u16(*[s for s, _e, _d in segs])
    sub += _u16(*[d & 0xFFFF for _s, _e, d in segs]) + _u16(*([0] * n))
    return _u16(0, 1) + _u16(3, 1) + _u32(12) + sub


def _cmap4_array(codes):
    """format 4 走字形号数组的那一种：一段 (起, 止)，字形号逐个列在数组里，0 表示这个码位没有字形"""
    codes = list(codes)
    start = codes[0][0]
    sub = _u16(4, 0, 0, 4, 4, 1, 0)
    sub += _u16(codes[-1][0], 0xFFFF) + _u16(0) + _u16(start, 0xFFFF) + _u16(0, 1) + _u16(4, 0)
    sub += _u16(*[g for _c, g in codes])
    return _u16(0, 1) + _u16(3, 1) + _u32(12) + sub


def _cmap12(groups):
    sub = _u16(12, 0) + _u32(16 + 12 * len(groups), 0) + _u32(len(groups)) + b''.join(_u32(s, e, g) for s, e, g in groups)
    return _u16(0, 1) + _u16(3, 10) + _u32(12) + sub


def _cmap(*records):
    """[(平台, 编码, 子表字节)] → 一张 cmap 表（子表偏移相对整张表的开头）"""
    out, off = _u16(0, len(records)), 4 + 8 * len(records)
    for pid, eid, sub in records:
        out += _u16(pid, eid) + _u32(off)
        off += len(sub)
    return out + b''.join(sub for _p, _e, sub in records)


def _placed_in_collection(data, delta):
    """把一张字面放进集合文件的第 delta 字节处：表目录里各表的偏移要加上 delta（集合文件的规范：表偏移相对
    整个文件的开头）。表里面的偏移（比如 cmap 里各子表的偏移）相对那张表自己，不动"""
    num = struct.unpack_from('>H', data, 4)[0]
    b = bytearray(data)

    def add(pos):
        b[pos:pos + 4] = _u32(struct.unpack_from('>I', b, pos)[0] + delta)
    for i in range(num):
        tag = bytes(b[12 + i * 16: 16 + i * 16])
        off = struct.unpack_from('>I', b, 20 + i * 16)[0]
        add(12 + i * 16 + 8)
    return bytes(b)


def _os2(weight=400, italic=False, mono=False, oblique=False, width=5):
    b = bytearray(78)
    if oblique:
        b[0:2] = _u16(4)                                                   # 倾斜位只在 OS/2 版本不低于 4 时才算
    b[4:6] = _u16(weight)
    b[6:8] = _u16(width)                                                   # usWidthClass：5 = 正常宽度
    b[62:64] = _u16((0x0001 if italic else 0) | (0x0200 if oblique else 0))    # fsSelection：斜体位（第 0 位）、倾斜位（第 9 位）
    if mono:
        b[35] = 9                      # panose 的比例：9 = 等宽
    return bytes(b)


def _post(fixed=False, angle=0):
    b = bytearray(32)
    b[4:8] = _u32(angle & 0xFFFFFFFF)            # italicAngle（Fixed）
    b[12:16] = _u32(1 if fixed else 0)
    return bytes(b)


def _fvar(lo, hi):
    return _u16(1, 0, 16, 2, 1, 20, 0, 16) + b'wght' + _u32((lo << 16) & 0xFFFFFFFF, 400 << 16, (hi << 16) & 0xFFFFFFFF) + _u16(0, 256)


LATIN = ((0x30, 0x39), (0x41, 0x5A))            # 0-9 A-Z
HAN = ((0x4E00, 0x4E10), (0x65E5, 0x65E5), (0x6C38, 0x6C38))   # 一小段汉字，加上「日」「永」


def _font(family='Test Font', sub='Regular', weight=400, italic=False, ranges=LATIN, typographic=None,
          extra_names=(), mono=False, fixed=False, wght=None, cmap=None, name=None, pad=0, oblique=False, angle=0,
          color=False, head=False, os2=None, width=5):
    """一个最小的 TrueType 字体；能画的码位 = ranges 里那些区间。pad 再添一张占位表，把文件撑大；
    oblique / angle：OS/2 的倾斜位、post 表的倾角；color：带一张空的 COLR 表（解析器据此认成彩色字体）；
    head：带一张 head 表（整体校正值在第 8 字节）"""
    tables = {
        # 引擎不登记没有 PostScript 名字（第 6 号）的字体，所以合成的字体都带上一个
        b'name': name if name is not None else _name_table(
            [(1, family), (2, sub), (6, family.replace(' ', '') + '-' + sub.replace(' ', ''))]
            + ([(16, typographic), (17, sub)] if typographic else []), extra_names),
        b'cmap': cmap if cmap is not None else _cmap4([(s, e, 0x100) for s, e in ranges]),
        b'OS/2': os2 if os2 is not None else _os2(weight, italic, mono, oblique, width),
        b'post': _post(fixed, angle),
    }
    if color:
        tables[b'COLR'] = bytes(16)
    if head:
        tables[b'head'] = bytes(54)
    if wght:
        tables[b'fvar'] = _fvar(*wght)
    if pad:
        tables[b'DATA'] = bytes(pad)
    return _sfnt(tables)


def _ttc(*fonts):
    """几个字体文件的字节 → 一个集合文件（ttcf 头 + 各字面；表偏移相对整个文件）"""
    start = 12 + 4 * len(fonts)
    offsets, body = [], b''
    for data in fonts:
        offsets.append(start + len(body))
        body += _placed_in_collection(data, start + len(body))
    return b'ttcf' + _u32(0x00010000, len(fonts)) + b''.join(_u32(o) for o in offsets) + body


def _tables_at(data, base):
    """base 处那张字面的各张表 → {标签: 字节}"""
    out = {}
    for i in range(struct.unpack_from('>H', data, base + 4)[0]):
        tag, _s, off, ln = struct.unpack_from('>4sIII', data, base + 12 + 16 * i)
        out[tag] = bytes(data[off:off + ln])
    return out


def _codes(ranges):
    out = set()
    for a, b in ranges:
        out.update(range(a, b + 1))
    return out


def _write(directory, name, data):
    path = os.path.join(directory, name)
    with open(path, 'wb') as f:
        f.write(data)
    return path


# ---------------------------------------------------------------- 解析

class ParseSfntTests(unittest.TestCase):

    def test_reads_family_subfamily_weight_and_covered_code_points(self):
        face, = fc.parse_sfnt(_font(family='Demo Sans', sub='Bold', weight=700, ranges=((0x41, 0x5A), (0x4E00, 0x4E02))))
        self.assertEqual((face['family'], face['sub'], face['weight'], face['italic']), ('Demo Sans', 'Bold', 700, False))
        self.assertEqual(face['ranges'], [(0x41, 0x5A), (0x4E00, 0x4E02)])
        self.assertEqual(face['names'], ['Demo Sans'])
        self.assertEqual(face['n_codes'], 29)

    def test_typographic_family_wins_over_the_old_family_name(self):
        """同一族的粗体字面，老的族名是「X Bold」、排版族名是「X」：要按「X」归到一族里，字重才凑得齐。
        引擎内嵌的 Hanken Grotesk / Inter / Montserrat 和随应用打包的霞鹜文楷 Medium 都是这样存的"""
        face, = fc.parse_sfnt(_font(family='Demo Bold', sub='Regular', weight=700, typographic='Demo'))
        self.assertEqual((face['family'], face['sub']), ('Demo', 'Regular'))
        self.assertIn('Demo Bold', face['names'])                  # 老名字留着当别名：用户照老名字填也能对上
        self.assertEqual(face['primary'], ['Demo'])                # 但引擎只认正名：老名字不在其中
        plain, = fc.parse_sfnt(_font(family='Plain Face'))
        self.assertEqual(plain['primary'], ['Plain Face'])         # 没有排版族名的：老族名就是正名

    def test_a_chinese_only_typographic_family_is_the_name_the_engine_knows(self):
        """站酷小薇体就是这样存的：排版族名只有中文一条、英文名记在老族名下。引擎有排版族名就只认它——
        2026-12-12 在成品镜像里实测：填「ZCOOL XiaoWei」引擎不认，填「站酷小薇体」才认"""
        face, = fc.parse_sfnt(_font(family='Demo Kai', extra_names=[(1, 0x804, '示例楷体'), (16, 0x804, '示例楷体')]))
        self.assertEqual(face['family'], '示例楷体')
        self.assertEqual(face['primary'], ['示例楷体'])
        self.assertIn('Demo Kai', face['names'])                          # 英文名留着当别名

    def test_typographic_names_in_several_languages_are_all_primary(self):
        face, = fc.parse_sfnt(_font(family='Demo Bold', typographic='Demo', extra_names=[(16, 0x804, '示例'), (1, 0x804, '示例 粗')]))
        self.assertEqual(face['family'], 'Demo')
        self.assertEqual(face['primary'], ['Demo', '示例'])

    def test_a_font_without_a_postscript_name_is_not_registered(self):
        """引擎（fontdb）不登记没有 PostScript 名字（name 表第 6 号）的字体——有了族名也不行"""
        tbl = _name_table([(1, 'No Ps Name'), (2, 'Regular')])
        self.assertEqual(fc.parse_sfnt(_font(name=tbl)), ())
        tbl = _name_table([(1, 'Has Ps Name'), (6, 'HasPsName-Regular')])
        face, = fc.parse_sfnt(_font(name=tbl))
        self.assertEqual(face['family'], 'Has Ps Name')

    def test_mac_roman_records_keep_english_and_drop_mislabelled_bytes(self):
        """有的中文字体把 GBK 字节记在 Mac Roman 平台名下，按 Mac Roman 解出来是一串像乱码的可打印字符"""
        name = _name_table([(1, 'Demo Song')]) + b''
        # 换成只有 Mac 记录的版本
        raw = '示例宋体'.encode('gbk')
        tbl = _name_table_mac([(1, b'Demo Song'), (1, raw), (6, b'DemoSong-Regular')])
        face, = fc.parse_sfnt(_font(name=tbl))
        self.assertEqual(face['family'], 'Demo Song')
        self.assertNotIn(raw.decode('mac_roman'), face['names'])

    def test_weight_comes_from_the_subfamily_name_when_there_is_no_os2_table(self):
        data = _font(family='Old Face', sub='SemiBold')
        base = 0
        num = struct.unpack_from('>H', data, 4)[0]
        tables = {}
        for i in range(num):
            tag, _c, off, ln = struct.unpack_from('>4sIII', data, 12 + i * 16)
            tables[tag] = data[off: off + ln]
        del tables[b'OS/2']
        face, = fc.parse_sfnt(_sfnt(tables))
        self.assertEqual(face['weight'], 600)

    def test_italic_and_monospace_flags(self):
        up, = fc.parse_sfnt(_font(mono=True))
        self.assertTrue(up['mono'])
        self.assertFalse(up['italic'])
        ob, = fc.parse_sfnt(_font(sub='Oblique', italic=True, fixed=True))
        self.assertTrue(ob['italic'])
        self.assertTrue(ob['mono'])

    def test_variable_font_reports_its_weight_axis(self):
        face, = fc.parse_sfnt(_font(wght=(100, 900)))
        self.assertEqual(face['wght'], (100, 900))

    def test_every_face_in_a_collection_is_listed_with_its_own_index(self):
        a, b = _font(family='Coll Sans'), _font(family='Coll Serif')
        # 集合文件：头 12 字节 + 每张字面一个偏移；字面自己的表偏移相对整个文件的开头（规范如此，
        # 2026-12-12 第一版按「相对字面自己」写，思源黑体的 .ttc 一个字面都读不出来）
        a = _placed_in_collection(a, 20)
        b = _placed_in_collection(b, 20 + len(a))
        ttc = b'ttcf' + _u32(0x00010000, 2) + _u32(20, 20 + len(a)) + a + b
        with tempfile.TemporaryDirectory() as d:
            path = _write(d, 'Coll.ttc', ttc)
            faces = fc.scan_file(path)
        self.assertEqual([(f['family'], f['index'], f['ranges']) for f in faces],
                         [('Coll Sans', 0, [(0x30, 0x39), (0x41, 0x5A)]), ('Coll Serif', 1, [(0x30, 0x39), (0x41, 0x5A)])])

    def test_code_points_mapped_to_glyph_zero_do_not_count_as_covered(self):
        """format 4 的整段映射里，恰好加成 0 的那个码位是没有字形的"""
        face, = fc.parse_sfnt(_font(ranges=((0x41, 0x5A),), cmap=_cmap4([(0x41, 0x5A, -0x4B)])))
        self.assertEqual(face['ranges'], [(0x41, 0x4A), (0x4C, 0x5A)])
        # 走字形号数组的那一种：0 号字形不算
        face2, = fc.parse_sfnt(_font(ranges=((0x41, 0x45),), cmap=_cmap4_array([(0x41, 0), (0x42, 10), (0x43, 11), (0x44, 0), (0x45, 12)])))
        self.assertEqual(face2['ranges'], [(0x42, 0x43), (0x45, 0x45)])

    def test_format_12_groups_starting_at_glyph_zero_do_not_count(self):
        face, = fc.parse_sfnt(_font(ranges=((0x4E00, 0x4E02),), cmap=_cmap12([(0x4E00, 0x4E02, 0), (0x4E10, 0x4E12, 5)])))
        self.assertEqual(face['ranges'], [(0x4E10, 0x4E12)])

    def test_a_unicode_subtable_is_preferred_over_a_mac_roman_one(self):
        mac = _u16(0, 262, 0) + bytes([c & 0xFF for c in range(1, 257)])               # format 0：256 字节的字形号表
        uni = _cmap4([(0x41, 0x43, 0x100)])[12:]               # 去掉表头，只留子表
        both = _u16(0, 2) + _u16(1, 0) + _u32(20) + _u16(3, 1) + _u32(20 + len(mac)) + mac + uni
        face, = fc.parse_sfnt(_font(ranges=((0x41, 0x43),), cmap=both))
        self.assertEqual(face['ranges'], [(0x41, 0x43)])

    def test_every_unicode_subtable_counts_and_the_rest_do_not(self):
        """引擎（ttf-parser）按顺序过一遍 Unicode 编码的子表，哪张查得到都算有；别的平台的子表不看"""
        bmp = _cmap4([(0x41, 0x43, 0x100)])[12:]                       # 去掉表头，只留子表
        full = _cmap12([(0x4E00, 0x4E01, 9), (0x1F600, 0x1F600, 0)])[12:]
        mac = _u16(0, 262, 0) + bytes([c & 0xFF for c in range(1, 257)])               # format 0：256 字节的字形号表
        everything = [(0x41, 0x43), (0x4E00, 0x4E01)]

        face, = fc.parse_sfnt(_font(cmap=_cmap((3, 1, bmp), (3, 10, full))))
        self.assertEqual(face['ranges'], everything)
        face, = fc.parse_sfnt(_font(cmap=_cmap((3, 10, full), (0, 4, bmp))))          # 顺序无所谓，Unicode 平台的全算
        self.assertEqual(face['ranges'], everything)
        for pid, eid in ((1, 0), (3, 0), (3, 2), (3, 3), (3, 4), (3, 5), (3, 6), (3, 7), (3, 8), (3, 9)):
            face, = fc.parse_sfnt(_font(cmap=_cmap((pid, eid, mac if pid == 1 else bmp))))     # 不算的：Mac Roman、Windows 的各种编码
            self.assertEqual(face['ranges'], [], (pid, eid))
        face, = fc.parse_sfnt(_font(cmap=_cmap((3, 10, bmp))))                          # (3,10) 只认全字库的两种格式
        self.assertEqual(face['ranges'], [])

    def test_a_subtable_that_cannot_be_read_is_skipped(self):
        """一张子表坏了（长度越界、读一半没了）：当它没有，别的子表照算"""
        bmp = _cmap4([(0x41, 0x43, 0x100)])[12:]
        full = _cmap12([(0x4E00, 0x4E01, 9)])[12:]
        broken = _u16(12, 0) + _u32(99999, 1) + _u32(0x4E00, 0x4E01, 9)          # 长度写着 99999，其实只有这么点
        table = _cmap((3, 10, broken), (3, 1, bmp), (0, 4, _u32(9999)[:2] + _u32(0, 262, 0)))   # 第三张的偏移越界
        face, = fc.parse_sfnt(_font(cmap=table))
        self.assertEqual(face['ranges'], [(0x41, 0x43)])
        arr = _cmap4_array([(0x41, 1), (0x42, 2), (0x43, 3), (0x44, 4), (0x45, 5)])[12:]
        face, = fc.parse_sfnt(_font(cmap=_cmap((3, 10, broken), (3, 1, arr))))
        self.assertEqual(face['ranges'], [(0x41, 0x45)])
        # 字形号数组的最后一个越出了表的长度：读到哪儿算哪儿，前面的照算
        data = bytearray(_font(cmap=_cmap((3, 10, broken), (3, 1, arr))))
        entry = 12 + 16 * sorted([b'OS/2', b'cmap', b'name', b'post']).index(b'cmap')
        struct.pack_into('>I', data, entry + 12, struct.unpack_from('>I', data, entry + 12)[0] - 2)
        face, = fc.parse_sfnt(bytes(data))
        self.assertEqual(face['ranges'], [(0x41, 0x44)])

    def test_the_less_common_subtable_formats_are_read(self):
        """format 6（trim）、10（32 位移位）、13（多对一）：字形号是 0 的码位不算有"""
        f6 = _u16(6, 10 + 4 * 4, 0, 0x4E00, 4) + _u16(3, 0, 5, 6)
        f10 = _u16(10, 0) + _u32(20 + 2 * 3, 0) + _u32(0x20000, 3) + _u16(4, 0, 7)
        f13 = _u16(13, 0) + _u32(16 + 12 * 2, 0) + _u32(2) + _u32(0x4E10, 0x4E12, 0) + _u32(0x5200, 0x5201, 8)
        table = _cmap((0, 2, f6), (0, 4, f10), (0, 5, f13))
        self.assertEqual(fc._cmap_codes(table, 0, len(table)), {0x4E00, 0x4E02, 0x4E03, 0x20000, 0x20002, 0x5200, 0x5201})

    def test_slant_is_what_the_engine_calls_an_italic_face(self):
        """引擎（fontdb）算不算倾斜的字面：OS/2 的斜体位或倾斜位、post 表的倾角不为 0，有一样就算"""
        for kw in ({'italic': True}, {'oblique': True}, {'angle': -300}, {'italic': True, 'angle': 5}):
            face, = fc.parse_sfnt(_font(**kw))
            self.assertTrue(face['slant'], kw)
        self.assertTrue(fc.parse_sfnt(_font(italic=True))[0]['italic'] and not fc.parse_sfnt(_font(oblique=True))[0]['italic'])
        face, = fc.parse_sfnt(_font())                                   # 「常规」位（第 6 位）和「加粗」位（第 5 位）是常有的，不算倾斜
        self.assertEqual((face['slant'], face['italic']), (False, False))
        for bits in (0x0040, 0x0020, 0x00C0, 0x0080, 0x0100):          # 「常规」「加粗」这些常有的位不算倾斜
            table = bytearray(_os2(weight=700))
            table[0:2] = _u16(4)
            table[62:64] = _u16(bits)
            self.assertFalse(fc.parse_sfnt(_font(os2=bytes(table)))[0]['slant'], hex(bits))
        table = bytearray(_os2())
        table[62:64] = _u16(0x0200)                                   # 倾斜位，但 OS/2 版本低于 4：不算
        self.assertFalse(fc.parse_sfnt(_font(os2=bytes(table)))[0]['slant'])
        face, = fc.parse_sfnt(_font(sub='Oblique'))                 # 只在名字里写着 Oblique、表里没有倾斜：引擎不算
        self.assertFalse(face['slant'])

    def test_garbage_is_not_a_font(self):
        for junk in (b'', b'\x00\x01\x00\x00' + _u16(999, 0, 0, 0), b'\x00\x01\x00\x00' + _u16(2, 0, 0, 0) + b'name' + _u32(0, 9999, 5) + b'cmap' + _u32(0, 12, 4),
                     os.urandom(64), b'OTTO' + _u32(0)[:2]):
            self.assertEqual(fc.parse_sfnt(junk), (), junk[:20])


# ---------------------------------------------------------------- 字重

class WeightTests(unittest.TestCase):

    def test_matching_follows_the_css_rule_the_engine_uses(self):
        """2026-12 对着引擎实测：思源黑体（400 / 700 两张字面）500 画常规、600 起画粗体；
        霞鹜文楷（400 / 500）500 起都画中等，700 也还是中等——它没有更粗的了，引擎也不加粗"""
        self.assertEqual([fc.pick_weight([400, 700], w) for w in (100, 300, 400, 500, 600, 700, 800, 900)],
                         [400, 400, 400, 400, 700, 700, 700, 700])
        self.assertEqual([fc.pick_weight([400, 500], w) for w in (300, 400, 500, 600, 700, 900)], [400, 400, 500, 500, 500, 500])
        self.assertEqual([fc.pick_weight([400], w) for w in (300, 400, 700, 900)], [400, 400, 400, 400])
        # fontdb 的两条特例：要的在 400 到 450 之间先看有没有 500 的，在 450 到 500 之间先看有没有 400 的
        self.assertEqual([fc.pick_weight([400, 500], w) for w in (401, 420, 449, 450, 475, 499)], [500, 500, 500, 400, 400, 400])
        self.assertEqual([fc.pick_weight([300, 600], w) for w in (100, 350, 500, 800)], [300, 300, 300, 600])   # 这边没有再往另一边找
        self.assertEqual([fc.pick_weight([700, 900], w) for w in (300, 500, 600, 1000)], [700, 700, 700, 900])
        self.assertEqual(fc.pick_weight([400, 700], 450.6), 400)            # 四舍五入成 451：在 450 到 500 之间
        self.assertEqual(fc.pick_weight([400, 700], 500.6), 700)            # 四舍五入成 501：往粗的找
        self.assertEqual(fc.pick_weight([300, 900], 40), 300)
        self.assertEqual(fc.pick_weight([], 700), 400)
        self.assertEqual(fc.pick_weight([400, 700], None), 400)

    def test_the_ui_lists_one_entry_per_real_face(self):
        self.assertEqual(fc.weight_options([400, 700]), [(400, True), (700, True)])       # 500、600、900 都落到这两张
        self.assertEqual(fc.weight_options([400, 500]), [(400, True), (500, True)])
        self.assertEqual(fc.weight_options([400]), [(400, True)])                          # 只有一种粗细的字体不列「粗体」
        self.assertEqual(fc.weight_options(list(range(100, 1000, 100))), [(400, True), (500, True), (600, True), (700, True), (900, True)])
        self.assertEqual(fc.weight_options([300, 400]), [(300, False), (400, True)])       # 标准档够不着的细体按实际值列出

    def test_every_standard_weight_is_offered_for_a_full_range_font(self):
        opts = fc.weight_options([400, 500, 600, 700, 900])
        self.assertEqual([w for w, _std in opts], [400, 500, 600, 700, 900])


# ---------------------------------------------------------------- 清单

def _kit(directory):
    """一小套字体：汉字两款 + 楷体（带中文名）+ 等宽 + 英文花字"""
    _write(directory, 'HeiTest-Regular.ttf', _font(family='Noto Sans CJK SC', ranges=LATIN + HAN))
    _write(directory, 'HeiTest-Bold.ttf', _font(family='Noto Sans CJK SC', sub='Bold', weight=700, ranges=LATIN + HAN))
    _write(directory, 'KaiTest-Light.ttf', _font(family='KaiTest Light', sub='Regular', typographic='KaiTest',
                                                  ranges=LATIN + HAN, extra_names=[(1, 0x804, '测试楷体'), (16, 0x804, '测试楷体')]))
    _write(directory, 'KaiTest-Regular.ttf', _font(family='KaiTest', ranges=LATIN + HAN))
    _write(directory, 'MonoTest.ttf', _font(family='MonoTest', ranges=LATIN + ((0x4E00, 0x4E10),), mono=True))
    _write(directory, 'BrushTest.ttf', _font(family='Ma Shan Zheng', ranges=HAN + ((0x41, 0x5A),)))
    _write(directory, 'notes.txt', b'not a font')
    return directory


def _build(directory, engine_binary=''):
    return fc.Catalog(font_dirs=[directory], engine_binary=engine_binary).build()


class CatalogTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='luna-fonts-')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))
        _kit(self.tmp)
        self.cat = _build(self.tmp)

    def test_weights_of_one_family_are_merged(self):
        fam = self.cat.families['Noto Sans CJK SC']
        self.assertEqual(fam.weights, [400, 700])
        self.assertEqual(fam.face(600)['sub'], 'Bold')          # 600 落到粗体那张字面
        self.assertEqual(fam.face(400)['sub'], 'Regular')

    def test_legacy_and_typographic_names_belong_to_the_same_family(self):
        fam = self.cat.families['KaiTest']
        self.assertEqual(fam.weights, [400])
        self.assertNotIn('KaiTest Light', self.cat.families)

    def test_grouping(self):
        g = {name: fam.group for name, fam in self.cat.families.items()}
        self.assertEqual(g, {'Noto Sans CJK SC': 'zh', 'KaiTest': 'zh', 'Ma Shan Zheng': 'zh', 'MonoTest': 'mono'})

    def test_labels_come_from_the_table_then_the_font_itself(self):
        self.assertEqual(self.cat.families['Noto Sans CJK SC'].label, '思源黑体')
        self.assertEqual(self.cat.families['KaiTest'].label, '测试楷体')
        self.assertEqual(self.cat.families['MonoTest'].label, 'MonoTest')

    def test_han_latin_emoji_flags(self):
        self.assertTrue(self.cat.families['KaiTest'].han and self.cat.families['KaiTest'].latin)
        self.assertFalse(self.cat.families['KaiTest'].emoji)

    def test_emoji_means_a_colour_emoji_font(self):
        """拉丁字体里也有几个单色的象形符号（DejaVu Sans 有 😀）：它是拉丁字体，不能列进「表情」一组。
        带彩色表、又能画面部表情的才算表情字体"""
        tmp = tempfile.mkdtemp(prefix='luna-fontemoji-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        # (_cmap4 / _cmap12 各是一整张只有一条记录的表，这里只要它们的子表：从第 12 字节起)
        pict = _cmap((3, 1, _cmap4([(s, e, 0x100) for s, e in LATIN])[12:]),
                    (3, 10, _cmap12([(0x1F600, 0x1F600, 0x200)])[12:]))
        _write(tmp, 'Plain.ttf', _font(family='PlainPict', cmap=pict))
        _write(tmp, 'Colour.ttf', _font(family='ColourPict', cmap=pict, color=True))
        cat = fc.Catalog(font_dirs=[tmp], engine_binary='').build()
        plain, colour = cat.families['PlainPict'], cat.families['ColourPict']
        self.assertTrue(plain.covers(0x1F600) and plain.latin)
        self.assertFalse(plain.emoji)
        self.assertEqual((plain.group, plain.label), ('other', 'PlainPict'))
        self.assertTrue(colour.emoji)
        self.assertEqual(colour.group, 'emoji')          # 彩色表情字体里也有数字：还是按表情字体列

    def test_the_list_for_the_ui_is_ordered_by_group_and_lists_only_usable_fonts(self):
        out = self.cat.api_list()
        self.assertEqual([(f['family'], f['group']) for f in out['families']][0], ('Noto Sans CJK SC', 'zh'))   # 常用的排在前
        self.assertEqual({f['family'] for f in out['families']}, {'Noto Sans CJK SC', 'KaiTest', 'Ma Shan Zheng', 'MonoTest'})
        self.assertEqual([g['id'] for g in out['groups']], ['zh', 'emoji', 'display', 'mono', 'other'])
        self.assertEqual(out['default'], '')                     # 引擎默认的字体这个测试环境里没有
        entry = next(f for f in out['families'] if f['family'] == 'Noto Sans CJK SC')
        self.assertEqual((entry['weights'], entry['han'], entry['label'], entry['group']), ([400, 700], True, '思源黑体', 'zh'))


class EngineEmbeddedTests(unittest.TestCase):

    def test_fonts_inside_the_engine_binary_are_found_through_the_wrapper_script(self):
        """容器里的 /usr/bin/concat 只是个两行的启动脚本，真正带内嵌字体的是它 exec 的那个文件"""
        tmp = tempfile.mkdtemp(prefix='luna-fonteng-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        blob = _font(family='Anton Pro', typographic='Anton', sub='Pro', weight=700, pad=1200)
        blob2 = _font(family='Anton', sub='Black', weight=900, pad=1200)
        # 同一个字体在文件里出现两次：只算一个
        data = bytearray(b'\0' * (21 << 20))
        data[1000: 1000 + len(blob)] = blob
        data[5000: 5000 + len(blob2)] = blob2
        data[9000: 9000 + len(blob)] = blob
        real = _write(tmp, 'concat', bytes(data))
        wrap = os.path.join(tmp, 'bin', 'concat')
        os.makedirs(os.path.dirname(wrap))
        with open(wrap, 'w') as f:
            f.write('#!/bin/sh\nexec %s "$@"\n' % real)
        faces = fc.scan_engine(wrap)
        self.assertEqual(sorted((f['family'], f['weight']) for f in faces), [('Anton', 700), ('Anton', 900)])
        self.assertTrue(all(f['path'] == real and f['index'] == -1 and f['offset'] > 0 for f in faces))
        by_weight = {f['weight']: f for f in faces}
        self.assertEqual(_read_slice(real, by_weight[700]), blob)          # 抠出来的字节就是放进去的那个字体
        self.assertEqual(_read_slice(real, by_weight[900]), blob2)
        cat = fc.Catalog(font_dirs=[], engine_binary=wrap).build()
        fam = cat.families['Anton']
        self.assertEqual((fam.weights, fam.group, sorted(fam.sources)), ([700, 900], 'display', ['engine']))
        self.assertTrue(all(e['family'] == 'Anton' for e in cat._lenders))     # 借字的时候也只从登记了的里面借

    def test_fonts_the_engine_does_not_register_are_left_out(self):
        """引擎程序里还嵌着界面用的字体（实测 Cantarell），它的文字库不登记：填这个名字引擎不认，画出来是别的字体。
        扫到了也不算它能用——选了它等于没选，用户还看不出来"""
        tmp = tempfile.mkdtemp(prefix='luna-fonteng-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        blob = _font(family='Cantarell', sub='Regular', weight=400, pad=1200)
        data = bytearray(b'\0' * (21 << 20))
        data[1000: 1000 + len(blob)] = blob
        real = _write(tmp, 'concat', bytes(data))
        self.assertEqual(fc.scan_engine(real), [])
        self.assertEqual(fc.Catalog(font_dirs=[], engine_binary=real).build().families, {})
        # 自己装在字体目录里的同名文件当然能用：限定的是「引擎内嵌的」
        d = os.path.join(tmp, 'fonts')
        os.makedirs(d)
        _write(d, 'Cantarell.ttf', blob)
        cat = fc.Catalog(font_dirs=[d], engine_binary=real).build()
        self.assertEqual(sorted(cat.families['Cantarell'].sources), ['system'])

    def test_the_allowlist_is_clean(self):
        """名单是手抄的：默认字体得在里面；名字不能带多余的空白；归一化（忽略大小写、空格、连字符）后不能撞名"""
        self.assertIn(fc.ENGINE_DEFAULT, fc.ENGINE_FAMILIES)
        names = sorted(fc.ENGINE_FAMILIES)
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertEqual(name, name.strip(), name)
            self.assertNotIn('  ', name, name)
        self.assertEqual(len({fc._norm(n) for n in names}), len(names))
        self.assertTrue(all(fc._norm(n) for n in names))

    def test_a_small_binary_has_no_embedded_fonts(self):
        tmp = tempfile.mkdtemp(prefix='luna-fonteng-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        path = _write(tmp, 'concat', b'\x7fELF' + os.urandom(5000))
        self.assertEqual(fc.scan_engine(path), [])

    def test_a_missing_binary_is_not_an_error(self):
        self.assertEqual(fc.scan_engine('/nonexistent/concat'), [])


def _read_slice(path, face):
    with open(path, 'rb') as f:
        f.seek(face['offset'])
        return f.read(face['length'])


# ---------------------------------------------------------------- 名字 → 字体、缺字、改写

class ResolveTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.path.isdir(BUNDLED):
            raise unittest.SkipTest('仓库里没有 fonts/ 目录')
        cls.tmp = tempfile.mkdtemp(prefix='luna-fontreal-')
        cls.cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()

    @classmethod
    def tearDownClass(cls):
        __import__('shutil').rmtree(cls.tmp, ignore_errors=True)

    def test_the_bundled_fonts_are_all_there_with_their_chinese_names(self):
        cat = self.cat
        for family in ('LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL KuaiLe', '站酷小薇体',
                       'ZCOOL QingKe HuangYou', 'Long Cang', 'Zhi Mang Xing', 'Noto Color Emoji'):
            self.assertIn(family, cat.families, family)
        self.assertEqual(cat.families['LXGW WenKai'].weights, [400, 500])
        self.assertEqual(cat.families['Smiley Sans'].label, '得意黑')
        self.assertTrue(cat.families['Noto Color Emoji'].emoji)
        self.assertNotIn('ZCOOL XiaoWei', cat.families)                     # 英文名不是正名：它是「站酷小薇体」的别名
        self.assertEqual((cat.families['站酷小薇体'].en, cat.families['站酷小薇体'].label), ('ZCOOL XiaoWei', '站酷小薇体'))
        self.assertEqual((cat.families['Ma Shan Zheng'].en, cat.families['LXGW WenKai'].label), ('Ma Shan Zheng', '霞鹜文楷（楷体）'))

    def test_installed_names_resolve_to_themselves(self):
        for name in ('LXGW WenKai', 'Smiley Sans', 'ZCOOL KuaiLe', 'Noto Color Emoji'):
            self.assertEqual(self.cat.resolve(name), (name, 'ok'), name)

    def test_a_fonts_own_chinese_name_works_too(self):
        """引擎认字体自己的中文族名（实测「霞鹜文楷」「得意黑」都能用）：算「本来就有」，原样交给引擎"""
        self.assertEqual(self.cat.resolve('霞鹜文楷'), ('LXGW WenKai', 'ok'))
        self.assertEqual(self.cat.resolve('得意黑'), ('Smiley Sans', 'ok'))
        args = {'style': {'fontFamily': '得意黑'}}
        self.assertIs(self.cat.fix_args('title_add', args), args)

    def test_common_names_map_to_an_installed_font(self):
        cat = self.cat
        for name, target in (('楷体', 'LXGW WenKai'), ('KaiTi', 'LXGW WenKai'), ('STKaiti', 'LXGW WenKai'),
                             ('霞鹜新晴', 'LXGW WenKai'), ('Smiley Sans Oblique', 'Smiley Sans'),
                             ('ZCOOL XiaoWei', '站酷小薇体'), ('zcool xiaowei', '站酷小薇体'),
                             ('站酷快乐体', 'ZCOOL KuaiLe'), ('LXGW WenKai Medium', 'LXGW WenKai')):
            self.assertEqual(cat.resolve(name), (target, 'alias'), name)

    def test_matching_ignores_case_spaces_and_quotes(self):
        cat = self.cat
        self.assertEqual(cat.resolve('"lxgw wenkai"'), ('LXGW WenKai', 'alias'))
        self.assertEqual(cat.resolve('LXGW-WenKai'), ('LXGW WenKai', 'alias'))
        self.assertEqual(cat.resolve('  smiley SANS  '), ('Smiley Sans', 'alias'))

    def test_unknown_names_are_guessed_from_keywords_only_when_a_matching_font_exists(self):
        cat = self.cat
        self.assertEqual(cat.resolve('KaiTi-GB2312'), ('LXGW WenKai', 'alias'))
        self.assertEqual(cat.resolve('方正楷体简体'), ('LXGW WenKai', 'alias'))
        self.assertEqual(cat.resolve('华康楷书体'), ('LXGW WenKai', 'guess'))            # 对不上任何常见名字：按「楷」猜到楷体
        self.assertEqual(cat.resolve('Impact'), (None, 'unknown'))                     # 像标题黑体，但这个环境里没有对应的字体 → 不硬改
        self.assertEqual(cat.resolve('Source Han Serif SC'), (None, 'unknown'))        # 宋体这一类这里没装
        self.assertEqual(cat.resolve('NoSuchFont'), (None, 'unknown'))
        self.assertEqual(cat.resolve('PingFang SC'), (None, 'unknown'))               # 别名指向的思源黑体这个环境里没有 → 不硬改

    def test_empty_and_missing_mean_the_engine_default(self):
        for raw in (None, '', '  ', '""'):
            self.assertEqual(self.cat.resolve(raw), (None, 'default'))

    def test_a_css_style_list_takes_the_first_family_that_exists(self):
        self.assertEqual(self.cat.resolve('KaiTi, serif'), ('LXGW WenKai', 'alias'))
        self.assertEqual(self.cat.resolve('"Nope Sans", "Smiley Sans"'), ('Smiley Sans', 'ok'))
        self.assertEqual(self.cat.resolve('Nope Sans, serif'), (None, 'unknown'))

    def test_without_a_catalog_names_pass_through_unchanged(self):
        """清单没建起来（引擎不在、字体目录读不了）时不能把用户填的名字改成别的"""
        empty = fc.Catalog(font_dirs=[], engine_binary='').build()
        self.assertFalse(empty.ready)
        self.assertEqual(empty.resolve('楷体'), ('楷体', 'ok'))
        self.assertEqual(empty.resolve('A, B'), ('A', 'ok'))
        self.assertEqual(empty.fix_args('edit_apply', {'command': {'style': {'fontFamily': '楷体'}}}),
                         {'command': {'style': {'fontFamily': '楷体'}}})

    def test_an_alias_only_applies_when_its_font_is_installed(self):
        tmp = tempfile.mkdtemp(prefix='luna-fonts-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        _write(tmp, 'Only.ttf', _font(family='Only Sans', ranges=LATIN))
        cat = _build(tmp)
        self.assertEqual(cat.resolve('楷体'), (None, 'unknown'))        # 霞鹜文楷没装：不能把「楷体」指到不相干的字体上


def _in_ranges(face, ch):
    return any(a <= ord(ch) <= b for a, b in face['ranges'])


# ---------------------------------------------------------------- 引擎的默认字体、兜底字体

FAKE_ENGINE = r'''import json, sys
default = sys.argv[1]
for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if 'id' not in m:
        continue
    name = (m.get('params') or {}).get('name')
    out = None
    if name == 'concat_version':
        out = {'concat': '0.2.8'}
    elif name == 'project_get':
        out = {'project': {'timelines': [{'clips': [{'kind': 'text', 'text': {'content': 'A', 'fontFamily': default}}]}]}}
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {
        'content': [{'type': 'text', 'text': json.dumps(out) if out is not None else 'ok'}], 'isError': False}}) + '\n')
    sys.stdout.flush()
'''


class EngineDefaultTests(unittest.TestCase):
    """引擎不给 fontFamily 时存进工程的名字随版本变（0.2.8 是 "Cabinet Grotesk"，0.2.9 起是 Hanken Grotesk），
    Mac、Windows 上用的又是机器上自己装的引擎：所以问引擎，不写死"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='luna-fontdefault-')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))
        _kit(self.tmp)
        _write(self.tmp, 'HankenTest.ttf', _font(family='Hanken Grotesk', ranges=LATIN, pad=1200))
        self.with_hanken = _build(self.tmp)
        os.remove(os.path.join(self.tmp, 'HankenTest.ttf'))
        self.no_hanken = _build(self.tmp)

    @staticmethod
    def _engine(tmp, default):
        """一个假的引擎：只回答字体探问用到的那几个调用，标题的字体一律回 default"""
        script = _write(tmp, 'fake_engine.py', FAKE_ENGINE.encode('utf-8'))
        wrap = os.path.join(tmp, 'concat')
        with open(wrap, 'w') as f:
            f.write('#!/bin/sh\nexec %s %s "%s" "$@"\n' % (sys.executable, script, default.replace('"', '\\"')))
        os.chmod(wrap, 0o755)
        return wrap

    def test_asking_the_engine_its_default_font(self):
        wrap = self._engine(self.tmp, '"Cabinet Grotesk"')
        cache = os.path.join(self.tmp, 'cache')
        self.assertEqual(fc.learn_default(wrap, cache), ('"Cabinet Grotesk"', '0.2.8'))
        self.assertTrue(os.path.isfile(os.path.join(cache, fc.DEFAULT_CACHE)))       # 答案记下来了
        self.assertFalse(os.path.exists(os.path.join(cache, 'font-probe')))          # 临时工程删掉了
        with open(os.path.join(cache, fc.DEFAULT_CACHE), encoding='utf-8') as f:
            saved = json.load(f)
        self.assertEqual((saved['family'], saved['version'], saved['key']), ('"Cabinet Grotesk"', '0.2.8', fc._engine_key(wrap)))
        os.remove(os.path.join(self.tmp, 'fake_engine.py'))                          # 再问：读记录，不再起引擎
        self.assertEqual(fc.learn_default(wrap, cache), ('"Cabinet Grotesk"', '0.2.8'))

    def test_a_broken_engine_is_not_an_error(self):
        with open(os.path.join(self.tmp, 'cache'), 'w') as f:
            f.write('not json')
        cache = os.path.join(self.tmp, 'c2')
        os.mkdir(cache)
        with open(os.path.join(cache, fc.DEFAULT_CACHE), 'w') as f:
            f.write('{"key": "别的引擎", "family": "X"}')                             # 换过引擎：记录不算数，重新问
        self.assertEqual(fc.learn_default('/nonexistent/concat', cache), ('', ''))
        broken = self._engine(self.tmp, 'X')
        os.remove(os.path.join(self.tmp, 'fake_engine.py'))
        self.assertEqual(fc.learn_default(broken, cache), ('', ''))
        with open(os.path.join(cache, fc.DEFAULT_CACHE), encoding='utf-8') as f:   # 没问到：不给这个引擎留记录
            self.assertEqual(json.load(f), {'key': '别的引擎', 'family': 'X'})
        self.assertFalse(os.path.exists(os.path.join(cache, 'font-probe')))

    def test_the_default_font_is_only_claimed_once_the_engine_was_asked(self):
        """没问过引擎、清单里也没有它的默认字体：说不清引擎会怎么画，不下结论"""
        cat = self.no_hanken
        self.assertEqual(cat.default_name, fc.ENGINE_DEFAULT)
        self.assertIsNone(cat.default_family())
        self.assertEqual((cat.api_list()['default'], cat.api_list()['default_label']), ('', {'zh': '默认', 'en': 'Default'}))
        self.assertIsNone(cat.render_sample('', 400, 'abc'))
        self.assertEqual(cat.check('', '生日快乐')['family'], '')

    def test_an_older_engine_whose_default_is_not_a_font_it_has_draws_with_the_fallback(self):
        """0.2.8 存的是 "Cabinet Grotesk"，可它并没有这个字体：引擎拿兜底字面画，和写了个不认识的名字一样"""
        cat = self.no_hanken
        first = cat._lenders[0]
        self.assertFalse(cat.is_default('"Cabinet Grotesk"'))                        # 没问到之前：当成不认识的名字
        cat.set_default('"Cabinet Grotesk"', '0.2.8')
        self.assertEqual((cat.default_name, cat.engine_version), ('Cabinet Grotesk', '0.2.8'))
        self.assertEqual(cat.resolve('"Cabinet Grotesk"'), (None, 'default'))        # 带着引号、照原样存的那一个
        self.assertEqual(cat.resolve('Cabinet Grotesk'), (None, 'default'))
        self.assertEqual(cat.default_family().family, first['family'])
        fam, own, status = cat._font_for('"Cabinet Grotesk"', 700, True)
        self.assertEqual((status, fam.family), ('default', first['family']))
        self.assertIs(own, first['face'])                                           # 就是那一张字面：字重、斜体都不跟
        d = cat.check('"Cabinet Grotesk"', 'ABC')
        self.assertEqual((d['status'], d['family']), ('default', first['family']))   # 不说「没有安装」
        self.assertTrue(cat.api_list()['default'])
        # 样张：拿真的字体画一遍（合成的小字体只有几张表，Pillow 打不开）
        if os.path.isdir(BUNDLED):
            real = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()
            real.set_default('"Cabinet Grotesk"', '0.2.8')
            self.assertIsNotNone(real.render_sample('"Cabinet Grotesk"', 400, 'ABC'))
            self.assertIsNotNone(real.render_sample('NoSuchFont', 400, 'ABC'))

    def test_with_the_current_engine_the_default_is_hanken_grotesk(self):
        cat = self.with_hanken
        self.assertTrue(cat.is_default('Hanken Grotesk') and cat.is_default('" Hanken Grotesk "') and cat.is_default(''))
        self.assertTrue(cat.is_default(None))
        self.assertFalse(cat.is_default('Inter'))
        self.assertEqual(cat.default_family().family, 'Hanken Grotesk')
        self.assertEqual(cat.api_list()['default'], 'Hanken Grotesk')

    def test_the_names_the_engine_retired_are_drawn_by_the_bundled_font(self):
        """Helvetica Neue、Synonym 引擎曾经内嵌、后来拿掉了：填了它引擎不找系统里同名的，直接画成内嵌的 Hanken Grotesk
        （0.2.8、0.2.9 在 Mac 上实测都这样）。它和「默认」是两回事：0.2.8 的默认名字走的是兜底"""
        d = tempfile.mkdtemp(prefix='luna-fontretired-')
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        _write(d, 'HelveticaNeue.ttf', _font(family='Helvetica Neue', ranges=LATIN + HAN))
        hanken = _write(d, 'Hanken.ttf', _font(family='Hanken Grotesk', ranges=LATIN))
        _write(d, 'Hei.ttf', _font(family='Noto Sans CJK SC', ranges=LATIN + HAN))
        cat = _build(d)
        self.assertIn('Helvetica Neue', cat.families)                               # 系统里装着也没用
        self.assertEqual(cat.resolve('Helvetica Neue'), ('Hanken Grotesk', 'ok'))
        self.assertEqual(cat.resolve('"Synonym"'), ('Hanken Grotesk', 'ok'))        # 系统里没装也照样
        self.assertTrue(cat.is_retired(' Helvetica Neue '))
        self.assertFalse(cat.is_retired('Helvetica') or cat.is_default('Helvetica Neue'))
        self.assertEqual(cat.check('Helvetica Neue', '永')['family'], 'Hanken Grotesk')
        self.assertEqual(cat.check('Helvetica Neue', '永')['missing'], ['永'])     # 汉字照 Hanken 的规矩借
        self.assertNotIn('Helvetica Neue', [f['family'] for f in cat.api_list()['families']])   # 下拉里不列：选了也没用
        self.assertEqual(cat.fix_args('edit_apply', {'command': {'style': {'fontFamily': 'Helvetica Neue'}}}),
                         {'command': {'style': {'fontFamily': 'Helvetica Neue'}}})     # 原样交给引擎：引擎自己会换
        os.remove(hanken)                                                          # 清单里没有内嵌的 Hanken（没指引擎）：说不清
        self.assertEqual(_build(d).resolve('Helvetica Neue'), (None, 'unknown'))

    def test_fallback_on_linux_is_the_first_registered_face(self):
        """Linux：引擎先找「无衬线」的通用字体，我们带的配置里对不上任何装了的字体，于是拿库里第一个字面，字重不跟"""
        cat = self.no_hanken
        with unittest.mock.patch.object(fc.sys, 'platform', 'linux'):
            first = cat._lenders[0]
            self.assertEqual(cat.fallback_family().family, first['family'])
            self.assertIs(cat.fallback_face(700, True), first['face'])
            self.assertIs(cat.fallback_face(400), first['face'])

    def test_fallback_elsewhere_is_arial(self):
        """macOS、Windows 上 fontdb 给「无衬线」定的是 Arial：装了就用它，按字重、倾斜挑字面"""
        d = tempfile.mkdtemp(prefix='luna-fontarial-')
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        _write(d, 'A1.ttf', _font(family='HeiTest', ranges=LATIN + HAN))
        _write(d, 'Arial.ttf', _font(family='Arial', ranges=LATIN))
        _write(d, 'Arial Bold.ttf', _font(family='Arial', sub='Bold', weight=700, ranges=LATIN))
        cat = _build(d)
        with unittest.mock.patch.object(fc.sys, 'platform', 'darwin'):
            self.assertEqual(cat.fallback_family().family, 'Arial')
            self.assertEqual(cat.fallback_face(700)['sub'], 'Bold')
            self.assertEqual(cat.fallback_face(400)['sub'], 'Regular')
            plan = cat.cast(cat.fallback_family(), 'A永', 700, False, cat.fallback_face(700))
            self.assertEqual([(ch, how) for ch, _f, how in plan], [('A', 'own'), ('永', 'borrow')])
            self.assertEqual(plan[1][1]['family'], 'HeiTest')                        # Arial 没有的汉字向别的字体借
        with unittest.mock.patch.object(fc.sys, 'platform', 'linux'):
            self.assertIs(cat.fallback_face(700), cat._lenders[0]['face'])           # Linux 上不看 Arial：第一个登记的字面
            self.assertIs(cat.fallback_face(400), cat._lenders[0]['face'])

    def test_cast_takes_the_face_it_is_given(self):
        """兜底的族不让它自己按字重挑字面（引擎是拿库里第一个字面画，字重不跟）"""
        cat = self.no_hanken
        hei = cat.families['Noto Sans CJK SC']
        plan = cat.cast(hei, 'A', 700, False, hei.face(400))
        self.assertIs(plan[0][1], hei.face(400))

    def test_the_default_option_text_names_the_fonts_that_really_draw_it(self):
        """「默认（思源黑体 / Hanken Grotesk）」：西文是引擎默认的字体，它没有的汉字借给谁也照实际的算"""
        cat = self.with_hanken
        lender = next(f for _ch, f, how in cat.cast(cat.families['Hanken Grotesk'], '永汉字') if how == 'borrow')['family']
        self.assertEqual(cat.default_labels(), {'zh': '默认（%s / Hanken Grotesk）' % cat.families[lender].label,
                                                'en': 'Default (%s / Hanken Grotesk)' % cat.families[lender].en})
        self.assertEqual(cat.api_list()['default_label']['zh'], '默认（%s / Hanken Grotesk）' % cat.families[lender].label)
        self.assertEqual(cat.check('', '汉永')['family'], 'Hanken Grotesk')
        self.assertEqual(cat.check('', '永日')['fallback'], cat.families[lender].label)   # 两个汉字都借给同一个字体

    def test_the_internal_fonts_macos_hides_are_not_offered(self):
        """macOS 的内部字体（族名以点开头：.LastResort、.Aqua Kana……）引擎登记了、系统自己的应用却不列；下拉里也不能有"""
        d = tempfile.mkdtemp(prefix='luna-fonthidden-')
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        _write(d, 'LastResort.ttf', _font(family='.LastResort', ranges=LATIN + HAN))
        _write(d, 'Hei.ttf', _font(family='HeiTest', ranges=LATIN + HAN))
        cat = _build(d)
        self.assertIn('.LastResort', cat.families)                         # 引擎照样登记、缺字照样能借到：清单里留着
        self.assertEqual(cat.resolve('.LastResort'), ('.LastResort', 'ok'))
        self.assertEqual([f['family'] for f in cat.api_list()['families']], ['HeiTest'])

    def test_mac_font_dirs_follow_fontdb(self):
        """macOS 上引擎扫的目录和顺序照 fontdb：用户装的 → 系统的 → 字体册下载的 → 网络的 → 当前用户的"""
        with unittest.mock.patch.object(fc.os, 'listdir', return_value=[
                'com_apple_MobileAsset_AIModels', 'com_apple_MobileAsset_Font8', 'com_apple_MobileAsset_Font7']), \
                unittest.mock.patch.object(fc.os.path, 'expanduser', return_value='/Users/someone'):
            self.assertEqual(fc.mac_font_dirs(), [
                '/Library/Fonts', '/System/Library/Fonts',
                '/System/Library/AssetsV2/com_apple_MobileAsset_Font8', '/System/Library/AssetsV2/com_apple_MobileAsset_Font7',
                '/Network/Library/Fonts', '/Users/someone/Library/Fonts'])       # 不以 …_Font 开头的（AI 模型那类）不要
            with unittest.mock.patch.object(fc.sys, 'platform', 'darwin'), unittest.mock.patch.dict(os.environ, {'LUNA_FONT_DIRS': ''}):
                self.assertEqual(fc.default_font_dirs(), [d for d in fc.mac_font_dirs() if os.path.isdir(d)])


class AliasTableTests(unittest.TestCase):

    def test_alias_targets_and_role_families_are_real_names(self):
        known = set(fc.ZH_LABELS) | {'Noto Sans CJK TC', 'Noto Serif CJK TC', 'Noto Sans CJK JP', 'Noto Sans CJK KR', 'DejaVu Sans Mono', 'DejaVu Sans',
                                    'Anton', 'Bebas Neue', 'Archivo Black', 'Montserrat'}
        for target, names in fc.ALIASES:
            self.assertIn(target, known, target)
            self.assertTrue(names.split(), target)
        for role, names in fc.ROLE_FAMILIES.items():
            self.assertTrue(names, role)
            for name in names:
                self.assertIn(name, known, name)

    def test_no_alias_shadows_a_real_family_name(self):
        """别名表里的名字不能和某个真字体的族名撞车，否则那个字体自己反而对不上了"""
        real = {_norm(f) for f in list(fc.ZH_LABELS) + [t for t, _n in fc.ALIASES] + ['DejaVu Sans Mono', 'Hanken Grotesk', 'Noto Sans CJK JP']}
        for target, names in fc.ALIASES:
            for name in names.split():
                self.assertNotIn(_norm(name), real - {_norm(target)}, name)

    def test_one_alias_never_points_to_two_fonts(self):
        seen = {}
        for target, names in fc.ALIASES:
            for name in names.split():
                key = _norm(name)
                self.assertIn(seen.get(key), (None, target), '%s 既是 %s 又是 %s' % (name, seen.get(key), target))
                seen[key] = target

    def test_guess_keywords_are_lowercase_and_separator_free(self):
        for _role, keys in fc.GUESS_RULES:
            for key in keys:
                self.assertEqual(_norm(key), key, key)


def _norm(s):
    return fc._norm(s)


class MissingAndCheckTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.path.isdir(BUNDLED):
            raise unittest.SkipTest('仓库里没有 fonts/ 目录')
        cls.cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()

    def test_missing_characters_are_listed_once_in_order(self):
        miss = self.cat.missing(self.cat.families['Smiley Sans'], '龘靐生龘日\n靐')
        self.assertEqual(miss, ['龘', '靐'])

    def test_characters_no_font_needs_are_never_reported(self):
        """空白、控制符、零宽连接符、变体选择符：表情组合序列（家庭、肤色）靠它们拼起来，字体里本来就没有这些码位"""
        fam = self.cat.families['LXGW WenKai']
        self.assertEqual(self.cat.missing(fam, '生 日\n\t龘'), self.cat.missing(fam, '生日龘'))
        self.assertEqual(self.cat.missing(fam, '👨\u200d👩\u200d👧'), ['👨', '👩', '👧'])
        self.assertEqual(self.cat.missing(fam, '❤\ufe0f'), self.cat.missing(fam, '❤'))
        self.assertEqual(self.cat.missing(fam, ' \n\t'), [])
        self.assertEqual(self.cat.missing(None, '生日'), [])

    def test_which_font_draws_the_missing_characters(self):
        self.assertEqual((self.cat.lender('龘'), self.cat.fallback_of(['龘'])), ('LXGW WenKai', 'LXGW WenKai'))   # 只有霞鹜文楷有它
        self.assertEqual(self.cat.check('得意黑', '龘')['fallback'], '霞鹜文楷（楷体）')

    def test_a_font_reached_by_two_paths_is_listed_once(self):
        """同一个文件从两条路扫到（比如一个目录里放着指向它的链接）：只算一次"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'system'))
            _write(os.path.join(d, 'system'), 'a.ttf', _font(family='Coll Sans'))
            os.symlink(os.path.join(d, 'system', 'a.ttf'), os.path.join(d, 'link.ttf'))
            self.assertEqual([f['family'] for f in fc.scan_dirs([d, os.path.join(d, 'system')])], ['Coll Sans'])

    def test_check_tells_the_story_for_each_kind_of_name(self):
        out = self.cat.check('得意黑', '生日快乐龘')
        self.assertEqual((out['status'], out['family'], out['label'], out['missing'], out['missing_total']), ('ok', 'Smiley Sans', '得意黑', ['龘'], 1))
        self.assertEqual(self.cat.check('楷体', '生日快乐')['status'], 'alias')
        self.assertEqual(self.cat.check('', '生日快乐'), {'requested': '', 'status': 'default', 'family': '', 'label': '', 'en': '', 'weights': [],
                                                   'missing': [], 'missing_total': 0, 'lent': [], 'lent_total': 0, 'boxes': [],
                                                   'undrawable': [], 'undrawable_total': 0, 'fallback': '', 'fallback_family': ''})
        self.assertEqual(self.cat.check('NoSuchFont', '生日快乐')['status'], 'unknown')


class FixArgsTests(unittest.TestCase):

    def setUp(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        self.cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()

    def test_font_names_are_rewritten_everywhere_in_a_batch_command(self):
        cmd = {'path': '/p', 'command': {'op': 'batch', 'commands': [
            {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {'content': 'x', 'fontFamily': '楷体'}}},
            {'op': 'addTextClip', 'style': {'content': 'y', 'fontFamily': 'NoSuchFont'}},
            {'op': 'updateClip', 'clipId': 'c2', 'patch': {'text': {'fontFamily': 'lxgw wenkai', 'fontWeight': 700}}},
            {'op': 'addTextClip', 'style': {'content': 'z'}},
            {'op': 'trimClip', 'clipId': 'c9', 'delta': 0.5}]}}
        out = self.cat.fix_args('edit_apply', cmd)
        texts = [c for c in out['command']['commands'] if c['op'] == 'updateClip']
        self.assertEqual(texts[0]['patch']['text'], {'content': 'x', 'fontFamily': 'LXGW WenKai'})
        self.assertEqual(out['command']['commands'][1], {'op': 'addTextClip', 'style': {'content': 'y'}})   # 什么都不像：去掉，用引擎默认字体
        self.assertEqual(texts[1]['patch']['text'], {'fontFamily': 'LXGW WenKai', 'fontWeight': 700})   # 大小写不一样的也换成正名
        self.assertEqual(out['command']['commands'][3], {'op': 'addTextClip', 'style': {'content': 'z'}})
        self.assertIs(out['command']['commands'][4], cmd['command']['commands'][4])

    def test_the_callers_dict_is_not_modified(self):
        cmd = {'command': {'op': 'updateClip', 'patch': {'text': {'fontFamily': '楷体'}}}}
        self.cat.fix_args('edit_apply', cmd)
        self.assertEqual(cmd['command']['patch']['text'], {'fontFamily': '楷体'})

    def test_installed_names_and_non_string_values_are_left_alone(self):
        for value in ('LXGW WenKai', None, 400, ['a']):
            args = {'style': {'fontFamily': value}}
            self.assertIs(self.cat.fix_args('title_add', args), args)

    def test_only_tools_that_carry_text_styles_are_touched(self):
        for tool in ('project_get', 'timeline_read', 'preview_frame', 'export_start', 'effects_list'):
            args = {'fontFamily': '楷体'}
            self.assertIs(self.cat.fix_args(tool, args), args)
        self.assertEqual(self.cat.fix_args('captions_add', {'style': {'fontFamily': '楷体'}}), {'style': {'fontFamily': 'LXGW WenKai'}})

    def test_a_broken_argument_never_breaks_the_command(self):
        args = {'style': {'fontFamily': '楷体'}}
        orig = self.cat.resolve
        self.cat.resolve = lambda _raw: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            self.assertIs(self.cat.fix_args('title_add', args), args)
        finally:
            self.cat.resolve = orig


class SampleTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.path.isdir(BUNDLED):
            raise unittest.SkipTest('仓库里没有 fonts/ 目录')
        try:
            import PIL  # noqa: F401
        except Exception:
            raise unittest.SkipTest('Pillow is not installed')
        cls.tmp = tempfile.mkdtemp(prefix='luna-fontpng-')
        cls.cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()
        cls.cat.cache_dir = cls.tmp

    @classmethod
    def tearDownClass(cls):
        __import__('shutil').rmtree(cls.tmp, ignore_errors=True)

    def test_a_sample_is_a_png(self):
        png = self.cat.render_sample('霞鹜文楷', 700, '生日快乐 Happy')
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')

    def test_text_the_font_itself_cannot_draw_is_drawn_with_the_borrowed_faces(self):
        """龙藏体里没有「龘靐」：两个字都是借霞鹜文楷来画的，引擎也是这样画的——照样出样张。一个字都画不了才不出"""
        png = self.cat.render_sample('Long Cang', 400, '龘靐')
        self.assertIsNotNone(png)
        rows, _size, _space, _widest, _cut, _box = self.cat._sample_layout(self.cat.families['Long Cang'], 400, False, '龘靐', 80, 640, 36)
        self.assertEqual([it[0].getname()[0] for _ch, it in rows[0]], ['LXGW WenKai', 'LXGW WenKai'])
        self.assertIsNone(self.cat.render_sample('Long Cang', 400, '\U0010FFFF'))         # 哪个字体都没有这个字
        png = self.cat.render_sample('Smiley Sans', 700, '生日快乐龘靐')                  # 有它自己的字：照画，缺的借来画
        self.assertIsNotNone(png)

    def test_an_unknown_family_is_drawn_with_the_fallback_font(self):
        """引擎遇到不认识的名字拿兜底的字体画（这里没有 Arial，就是登记在最前的那张字面）：样张照它画，不返回空"""
        first = self.cat._lenders[0]
        self.assertIsNotNone(self.cat.render_sample('NoSuchFont', 700, 'abc'))
        d = self.cat.check('NoSuchFont', '生日快乐龘')
        self.assertEqual((d['status'], d['family'], d['label']), ('unknown', first['family'], self.cat.families[first['family']].label))
        self.assertEqual(d['missing'], [c for c in '生日快乐龘' if not _in_ranges(first['face'], c)])   # 兜底字面缺的字照常说清楚

    def test_long_text_is_shrunk_to_fit_and_only_then_cut(self):
        """样张最宽 640 像素。放不下时缩小字号、行高不变，整段文字都画出来；缩到下限（36）还放不下才从末尾截掉"""
        from PIL import Image
        fam = self.cat.families['LXGW WenKai']

        def layout(text):
            rows, size, _space, widest, cut, box = self.cat._sample_layout(fam, 400, False, text, 80, 640, 36)
            return rows, size, widest, cut, box
        rows, size, widest, cut, box = layout('生日快乐')
        self.assertEqual((size, cut, len(rows[0])), (80, False, 4))
        rows, size, widest, cut, box = layout('生日快乐' * 3)
        self.assertEqual((cut, len(rows[0])), (False, 12))                # 12 个字：缩小字号全画出来
        self.assertTrue(36 <= size < 80, size)
        self.assertLessEqual(widest + 12, 640)
        self.assertEqual(box, layout('生日快乐')[4])                      # 行高不变
        rows, size, widest, cut, box = layout('生日快乐' * 20)
        self.assertTrue(cut)
        self.assertLess(len(rows[0]), 80)
        self.assertEqual(rows[0][-1][0], '…')                             # 截掉之后最后一个字是省略号
        self.assertLessEqual(widest + 12, 640)
        small = Image.open(io.BytesIO(self.cat.render_sample('霞鹜文楷', 400, '生日快乐' * 3)))
        big = Image.open(io.BytesIO(self.cat.render_sample('霞鹜文楷', 400, '生日快乐')))
        self.assertEqual(small.size[1], big.size[1])                      # 图的高度不变，字小了、行没变
        self.assertLessEqual(small.size[0], 640 + 12)

    def test_glyphs_taller_than_the_metrics_the_font_reports_are_not_clipped(self):
        """有的字比字体自己报的上下沿还高（站酷小薇体的「嗯」「好」）：样张四周要留出空白，不能贴着边被裁掉"""
        from PIL import Image
        for fam, text in (('站酷小薇体', '嗯嗯好的'), ('ZCOOL KuaiLe', '生日快乐'), ('Ma Shan Zheng', '生日快乐囧'), ('Noto Color Emoji', '😀'),
                          ('LXGW WenKai', '龘靐'), ('得意黑', '生日快乐')):
            png = self.cat.render_sample(fam, 400, text, px=80)
            im = Image.open(io.BytesIO(png)).convert('RGBA')
            a = im.getchannel("A")
            w, h = a.size
            px = a.load()
            # 最外圈 5 圈像素全是透明的：墨迹没有贴到边上（贴到边上就是被裁了）
            busy = sum(1 for x in range(w) for y in list(range(5)) + list(range(h - 5, h)) if px[x, y]) + \
                sum(1 for y in range(h) for x in list(range(5)) + list(range(w - 5, w)) if px[x, y])
            self.assertEqual(busy, 0, '%s「%s」%s' % (fam, text, im.size))
            self.assertGreater(sum(a.histogram()[128:]), 200, (fam, text))                  # 画了东西

    def test_three_or_more_lines_keep_two_and_an_ellipsis(self):
        rows, _size, _space, _widest, cut, _box = self.cat._sample_layout(self.cat.families['LXGW WenKai'], 400, False, '一\n二\n三\n四', 80, 640, 36)
        self.assertEqual([''.join(ch for ch, _it in row) for row in rows], ['一', '二', '…'])
        self.assertFalse(cut)


class PrimaryFaceTests(unittest.TestCase):
    """主字面（引擎按字重、倾斜给这个族挑的那张）：先看倾斜与否一致，再按字重就近；主字面画不了的字才去借"""

    def setUp(self):
        tmp = tempfile.mkdtemp(prefix='luna-fontprimary-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        # Sans Pro：正体 400、700 都有 A B C；斜体只有一张 400 的，只有 A B。Slant：只有斜体字面，有 C
        fonts = (('a.ttf', _font(family='Sans Pro', sub='Regular', ranges=((0x41, 0x43),))),
                 ('b.ttf', _font(family='Sans Pro', sub='Bold', weight=700, ranges=((0x41, 0x43),))),
                 ('c.ttf', _font(family='Sans Pro', sub='Italic', weight=400, italic=True, ranges=((0x41, 0x42),))),
                 ('d.ttf', _font(family='Slant', sub='Oblique', weight=400, italic=True, ranges=((0x43, 0x43),))))
        for name, blob in fonts:
            _write(tmp, name, blob)
        self.cat = fc.Catalog(font_dirs=[tmp], engine_binary='').build()
        self.fam = self.cat.families['Sans Pro']

    def test_the_primary_face_matches_the_slant_first_then_the_weight(self):
        self.assertEqual(self.fam.face(400)['sub'], 'Regular')
        self.assertEqual(self.fam.face(700)['sub'], 'Bold')
        self.assertEqual(self.fam.face(500)['sub'], 'Regular')
        self.assertEqual(self.fam.face(700, italic=True)['sub'], 'Italic')      # 斜体只有 400 的：倾斜优先，字重不跟
        self.assertEqual(self.fam.face(400, italic=True)['sub'], 'Italic')
        slant = self.cat.families['Slant']
        self.assertEqual((slant.face(400)['sub'], slant.face(700, True)['sub']), ('Oblique', 'Oblique'))   # 只有斜体：正体也用它

    def test_the_style_preference_then_the_width(self):
        """要斜体：斜体 → 倾斜体 → 正体；要正体：正体 → 倾斜体 → 斜体。之前先比字宽：有正常宽度的就不用别的宽度"""
        tmp = tempfile.mkdtemp(prefix='luna-fontstyle-')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        # Slope：正体 + 一张只标了倾斜位的（OS/2 版本 4、第 9 位）。Lean：正体 + 斜体 + 倾斜体，都是 400
        _write(tmp, 'a.ttf', _font(family='Slope', ranges=((0x41, 0x43),)))
        _write(tmp, 'b.ttf', _font(family='Slope', sub='Oblique', oblique=True, ranges=((0x41, 0x43),)))
        _write(tmp, 'c.ttf', _font(family='Lean', ranges=((0x41, 0x43),)))
        _write(tmp, 'd.ttf', _font(family='Lean', sub='Italic', italic=True, ranges=((0x41, 0x43),)))
        _write(tmp, 'e.ttf', _font(family='Lean', sub='Oblique', oblique=True, ranges=((0x41, 0x43),)))
        # Angle：哪一位都没设，只有 post 表的倾角 → 也算斜体
        _write(tmp, 'f.ttf', _font(family='Angle', angle=-0x80000, ranges=((0x41, 0x43),)))
        # Width：正常宽度的 700 + 窄的（usWidthClass 3）400
        _write(tmp, 'g.ttf', _font(family='Width', weight=700, ranges=((0x41, 0x43),)))
        _write(tmp, 'h.ttf', _font(family='Width', sub='Condensed', weight=400, width=3, ranges=((0x41, 0x43),)))
        _write(tmp, 'i.ttf', _font(family='Narrow', sub='Condensed', weight=400, width=3, ranges=((0x41, 0x43),)))
        cat = fc.Catalog(font_dirs=[tmp], engine_binary='').build()
        slope, lean, angle, width, narrow = (cat.families[n] for n in ('Slope', 'Lean', 'Angle', 'Width', 'Narrow'))
        self.assertEqual((slope.face(400)['sub'], slope.face(700)['sub'], slope.face(400, True)['sub']), ('Regular', 'Regular', 'Oblique'))
        self.assertEqual((slope.face(400)['style'], slope.face(400, True)['style']), ('normal', 'oblique'))
        self.assertEqual((lean.face(400)['sub'], lean.face(400, True)['sub']), ('Regular', 'Italic'))    # 斜体排在倾斜体前面
        self.assertEqual((angle.face(400)['style'], angle.face(400)['slant']), ('italic', True))
        # 正常宽度那张是 700：先比字宽，字重输给字宽——要 400 也是它；只有窄的字体照用窄的
        self.assertEqual([(width.face(w)['sub'], width.face(w)['weight']) for w in (400, 500, 700, 900)], [('Regular', 700)] * 4)
        self.assertEqual((narrow.face(400)['sub'], narrow.face(400)['stretch']), ('Condensed', 75.0))

    def test_a_glyph_the_primary_face_lacks_is_borrowed_even_if_another_face_of_the_family_has_it(self):
        self.assertTrue(self.fam.covers(ord('C')))                  # 族里有字面能画 C（正体）
        self.assertEqual(self.cat.own_face(self.fam, ord('C'), 400, False)['sub'], 'Regular')
        self.assertIsNone(self.cat.own_face(self.fam, ord('C'), 700, True))    # 斜体那张没有 C：去借
        self.assertEqual(self.cat.lender('C', 700, True), 'Slant')            # 借带倾斜的字面，不是自家的正体
        self.assertEqual(self.cat.lender('C', 400, False), 'Sans Pro')        # 正体时自己有：「借」问出来的也是自家的正体

    def test_missing_and_check_follow_the_primary_face(self):
        self.assertEqual(self.cat.missing(self.fam, 'ABC', 400, False), [])
        self.assertEqual(self.cat.missing(self.fam, 'ABC', 700, True), ['C'])
        out = self.cat.check('Sans Pro', 'A B C', 700, italic=True)
        self.assertEqual((out['missing'], out['fallback_family']), (['C'], 'Slant'))


class CastTests(unittest.TestCase):
    """引擎画一段文字时每个字符用哪张字面（concat-text 的 assign）"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = self._tmp.name
        # Own 只有 a；F1（700）有 x y；F2（400）有 y；F3 只有组合长音符号
        _write(d, 'own.ttf', _font(family='Own', ranges=((0x61, 0x61), (0x20, 0x20), (0x41, 0x41))))
        _write(d, 'f1.ttf', _font(family='F1', weight=700, ranges=((0x78, 0x79),)))
        _write(d, 'f2.ttf', _font(family='F2', ranges=((0x79, 0x79),)))
        _write(d, 'f3.ttf', _font(family='F3', ranges=((0x304, 0x304),)))
        # F5（700）有 z 和组合长音符号
        _write(d, 'f5.ttf', _font(family='F5', weight=700, ranges=((0x7A, 0x7A), (0x304, 0x304))))
        self.cat = fc.Catalog(font_dirs=[d], engine_binary='').build()
        self.own = self.cat.families['Own']

    def plan(self, text, weight=400, italic=False):
        return [(ch, face['family'] if face else None, how)
                for ch, face, how in self.cat.cast(self.own, text, weight, italic)]

    def test_a_lone_character_goes_to_the_nearest_face(self):
        self.assertEqual(self.plan('axy'), [('a', 'Own', 'own'), ('x', 'F1', 'borrow'), ('y', 'F1', 'borrow')])
        self.assertEqual(self.plan('ay'), [('a', 'Own', 'own'), ('y', 'F2', 'borrow')])              # y 单独放在开头：字重正好的是 F2
        self.assertEqual(self.cat.lender('y'), 'F2')
        self.assertEqual(self.cat.lender('x'), 'F1')

    def test_the_face_just_borrowed_lends_the_next_character(self):
        """一行里前一个字刚借来的字面能画后一个字 → 沿用它（一行外文不要拆成好几种字体）"""
        self.assertEqual(self.plan('axy')[2], ('y', 'F1', 'borrow'))

    def test_a_face_borrowed_earlier_in_the_text_lends_after_the_own_font_comes_back(self):
        """中间隔了自己画的字、空格，或者换了一行：上一行、前面借过的字面还在，排在「现借」前面"""
        self.assertEqual([f for _c, f, _h in self.plan('xay')], ['F1', 'Own', 'F1'])
        self.assertEqual([f for _c, f, _h in self.plan('x a y')], ['F1', 'Own', 'Own', 'Own', 'F1'])
        self.assertEqual(self.plan('x\nay'), [('x', 'F1', 'borrow'), ('a', 'Own', 'own'), ('y', 'F1', 'borrow')])
        self.assertEqual(self.plan('x\r\nay')[1:], [('a', 'Own', 'own'), ('y', 'F1', 'borrow')])   # Windows 换行
        self.assertEqual(self.plan('a\n'), [('a', 'Own', 'own')])                                    # 末尾的换行不算一行

    def test_combining_marks_follow_the_previous_character(self):
        macron = '\u0304'
        self.assertEqual(self.plan(macron), [(macron, 'F3', 'borrow')])                # 放在开头：没有前一个，照常借
        self.assertEqual(self.plan('z' + macron), [('z', 'F5', 'borrow'), (macron, 'F5', 'borrow')])   # 跟着借来的字面，它有这个符号
        # 跟着的那张字面里也没有：引擎不去借，拿那张字面的缺字框画（实测马善政毛笔楷书画出一个大方框，有的字体是空白）
        self.assertEqual(self.plan('a' + macron)[1], (macron, 'Own', 'tofu'))
        self.assertEqual(self.plan('x' + macron)[1], (macron, 'F1', 'tofu'))
        out = self.cat.check('Own', 'a' + macron)
        self.assertEqual((out['missing'], out['lent'], out['boxes'], out['fallback']), ([macron], [], ['\u25cc' + macron], ''))
        # 组合符号跟着借来的字面走、那张字面有它（F5 有 z 和长音符号）：算借来的，列表里照样垫虚线圆
        out = self.cat.check('Own', 'z' + macron)
        self.assertEqual((out['missing'], out['lent'], out['boxes'], out['fallback']), (['z', macron], ['z', '\u25cc' + macron], [], 'F5'))
        # 既有借来的字、又有画成方框的符号：各归各，缺的字由谁来画照实说
        out = self.cat.check('Own', 'a' + macron + 'z')
        self.assertEqual((out['missing'], out['lent'], out['boxes'], out['fallback']), ([macron, 'z'], ['z'], ['\u25cc' + macron], 'F5'))

    def test_what_no_face_has_is_left_to_the_own_font(self):
        self.assertEqual(self.plan('a\u4e00'), [('a', 'Own', 'own'), ('\u4e00', 'Own', 'none')])

    def test_check_and_the_sample_follow_the_cast(self):
        self.assertEqual((self.cat.check('Own', 'axy')['fallback_family'], self.cat.check('Own', 'ay')['fallback_family']), ('F1', 'F2'))
        self.assertEqual(self.cat.check('Own', 'axy')['missing'], ['x', 'y'])
        self.assertEqual(self.cat.check('Own', 'a\u4e00')['fallback'], '')                    # 哪个字体都没有：说不出会由谁来画
        d = self.cat.check('Own', 'ax\u4e00')
        self.assertEqual((d['missing'], d['lent'], d['undrawable'], d['fallback']), (['x', '\u4e00'], ['x'], ['\u4e00'], ''))
        self.assertEqual((d['undrawable_total'], d['lent_total']), (1, 1))                   # 画不了的单列：不算进「借给谁」
        self.assertEqual(self.cat.missing(self.own, 'a x y'), ['x', 'y'])


class BundledFontsTests(unittest.TestCase):
    """随应用打包的字体：文件都在、授权都在、覆盖范围和 fonts/README.md 里写的一致"""

    def test_every_bundled_font_file_and_its_license_is_present(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        for name in ('LXGWWenKai-Regular.ttf', 'LXGWWenKai-Medium.ttf', 'SmileySans-Oblique.ttf', 'MaShanZheng-Regular.ttf',
                     'ZCOOLKuaiLe-Regular.ttf', 'ZCOOLXiaoWei-Regular.ttf', 'ZCOOLQingKeHuangYou-Regular.ttf',
                     'LongCang-Regular.ttf', 'ZhiMangXing-Regular.ttf', 'NotoColorEmoji.ttf'):
            self.assertTrue(os.path.isfile(os.path.join(BUNDLED, name)), name)
            self.assertTrue(os.path.getsize(os.path.join(BUNDLED, name)) > 500000, name)
        self.assertEqual(len([f for f in os.listdir(BUNDLED) if f.lower().endswith('.ttf')]), 10)
        lic = os.path.join(BUNDLED, 'LICENSES')
        self.assertEqual(len([f for f in os.listdir(lic) if f.lower().endswith(('-ofl.txt', '-copyright.txt'))]), 9)
        for f in os.listdir(lic):
            body = open(os.path.join(lic, f), encoding='utf-8', errors='replace').read()
            self.assertIn('SIL OPEN FONT LICENSE Version 1.1', body, f)       # 逐份授权原文都在

    def test_the_dockerfile_installs_them_where_the_engine_looks(self):
        """打包字体装进 /usr/local 下的字体目录：fonts.conf 列了它，而且排在系统字体后面、排最前面的思源黑体字面目录更后面"""
        with open(os.path.join(REPO, 'Dockerfile'), encoding='utf-8') as f:
            docker = f.read()
        self.assertIn('COPY fonts/*.ttf /usr/local/share/fonts/luna/', docker)
        self.assertIn('COPY fonts/LICENSES/ /usr/share/doc/luna-sync-fonts/', docker)
        self.assertNotIn('/usr/share/fonts/truetype/luna', docker)
        self.assertIn('COPY fonts/fonts.conf /etc/fonts/fonts.conf', docker)
        # 排最前面的思源黑体字面在构建时取好（要在 app/ 拷进去之后）
        self.assertIn('RUN python3 /app/font_catalog.py install-first', docker)
        self.assertLess(docker.index('COPY app/ /app/'), docker.index('RUN python3 /app/font_catalog.py install-first'))
        self.assertNotIn('ln -sf', docker)

    def test_the_notices_list_every_bundled_font_and_the_extracted_faces(self):
        """随应用分发的字体、从系统思源黑体里取出来的两张字面、引擎内嵌的字体，第三方许可说明里都要有
        （OFL 要求随分发附上声明）"""
        with open(os.path.join(REPO, 'THIRD-PARTY-NOTICES.md'), encoding='utf-8') as f:
            notices = f.read()
        for words in ('LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL QingKe HuangYou', 'ZCOOL KuaiLe', 'ZCOOL XiaoWei',
                      'Zhi Mang Xing', 'Long Cang', 'Noto Color Emoji', 'Noto Sans CJK SC', 'fonts-noto-cjk', 'Hanken Grotesk',
                      'SIL OFL 1.1', '/usr/share/doc/luna-sync-fonts'):
            self.assertIn(words, notices, words)

    def test_the_in_app_notices_page_lists_the_fonts_too(self):
        """应用内「隐私与协议」里的第三方许可说明页是手工维护的：字体（Markdown 版里列了的）这一页也要有"""
        with open(os.path.join(REPO, 'app', 'static', 'third-party-notices.html'), encoding='utf-8') as f:
            page = f.read()
        for words in ('LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL QingKe HuangYou', 'ZCOOL KuaiLe', 'ZCOOL XiaoWei',
                      'Zhi Mang Xing', 'Long Cang', 'Noto Color Emoji', 'Noto Sans CJK SC', 'fonts-noto-cjk', 'Hanken Grotesk',
                      'SIL OFL 1.1', '/usr/share/doc/luna-sync-fonts', 'Apache-2.0'):
            self.assertIn(words, page, words)
        self.assertIn('<tr><td>霞鹜文楷', page)                     # 中文表格里有字体行，不只是英文摘要
        self.assertLess(page.count('SIL OFL 1.1'), 40)

    def test_the_readme_points_at_files_that_exist(self):
        with open(os.path.join(BUNDLED, 'README.md'), encoding='utf-8') as f:
            readme = f.read()
        self.assertIn('只多了一行目录', readme)
        self.assertNotIn('两处', readme)                       # 别名那一处已经去掉了
        for mentioned, rel in (('`tools/font_verify.py`', 'tools/font_verify.py'),
                               ('`tests/fixtures/`', 'tests/fixtures/fonts.conf.ubuntu-24.04'),
                               ('`app/font_catalog.py`', 'app/font_catalog.py')):
            self.assertIn(mentioned, readme, mentioned)
            self.assertTrue(os.path.isfile(os.path.join(REPO, rel)), rel)

    def test_common_chinese_text_is_fully_covered_by_every_bundled_chinese_font(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()
        text = '生日快乐，周末去露营！2026 你好世界「旅行」……'
        for family in ('LXGW WenKai', 'Smiley Sans', 'Ma Shan Zheng', 'ZCOOL KuaiLe', '站酷小薇体',
                       'ZCOOL QingKe HuangYou', 'Long Cang', 'Zhi Mang Xing'):
            self.assertEqual(cat.missing(cat.families[family], text), [], family)

    def test_what_each_font_cannot_draw_is_known(self):
        """字体里没有的字由引擎退回思源黑体来画——界面要能提前说出是哪些字，所以这里的判定必须是准的"""
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()
        self.assertEqual(cat.missing(cat.families['LXGW WenKai'], '龘靐𪚥'), [])                   # 霞鹜文楷连这些都有
        for family in ('Smiley Sans', 'Ma Shan Zheng', 'ZCOOL KuaiLe', '站酷小薇体',
                       'ZCOOL QingKe HuangYou', 'Long Cang', 'Zhi Mang Xing'):
            self.assertEqual(cat.missing(cat.families[family], '龘靐𪚥'), ['龘', '靐', '𪚥'], '%s 里应当没有这三个字' % family)
        self.assertEqual(cat.missing(cat.families['Ma Shan Zheng'], '这说国龙'), [])          # GB 2312 的字都在
        self.assertEqual(cat.missing(cat.families['Noto Color Emoji'], '😀🌟👍🎉❤️'), [])     # 表情（含变体选择符）

    def test_every_bundled_family_is_in_the_chinese_label_table(self):
        if not os.path.isdir(BUNDLED):
            self.skipTest('仓库里没有 fonts/ 目录')
        cat = fc.Catalog(font_dirs=[BUNDLED], engine_binary='').build()
        for family, fam in cat.families.items():
            self.assertIn(family, fc.ZH_LABELS, family)
            self.assertRegex(fam.label, re.compile(r'[\u4e00-\u9fff]'), family)     # 界面里显示的是中文名



class FontScanOrderTests(unittest.TestCase):
    """字体扫描顺序（fonts/fonts.conf + Dockerfile）：所选字体缺的字，引擎向思源黑体借，而且是简体中文的写法"""

    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(os.path.join(BUNDLED, 'fonts.conf')):
            raise unittest.SkipTest('仓库里没有 fonts/fonts.conf')
        import xml.etree.ElementTree as ET
        cls.root = ET.parse(os.path.join(BUNDLED, 'fonts.conf')).getroot()
        with open(os.path.join(REPO, 'Dockerfile'), encoding='utf-8') as f:
            cls.docker = f.read()

    def test_the_directory_of_the_noto_faces_is_scanned_first_and_the_bundled_fonts_after_the_system_ones(self):
        dirs = [(d.text or '').strip() for d in self.root.findall('dir')]
        self.assertEqual(dirs[0], fc.FIRST_DIR)                                            # 只有思源黑体的简体中文字面
        self.assertEqual(dirs[1:], ['/usr/share/fonts', '/usr/local/share/fonts', 'fonts', '~/.fonts'])
        self.assertEqual([d.get('prefix') for d in self.root.findall('dir')], [None, None, None, 'xdg', None])
        self.assertEqual(fc.FONT_DIRS, (fc.FIRST_DIR, '/usr/share/fonts', '/usr/local/share/fonts',
                                        os.path.expanduser('~/.local/share/fonts'), os.path.expanduser('~/.fonts')))
        self.assertIn('/usr/local/share/fonts/luna/', self.docker)

    def test_compared_with_ubuntu_only_the_header_comment_and_one_directory_line_differ(self):
        """和 ubuntu:24.04 自带的那份（从成品镜像里取出来的，放在 tests/fixtures/）逐行比：只多文件头的说明、
        排在最前面的那一行目录和它的注释。别名之类的一概没加——试过把 sans-serif 指到思源黑体，实测引擎
        的行为一点不变，没必要多一处和系统不一样的地方"""
        with open(os.path.join(BUNDLED, 'fonts.conf'), encoding='utf-8') as f:
            ours = f.read().split('\n')
        with open(os.path.join(REPO, 'tests', 'fixtures', 'fonts.conf.ubuntu-24.04'), encoding='utf-8') as f:
            distro = f.read().split('\n')
        i = next(n for n, line in enumerate(ours) if 'luna-sync：' in line)
        self.assertEqual(ours[i - 1], '<!--')
        j = next(n for n in range(i, len(ours)) if ours[n].startswith('<dir>'))
        self.assertEqual(ours[j], '<dir>%s</dir>' % fc.FIRST_DIR)
        stripped = ours[:2] + [distro[2]] + ours[4:i - 1] + ours[j + 1:]
        self.assertEqual(stripped, distro)

    def test_the_distro_parts_are_untouched(self):
        """其余照 Ubuntu 24.04 原样：缓存目录、conf.d 的引用、像素纠正这几条都还在"""
        self.assertEqual(self.root.tag, 'fontconfig')
        self.assertEqual([(c.text, c.get('prefix')) for c in self.root.findall('cachedir')],
                         [('/var/cache/fontconfig', None), ('fontconfig', 'xdg'), ('~/.fontconfig', None)])
        self.assertEqual([(i.text, i.get('ignore_missing')) for i in self.root.findall('include')], [('conf.d', 'yes')])
        self.assertEqual(len(self.root.findall('match')), 4)
        self.assertEqual(self.root.findall('alias'), [])                     # 原版没有别名，我们也没加
        self.assertEqual(len(self.root.findall('selectfont')), 2)
        self.assertEqual(self.root.find('config/rescan/int').text, '30')
        # 排在最前面的思源黑体字面取自系统装的思源黑体：Dockerfile 得装 fonts-noto-cjk
        self.assertIn('fonts-noto-cjk', self.docker)

    def test_the_startup_script_has_nothing_to_do(self):
        """字面在镜像构建时取好；热补丁升级上来的镜像由应用在起引擎之前补（concat_engine.py）"""
        with open(os.path.join(REPO, 'entrypoint.sh'), encoding='utf-8') as f:
            self.assertNotIn('luna-fallback', f.read())
        with open(os.path.join(REPO, 'app', 'concat_engine.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertLess(src.index('font_catalog.install_first()'), src.index('subprocess.Popen(cmd,'))


class ExtractFaceTests(unittest.TestCase):
    """从集合文件里原样取出一个字面（字体目录最前面那两张思源黑体就是这么来的）"""

    def setUp(self):
        self.jp = _font(family='Noto Sans CJK JP', ranges=((0x4E00, 0x4E05),), head=True)
        self.sc = _font(family='Noto Sans CJK SC', weight=700, ranges=((0x4E00, 0x4E02), (0x41, 0x5A)), head=True)
        self.coll = _ttc(self.jp, self.sc)

    def test_a_face_comes_out_as_a_standalone_font_with_the_same_tables(self):
        blob = fc.extract_face(self.coll, 1)
        face, = fc.parse_sfnt(blob)
        self.assertEqual((face['family'], face['weight'], face['ranges']), ('Noto Sans CJK SC', 700, [(0x41, 0x5A), (0x4E00, 0x4E02)]))
        was, now = _tables_at(self.coll, struct.unpack_from('>I', self.coll, 16)[0]), _tables_at(blob, 0)
        self.assertEqual({k: v for k, v in now.items() if k != b'head'}, {k: v for k, v in was.items() if k != b'head'})
        self.assertEqual((now[b'head'][:8], len(now[b'head'])), (was[b'head'][:8], 54))      # head 只改了整体校正值那 4 个字节
        face, = fc.parse_sfnt(fc.extract_face(self.coll, 0))
        self.assertEqual((face['family'], face['ranges']), ('Noto Sans CJK JP', [(0x4E00, 0x4E05)]))
        self.assertEqual([f['ranges'] for f in fc.parse_sfnt(self.coll)], [[(0x4E00, 0x4E05)], [(0x41, 0x5A), (0x4E00, 0x4E02)]])   # 直接读集合文件

    def test_the_file_is_well_formed(self):
        """各表按 4 字节对齐；表目录按标签排序；整体校正值按新文件算（整个文件按 32 位求和是 0xB1B0AFBA）"""
        blob = fc.extract_face(self.coll, 1)
        self.assertEqual(len(blob) % 4, 0)
        n = struct.unpack_from('>H', blob, 4)[0]
        tags = [blob[12 + 16 * i:16 + 16 * i] for i in range(n)]
        self.assertEqual(tags, sorted(tags))
        for i in range(n):
            _t, _sum, off, ln = struct.unpack_from('>4sIII', blob, 12 + 16 * i)
            self.assertEqual((off % 4, off >= 12 + 16 * n, off + ln <= len(blob)), (0, True, True))
        self.assertEqual(sum(struct.unpack('>%dI' % (len(blob) // 4), blob)) & 0xFFFFFFFF, 0xB1B0AFBA)
        face, = fc.parse_sfnt(fc.extract_face(self.sc, 0))            # 单个字体文件也能「取」：表不变，校正值重算
        self.assertEqual(face['family'], 'Noto Sans CJK SC')
        for data in (blob, fc.extract_face(self.sc, 0)):
            self.assertEqual(sum(struct.unpack('>%dI' % (len(data) // 4), data)) & 0xFFFFFFFF, 0xB1B0AFBA)

    def test_what_cannot_be_done_is_an_error(self):
        for data, index in ((self.coll, 2), (self.coll, -1), (self.sc, 1), (b'junk' * 8, 0), (self.coll[:9], 0)):
            with self.assertRaises(ValueError):
                fc.extract_face(data, index)


class InstallFirstTests(unittest.TestCase):
    """install_first：从系统思源黑体里取出简体中文字面，放进引擎最先扫的目录"""

    @staticmethod
    def _system(d):
        sysdir = os.path.join(d, 'sys', 'share', 'fonts')
        noto = os.path.join(sysdir, 'opentype', 'noto')
        os.makedirs(noto)
        for name, weight in (('NotoSansCJK-Regular.ttc', 400), ('NotoSansCJK-Bold.ttc', 700)):
            _write(noto, name, _ttc(_font(family='Noto Sans CJK JP', weight=weight, ranges=((0x4E00, 0x4E10),)),
                                    _font(family='Noto Sans CJK SC', weight=weight, ranges=((0x4E00, 0x4E09),))))
        return sysdir

    def test_the_faces_are_taken_out_into_the_first_directory(self):
        with tempfile.TemporaryDirectory() as d:
            sysdir = self._system(d)
            first = os.path.join(d, 'first')
            made = fc.install_first(first, sysdir)
            self.assertEqual([os.path.basename(p) for p in made], ['NotoSansCJKsc-Regular.otf', 'NotoSansCJKsc-Bold.otf'])
            self.assertEqual(sorted(os.listdir(first)), ['NotoSansCJKsc-Bold.otf', 'NotoSansCJKsc-Regular.otf'])      # 没留下临时文件
            for name, weight in (('NotoSansCJKsc-Regular.otf', 400), ('NotoSansCJKsc-Bold.otf', 700)):
                with open(os.path.join(first, name), 'rb') as f:
                    faces = fc.parse_sfnt(f.read())
                self.assertEqual([(x['family'], x['weight'], x['ranges']) for x in faces], [('Noto Sans CJK SC', weight, [(0x4E00, 0x4E09)])])
            self.assertEqual(fc.install_first(first, sysdir), [])                       # 已经取好的不动
            with open(os.path.join(first, 'NotoSansCJKsc-Regular.otf'), 'wb') as f:
                f.write(b'broken')                                                     # 坏了的（写了一半）重取
            self.assertEqual([os.path.basename(p) for p in fc.install_first(first, sysdir)], ['NotoSansCJKsc-Regular.otf'])
            self.assertTrue(fc._installed_face_ok(os.path.join(first, 'NotoSansCJKsc-Regular.otf'), 'Noto Sans CJK SC'))
            # 取出来的是日文字面之外的那一面：和集合文件里的简体中文字面各表相同
            with open(os.path.join(sysdir, 'opentype', 'noto', 'NotoSansCJK-Bold.ttc'), 'rb') as f:
                coll = f.read()
            with open(os.path.join(first, 'NotoSansCJKsc-Bold.otf'), 'rb') as f:
                blob = f.read()
            self.assertEqual(_tables_at(blob, 0), _tables_at(coll, struct.unpack_from('>I', coll, 16)[0]))

    def test_when_it_cannot_be_done_nothing_happens(self):
        with tempfile.TemporaryDirectory() as d:
            first = os.path.join(d, 'first')
            self.assertEqual(fc.install_first(first, os.path.join(d, 'sys')), [])        # 系统里没有思源黑体
            self.assertFalse(os.path.exists(first))
            sysdir = self._system(d)
            os.chmod(d, 0o500)                                                           # 上级目录写不了（根文件系统只读）
            try:
                self.assertEqual(fc.install_first(first, sysdir), [])
                self.assertFalse(os.path.exists(first))
            finally:
                os.chmod(d, 0o700)

    def test_the_names_line_up_with_the_font_configuration(self):
        self.assertEqual([f[2] for f in fc.FIRST_FACES], ['Noto Sans CJK SC', 'Noto Sans CJK SC'])
        self.assertEqual(sorted(f[1] for f in fc.FIRST_FACES), ['NotoSansCJKsc-Bold.otf', 'NotoSansCJKsc-Regular.otf'])
        self.assertTrue(all(f[0].startswith('NotoSansCJK-') for f in fc.FIRST_FACES))
        self.assertEqual(fc.FIRST_FACES[0][1], os.path.basename(fc.FIRST_DIR + '/' + fc.FIRST_FACES[0][1]))


class LenderTests(unittest.TestCase):
    """所选字体缺的字由哪个字体画：和引擎挑字面的规则一致（concat-text 的 nearest）"""

    # 测试字都按码位写（别靠记字形）：一 = U+4E00（马善政毛笔楷书里有），U+4E04 思源黑体和得意黑都有，
    # U+4E20 只有思源黑体有，Œ = U+152 思源黑体没有、DejaVu Sans 有
    IN_OWN, BOTH, NOTO_ONLY = chr(0x4E00), chr(0x4E04), chr(0x4E20)
    NOTO = 'Noto Sans CJK SC'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        d = self._tmp.name
        self.first, self.sys, self.local = os.path.join(d, 'first'), os.path.join(d, 'sys'), os.path.join(d, 'local')
        noto_ranges = HAN + LATIN + ((0x4E20, 0x4E20),)
        os.makedirs(os.path.join(self.first, 'x'))
        _write(os.path.join(self.first, 'x'), 'NotoSansCJKsc-Regular.otf', _font(family=self.NOTO, ranges=noto_ranges, head=True))
        _write(os.path.join(self.first, 'x'), 'NotoSansCJKsc-Bold.otf', _font(family=self.NOTO, weight=700, ranges=noto_ranges, head=True))
        os.makedirs(os.path.join(self.sys, 'noto'))
        _write(os.path.join(self.sys, 'noto'), 'NotoSansCJK-Regular.ttc', _ttc(
            _font(family='Noto Sans CJK JP', ranges=noto_ranges), _font(family=self.NOTO, ranges=noto_ranges)))
        os.makedirs(os.path.join(self.sys, 'dejavu'))
        dejavu = LATIN + ((0x152, 0x152),)
        _write(os.path.join(self.sys, 'dejavu'), 'DejaVuSans.ttf', _font(family='DejaVu Sans', ranges=dejavu))
        _write(os.path.join(self.sys, 'dejavu'), 'DejaVuSans-Bold.ttf', _font(family='DejaVu Sans', weight=700, ranges=dejavu))
        _write(os.path.join(self.sys, 'dejavu'), 'DejaVuSans-Oblique.ttf',
               _font(family='DejaVu Sans', sub='Oblique', italic=True, angle=-0x80000, ranges=dejavu))
        os.makedirs(os.path.join(self.sys, 'emoji'))
        _write(os.path.join(self.sys, 'emoji'), 'NotoColorEmoji.ttf', _font(family='Noto Color Emoji', cmap=_cmap12([(0x1F600, 0x1F601, 3)]), color=True))
        os.makedirs(self.local)
        _write(self.local, 'SmileySans-Oblique.ttf', _font(family='Smiley Sans', sub='Oblique', italic=True, angle=-0x80000, ranges=((0x4E00, 0x4E05),)))
        _write(self.local, 'MaShanZheng.ttf', _font(family='Ma Shan Zheng', ranges=((0x4E00, 0x4E02),)))

    def tearDown(self):
        self._tmp.cleanup()

    def catalog(self, *dirs):
        return fc.Catalog(font_dirs=list(dirs or (self.first, self.sys, self.local)), engine_binary='').build()

    def test_a_missing_character_goes_to_noto_sans_cjk_which_is_registered_first(self):
        cat = self.catalog()
        for weight in (100, 400, 500, 600, 700, 900):
            self.assertEqual(cat.lender(self.NOTO_ONLY, weight), self.NOTO, weight)
            self.assertEqual(cat.lender(self.BOTH, weight), self.NOTO, weight)          # 得意黑也有，但它排在后面
            self.assertEqual(cat.lender('A', weight), self.NOTO, weight)
        self.assertEqual(cat.lender(self.NOTO_ONLY), self.NOTO)
        self.assertEqual(cat.lender(self.NOTO_ONLY, 'x'), self.NOTO)                     # 字重不是数：按常规算
        self.assertEqual(cat.lender('龘'), None)                                         # 哪个字体都没有

    def test_emoji_always_go_to_the_colour_font_whatever_the_weight(self):
        cat = self.catalog()
        for weight in (100, 900):
            self.assertEqual((cat.lender('😀', weight), cat.lender('😀', weight, True)), ('Noto Color Emoji', 'Noto Color Emoji'))

    def test_an_italic_title_borrows_an_italic_face_first_and_only_then_looks_at_weight(self):
        cat = self.catalog()
        self.assertEqual(cat.lender(self.BOTH, 900, True), 'Smiley Sans')                # 带倾斜的字面优先，字重差得远也是它
        self.assertEqual(cat.lender(self.BOTH, 400, True), 'Smiley Sans')
        self.assertEqual(cat.lender(self.NOTO_ONLY, 900, True), self.NOTO)               # 带倾斜的字面没有这个字：照旧
        self.assertEqual(cat.lender('Œ', 400), 'DejaVu Sans')                            # 思源没有的拉丁扩展字符
        self.assertEqual(cat.lender('Œ', 900), 'DejaVu Sans')                            # 字重最近的：粗体那张
        self.assertEqual(cat.lender('Œ', 400, True), 'DejaVu Sans')                      # 斜体：借它的倾斜字面

    def test_a_tie_is_broken_by_registration_order(self):
        """字重、倾斜都打平：引擎取先登记的。先登记的是排在前面那个目录里的（fonts.conf 的目录列表）；
        同一个目录里按文件系统的顺序——这里读到的是同一份顺序，所以说得准，界面照实讲"""
        other = os.path.join(self._tmp.name, 'other')
        os.makedirs(other)
        _write(other, 'x.ttf', _font(family='Other Sans', ranges=((0x152, 0x152),)))
        for dirs, first in (((self.first, other, self.sys, self.local), 'Other Sans'),
                            ((self.first, self.sys, other, self.local), 'DejaVu Sans')):
            cat = self.catalog(*dirs)
            self.assertEqual(cat.lender('Œ', 400), first)
            self.assertEqual(cat.check('Ma Shan Zheng', 'Œ')['fallback'], first)
            self.assertEqual(cat.lender('Œ', 400, True), 'DejaVu Sans')    # 带倾斜的只有它，不打平
            self.assertEqual(cat.lender('Œ', 900), 'DejaVu Sans')          # 粗体那张字重最近，不打平
        out = self.catalog(self.first, other, self.sys, self.local).check('Ma Shan Zheng', self.NOTO_ONLY + 'Œ')
        self.assertEqual((out['missing'], out['fallback'], out['fallback_family']), ([self.NOTO_ONLY, 'Œ'], '', ''))   # 两个字体各画一部分：不说

    def test_inside_one_directory_the_file_system_order_is_followed_depth_first(self):
        """引擎扫一个目录按文件系统的顺序、不排序，文件和子目录混在一起、碰到子目录就地往下扫（fontdb）。
        把读目录的顺序固定成几种来验"""
        d = os.path.join(self._tmp.name, 'order')
        os.makedirs(os.path.join(d, 'sub'))
        _write(d, 'a-sans.ttf', _font(family='A Sans'))
        _write(d, 'z-sans.ttf', _font(family='Z Sans'))
        _write(os.path.join(d, 'sub'), 'deep.ttf', _font(family='Deep Sans'))
        real = os.listdir
        for names, want in ((['z-sans.ttf', 'sub', 'a-sans.ttf'], ['Z Sans', 'Deep Sans', 'A Sans']),
                            (['sub', 'a-sans.ttf', 'z-sans.ttf'], ['Deep Sans', 'A Sans', 'Z Sans']),
                            (['a-sans.ttf', 'z-sans.ttf', 'sub'], ['A Sans', 'Z Sans', 'Deep Sans'])):
            with unittest.mock.patch('os.listdir', lambda p, _n=names: list(_n) if os.path.realpath(p) == os.path.realpath(d) else real(p)):
                self.assertEqual([f['family'] for f in fc.scan_dirs([d])], want, names)
                cat = fc.Catalog(font_dirs=[d], engine_binary='').build()
            self.assertEqual(cat.lender('A'), want[0])                     # 打平取先登记的

    def test_the_order_inside_a_collection_file_is_definite(self):
        """没有排在最前面的那两张时（比如热补丁升级上来、字面还没取出来的镜像）：借到集合文件里排第一的日文字面——
        清单照样说得准，界面照实讲"""
        cat = self.catalog(self.sys, self.local)
        self.assertEqual(cat.lender(self.NOTO_ONLY), 'Noto Sans CJK JP')
        self.assertEqual(cat.check('Ma Shan Zheng', self.NOTO_ONLY)['fallback'], '思源黑体（日文字形）')
        self.assertEqual(cat.lender(self.BOTH), 'Noto Sans CJK JP')

    def test_a_variable_font_only_counts_at_its_declared_weight(self):
        """可变字体引擎只按它声明的那个字重画（fontdb 不设变化轴）：借字时字重差也按声明的算，界面只列那一档"""
        with tempfile.TemporaryDirectory() as d:
            both = LATIN + ((0x152, 0x152),)
            _write(d, 'var.ttf', _font(family='Var Sans', ranges=both, wght=(200, 800)))
            _write(d, 'upright.ttf', _font(family='Upright Sans', weight=800, ranges=both))
            cat = self.catalog(d)
            self.assertEqual(cat.lender('Œ', 400), 'Var Sans')             # 声明的是 400，差 0；另一个差 400
            self.assertEqual(cat.lender('Œ', 900), 'Upright Sans')         # 800 差 100，400 差 500
            fam = cat.families['Var Sans']
            self.assertEqual((fam.weights, fam.wght), ([400], (200, 800)))
            self.assertEqual([w for w, _std in fc.weight_options(fam.weights)], [400])
            out = cat.api_list()
            self.assertEqual(next(f for f in out['families'] if f['family'] == 'Var Sans')['weights'], [400])

    def test_fallback_of_and_check_follow_the_weight_and_the_slant(self):
        cat = self.catalog()
        self.assertEqual(cat.fallback_of([self.NOTO_ONLY, self.BOTH]), self.NOTO)
        self.assertIsNone(cat.fallback_of([self.NOTO_ONLY, '😀']))                       # 两个字体各画一部分
        self.assertIsNone(cat.fallback_of([self.NOTO_ONLY, '龘']))
        self.assertIsNone(cat.fallback_of([]))
        text = self.IN_OWN + self.NOTO_ONLY + self.BOTH + '😀'
        out = cat.check('Ma Shan Zheng', text, 700)
        self.assertEqual((out['missing'], out['fallback'], out['fallback_family']), ([self.NOTO_ONLY, self.BOTH, '😀'], '', ''))
        out = cat.check('Ma Shan Zheng', text, 700, italic=True)
        self.assertEqual((out['missing'], out['fallback']), ([self.NOTO_ONLY, self.BOTH, '😀'], ''))     # 借的不止一个字体
        self.assertEqual(cat.check('Ma Shan Zheng', self.IN_OWN + self.BOTH, 700, italic=True)['fallback'], '得意黑')
        self.assertEqual(cat.check('Ma Shan Zheng', self.IN_OWN + self.BOTH)['fallback'], '思源黑体')
        self.assertEqual(cat.check('Ma Shan Zheng', self.IN_OWN)['missing'], [])

    def test_the_sample_draws_a_missing_character_with_the_font_the_engine_would_borrow(self):
        cat = self.catalog()
        picked = lambda ch, italic: cat._lender_font(lambda face: os.path.basename(face['path']), ord(ch), 400, italic)
        self.assertEqual(picked(self.BOTH, False), 'NotoSansCJKsc-Regular.otf')
        self.assertEqual(picked(self.BOTH, True), 'SmileySans-Oblique.ttf')              # 斜体时借的是得意黑
        self.assertEqual(picked('😀', False), 'NotoColorEmoji.ttf')
        self.assertIsNone(picked('龘', False))


if __name__ == '__main__':
    unittest.main()
