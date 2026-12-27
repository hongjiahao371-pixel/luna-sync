# -*- coding: utf-8 -*-
"""剪辑工作台后端测试：不依赖 Concat 引擎。

纯函数（移动调度、涟漪规划、字幕分条、命令白名单、代理一致性）直接测；
接口契约用一个假引擎顶上，覆盖导出尺寸换算、抠像守卫、重启恢复标志、预览失败处理等。
"""
import copy
import importlib
import importlib.util
import itertools
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO, 'app')


def _load_web_app():
    if 'web_app' in sys.modules:
        return sys.modules['web_app']
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)
    root = tempfile.mkdtemp(prefix='luna-editor-')
    config = {'camera_host': '192.0.2.1', 'camera_ssid': '', 'camera_password': '',
              'wifi_backend': 'none', 'wifi_iface': None,
              'download_dir': os.path.join(root, 'downloads'),
              'state_dir': os.path.join(root, 'state'), 'web_port': 18778}
    os.makedirs(config['download_dir'])
    os.makedirs(config['state_dir'])
    path = os.path.join(root, 'config.json')
    with open(path, 'w') as f:
        json.dump(config, f)
    os.environ['LUNA_CONFIG'] = path
    os.environ['DOWNLOAD_DIR'] = config['download_dir']
    os.environ['STATE_DIR'] = config['state_dir']
    os.environ['LUNA_WIFI_BACKEND'] = 'none'
    os.environ['LUNA_TLS'] = 'off'
    return importlib.import_module('web_app')


def _play(commands, cur):
    """按顺序执行调度器给出的命令，每一步都严格检查同轨不重叠。

    引擎就是逐条校验的：落点压到谁（哪怕对方稍后也要动）就被挤到挡路者的结尾。
    """
    for cmd in commands:
        for move in cmd['moves']:
            cid = move['clipId']
            dur = cur[cid][1] - cur[cid][0]
            cur[cid] = [move['start'], move['start'] + dur, move.get('trackId') or cur[cid][2]]
            for oid, v in cur.items():
                if oid == cid or v[2] != cur[cid][2]:
                    continue
                overlap = min(cur[cid][1], v[1]) - max(cur[cid][0], v[0])
                if overlap > 1e-7:
                    raise AssertionError('overlap %.6f between %s and %s' % (overlap, cid, oid))


def _cur(items):
    return {cid: [start, start + dur, track] for cid, start, dur, track in items}


def _clip(cid, kind, start, dur, track='T1', **extra):
    c = {'id': cid, 'kind': kind, 'start': start, 'duration': dur, 'sourceStart': 0.0, 'trackId': track}
    c.update(extra)
    return c


class FakeEngine:
    """顶替 Concat 引擎：记录调用，按工具名返回预置结果。"""

    def __init__(self, doc):
        self.doc = copy.deepcopy(doc)
        self.calls = []
        self.closed = False
        self.p = types.SimpleNamespace(pid=os.getpid())   # 内存探针只读 pid
        self.preview_error = 0          # 接下来这么多次 preview_frame 返回 isError
        self.refuse = set()             # 这些工具名返回 isError

    def alive(self):
        return not self.closed

    def close(self):
        self.closed = True

    def tool(self, name, args=None, timeout=120):
        self.calls.append((name, copy.deepcopy(args)))
        if name in self.refuse:
            return {'text': 'That track no longer exists. (code: refused)', 'json': None, 'isError': True}
        if name == 'project_get':
            return {'text': '', 'json': copy.deepcopy(self.doc), 'isError': False}
        if name == 'preview_frame' and self.preview_error > 0:
            self.preview_error -= 1
            return {'text': 'media file missing', 'json': None, 'isError': True}
        if name == 'preview_frame':
            target = args.get('output')
            if target:
                from PIL import Image
                Image.new('RGB', (64, 36), (30, 30, 30)).save(target)
            return {'text': 'ok', 'json': None, 'isError': False}
        if name == 'export_start':
            return {'text': '', 'json': {'job': 'job-1'}, 'isError': False}
        if name == 'export_status':
            return {'text': '', 'json': {'state': 'done', 'fraction': 1.0}, 'isError': False}
        return {'text': '{}', 'json': {'createdId': None}, 'isError': False}


def _doc(clips, media=None, width=1920, height=1080):
    return {'canUndo': False, 'canRedo': False,
            'settings': {'width': width, 'height': height, 'rateNum': 30, 'rateDen': 1, 'name': 't'},
            'project': {'activeTimelineId': 'TL1', 'media': media or [],
                        'timelines': [{'id': 'TL1', 'tracks': [{'id': 'T1'}, {'id': 'T2'}],
                                       'clips': clips}]}}


def _reorder(clips, order):
    """把 clips 重排成 order（下标序列）之后各片应该在的位置。"""
    moves, t = [], 0.0
    for i in order:
        moves.append({'clipId': clips[i]['id'], 'start': t, 'trackId': 'T1'})
        t += clips[i]['duration']
    return moves


class ScheduleMovesTests(unittest.TestCase):
    def setUp(self):
        self.wa = _load_web_app()

    def _clips(self, durs):
        cs, t = [], 0.0
        for i, d in enumerate(durs):
            cs.append({'id': 'c%d' % i, 'start': t, 'duration': d})
            t += d
        return cs

    def test_shift_left_after_removal_lands_everything(self):
        # 第一片已在同一批次里删掉，所以不在 cur 里
        cur = _cur([('b', 3.520183, 3.093333, 'T1'), ('c', 6.613516, 23.68, 'T1')])
        moves = [{'clipId': 'b', 'start': 0.0, 'trackId': 'T1'},
                 {'clipId': 'c', 'start': 3.093333, 'trackId': 'T1'}]
        state = dict(cur)
        _play(self.wa._edit_schedule_moves(dict(cur), moves), state)
        self.assertEqual((state['b'][0], state['c'][0]), (0.0, 3.093333))

    def test_swap_neighbours_never_overlaps(self):
        # 互换位置：无论谁先动都会压到对方，调度器要让一个先去候场
        cur = _cur([('a', 0, 3.5, 'T1'), ('b', 3.5, 2.0, 'T1')])
        moves = [{'clipId': 'a', 'start': 3.5, 'trackId': 'T1'},
                 {'clipId': 'b', 'start': 0.0, 'trackId': 'T1'}]
        state = dict(cur)
        cmds = self.wa._edit_schedule_moves(dict(cur), moves)
        _play(cmds, state)
        self.assertEqual((state['a'][0], state['b'][0]), (3.5, 0.0))
        self.assertEqual(len(cmds), 3)                 # 挪开一个、落位另一个、再落位挪开的那个

    def test_shift_right_lands_everything(self):
        cur = _cur([('a', 0, 10, 'T1'), ('b', 10, 10, 'T1'), ('c', 20, 10, 'T1')])
        moves = [{'clipId': 'b', 'start': 12, 'trackId': 'T1'},
                 {'clipId': 'c', 'start': 22, 'trackId': 'T1'}]
        state = dict(cur)
        _play(self.wa._edit_schedule_moves(dict(cur), moves), state)
        self.assertEqual((state['b'][0], state['c'][0]), (12, 22))

    def test_every_reordering_of_four_clips_lands(self):
        # 回归：4 段以上时把最后一段拖到最前等 9 种重排曾报「移动没能排开」——
        # 无人能落位时调度器反复把同一个片段挪去候场，不换下一个
        cs = self._clips([3.520183, 7.023683, 3.093333, 23.68])
        cur = _cur([(c['id'], c['start'], c['duration'], 'T1') for c in cs])
        for order in itertools.permutations(range(4)):
            state = dict(cur)
            moves = _reorder(cs, order)
            _play(self.wa._edit_schedule_moves(dict(cur), moves), state)
            for m in moves:
                self.assertAlmostEqual(state[m['clipId']][0], m['start'], places=9, msg=str(order))

    def test_long_timeline_last_to_front(self):
        cs = self._clips([3.5 + 0.37 * i for i in range(12)])
        cur = _cur([(c['id'], c['start'], c['duration'], 'T1') for c in cs])
        state = dict(cur)
        moves = _reorder(cs, [11] + list(range(11)))
        _play(self.wa._edit_schedule_moves(dict(cur), moves), state)
        for m in moves:
            self.assertAlmostEqual(state[m['clipId']][0], m['start'], places=9)

    def test_rounding_slop_is_closed_on_both_sides(self):
        wa = self.wa
        # 调用方把衔接位置舍入到 3 位小数，压进前一片尾巴 0.2ms：要贴到前一片的结尾上
        cur = _cur([('a', 0, 3.520183, 'T1'), ('b', 40, 3.093333, 'T1')])
        state = dict(cur)
        _play(wa._edit_schedule_moves(dict(cur), [{'clipId': 'b', 'start': 3.52, 'trackId': 'T1'}]), state)
        self.assertEqual(state['b'][0], 3.520183)
        # 探进后一片的头 0.2ms：收到后一片前面——留给引擎顺的话，它会把这一片一路挤到后面
        cur = _cur([('a', 0, 1.0, 'T1'), ('n', 5.0, 4.0, 'T1'), ('b', 40, 3.520383, 'T1')])
        state = dict(cur)
        _play(wa._edit_schedule_moves(dict(cur), [{'clipId': 'b', 'start': 1.4798, 'trackId': 'T1'}]), state)
        self.assertAlmostEqual(state['b'][0], 1.479617, places=9)
        self.assertAlmostEqual(state['b'][1], 5.0, places=9)
        # 缝里确实放不下（前后都顶着不动的片段）：明确拒绝，不让引擎悄悄把它挤到别处
        cur = _cur([('a', 0, 1.0, 'T1'), ('n', 4.520183, 4.0, 'T1'), ('b', 40, 3.520383, 'T1')])
        with self.assertRaises(wa.EngineRefused):
            wa._edit_schedule_moves(dict(cur), [{'clipId': 'b', 'start': 1.0, 'trackId': 'T1'}])

    def test_different_tracks_do_not_block_each_other(self):
        cur = _cur([('a', 0, 5, 'T1'), ('t', 1, 2, 'T2')])
        cmds = self.wa._edit_schedule_moves(dict(cur), [{'clipId': 't', 'start': 0, 'trackId': 'T2'}])
        self.assertEqual(len(cmds), 1)

    def test_unknown_clip_is_ignored_and_impossible_plan_is_refused(self):
        cur = _cur([('a', 0, 5, 'T1')])
        self.assertEqual(self.wa._edit_schedule_moves(dict(cur), [{'clipId': 'zz', 'start': 9, 'trackId': 'T1'}]), [])
        with self.assertRaises(self.wa.EngineRefused):
            # 两片被要求落到同一个位置：谁也走不了
            self.wa._edit_schedule_moves(_cur([('a', 0, 5, 'T1'), ('b', 10, 5, 'T1')]),
                                         [{'clipId': 'a', 'start': 10, 'trackId': 'T1'},
                                          {'clipId': 'b', 'start': 10, 'trackId': 'T1'}])


class CutPlanTests(unittest.TestCase):
    def setUp(self):
        self.wa = _load_web_app()

    def test_delete_first_clip_shifts_following_and_drops_captions_inside(self):
        clips = [_clip('v1', 'video', 0, 3.5), _clip('cap-in', 'text', 1, 2, 'T2'),
                 _clip('v2', 'video', 3.5, 3.1), _clip('cap-after', 'text', 4, 1.5, 'T2')]
        removing, trims, moves = self.wa._edit_cut_plan(clips, 0, 3.5, {'v1'})
        self.assertEqual(removing, {'v1', 'cap-in'})
        self.assertEqual(trims, [])
        self.assertEqual([(m['clipId'], m['start'], m['trackId']) for m in moves],
                         [('v2', 0.0, 'T1'), ('cap-after', 0.5, 'T2')])

    def test_straddlers_are_trimmed_not_shifted_whole(self):
        clips = [_clip('main', 'video', 1, 2),              # 被删的 [1,3)
                 _clip('left', 'text', 0, 2, 'T2'),         # [0,2) 跨过区间起点：裁掉尾巴 1 秒，留在原处
                 _clip('in', 'text', 1.5, 1, 'T2'),         # 整段在区间里：跟着删
                 _clip('right', 'text', 2, 4, 'T2'),        # [2,6) 跨过区间终点：裁掉头 1 秒，落到区间起点
                 _clip('after', 'text', 6, 2, 'T2')]        # 整段在区间之后：前移 2 秒
        removing, trims, moves = self.wa._edit_cut_plan(clips, 1, 3, {'main'})
        self.assertEqual(removing, {'main', 'in'})
        self.assertEqual(trims, [
            {'op': 'trimClip', 'clipId': 'left', 'edge': 'end', 'delta': -1.0, 'ripple': False},
            {'op': 'trimClip', 'clipId': 'right', 'edge': 'start', 'delta': 1.0, 'ripple': False}])
        self.assertEqual([(m['clipId'], m['start'], m['trackId']) for m in moves],
                         [('right', 1.0, 'T2'), ('after', 4.0, 'T2')])

    def test_tail_trim_moves_only_what_follows(self):
        clips = [_clip('v1', 'video', 0, 5), _clip('v2', 'video', 5, 5), _clip('t', 'text', 2, 1, 'T2')]
        removing, trims, moves = self.wa._edit_cut_plan(clips, 3, 5, set())
        self.assertEqual(removing, set())
        # 刚好在切点结束的字幕不裁（否则会发出一条 0 秒的裁剪命令）
        self.assertEqual(trims, [{'op': 'trimClip', 'clipId': 'v1', 'edge': 'end', 'delta': -2, 'ripple': False}])
        self.assertEqual([(m['clipId'], m['start']) for m in moves], [('v2', 3.0)])

    def test_exact_adjacency_after_cut(self):
        # 衔接位置必须精确相等：引擎对 ≥10µs 的重叠零容忍
        d1, d2 = 3.520183, 3.093333
        clips = [_clip('v1', 'video', 0, d1), _clip('v2', 'video', d1, d2), _clip('v3', 'video', d1 + d2, 7.0)]
        _, _, moves = self.wa._edit_cut_plan(clips, 0, d1, {'v1'})
        pos = {m['clipId']: m['start'] for m in moves}
        self.assertEqual(pos['v2'], 0.0)
        self.assertLessEqual(abs(pos['v3'] - d2), 1e-9)


class CaptionChunkTests(unittest.TestCase):
    def setUp(self):
        self.wa = _load_web_app()

    class W:
        def __init__(self, word, start, end):
            self.word, self.start, self.end = word, start, end

    def test_text_cleanup(self):
        wa = self.wa
        self.assertEqual(wa._caption_text('今天 天气 真不错，'), '今天天气真不错')
        self.assertEqual(wa._caption_text('Hello world.'), 'Hello world')

    def test_split_by_punctuation_without_words(self):
        out = self.wa._caption_chunks(0, 6, '今天天气真不错，我们一起去公园散步吧。后面那家便利店的咖啡很好喝。')
        self.assertEqual([c['text'] for c in out], ['今天天气真不错', '我们一起去公园散步吧', '后面那家便利店的咖啡很好喝'])
        self.assertEqual(out[0]['start'], 0)
        self.assertEqual(out[-1]['end'], 6)
        self.assertTrue(all(out[i]['end'] == out[i + 1]['start'] for i in range(len(out) - 1)))

    def test_long_unpunctuated_line_is_split(self):
        text = '这是一句完全没有任何标点符号的超长字幕文本用来验证自动切分逻辑是否正常工作'
        out = self.wa._caption_chunks(0, 8, text)
        self.assertGreater(len(out), 1)
        self.assertTrue(all(len(c['text']) <= self.wa.CAPTION_MAX_CHARS for c in out))
        self.assertEqual(''.join(c['text'] for c in out), text)
        self.assertEqual((out[0]['start'], out[-1]['end']), (0, 8))

    def test_word_timestamps_are_used(self):
        W = self.W
        ws = [W('今天天气', 0.0, 0.8), W('真不错', 0.8, 1.4), W('，', 1.4, 1.45),
              W('一起去', 2.0, 2.6), W('公园吧', 2.6, 3.3), W('。', 3.3, 3.35)]
        out = self.wa._caption_chunks(0, 4, '', ws)
        self.assertEqual([(c['start'], c['end'], c['text']) for c in out],
                         [(0.0, 1.45, '今天天气真不错'), (2.0, 3.35, '一起去公园吧')])

    def test_empty_text_gives_nothing(self):
        self.assertEqual(self.wa._caption_chunks(0, 3, '   '), [])


class CommandAllowTests(unittest.TestCase):
    def setUp(self):
        self.wa = _load_web_app()

    def test_whitelist(self):
        ok = self.wa._edit_command_allowed
        self.assertTrue(ok({'op': 'splitClips', 'clipIds': ['c'], 'time': 1}))
        self.assertTrue(ok({'op': 'batch', 'commands': [{'op': 'removeClips', 'clipIds': ['c']}]}))
        self.assertFalse(ok({'op': 'formatDisk'}))
        self.assertFalse(ok({'op': 'selectTimeline', 'timelineId': 'TL2'}))      # 切走活动时间轴会打乱界面假设
        self.assertFalse(ok({'op': 'batch', 'commands': [{'op': 'batch', 'commands': []}]}))
        self.assertFalse(ok({'op': 'batch', 'commands': [{'op': 'formatDisk'}]}))
        self.assertFalse(ok({'op': 'batch', 'commands': []}))
        self.assertFalse(ok('not a dict'))


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.wa = _load_web_app()

    def _video(self, path, seconds=1.0, scale=None, fps=30):
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
               'testsrc2=duration=%d:size=1280x720:rate=%d' % (seconds, fps)]
        if scale:
            cmd += ['-vf', scale]
        cmd += ['-pix_fmt', 'yuv420p', path]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)

    def test_proxy_name_tracks_source_identity(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'a.mp4')
            with open(src, 'wb') as f:
                f.write(b'x')
            first = self.wa._proxy_file(src)
            self.assertTrue(first.startswith(self.wa.PROXY_DIR))
            self.assertEqual(first, self.wa._proxy_file(src))
            os.utime(src, (1, 1234567890))
            self.assertNotEqual(first, self.wa._proxy_file(src))
            self.assertIsNone(self.wa._proxy_file(os.path.join(d, 'missing.mp4')))

    def test_needed_only_for_heavy_library_video(self):
        wa = self.wa
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(wa.DLDIR, 'day', 'clip.mp4')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as f:
                f.write(b'x')
            try:
                lib = {'kind': 'video', 'path': path, 'height': 2160, 'videoCodec': 'hevc'}
                self.assertTrue(wa._proxy_needed(lib))
                self.assertTrue(wa._proxy_needed(dict(lib, height=1080, videoCodec='h264')))
                self.assertTrue(wa._proxy_needed(dict(lib, height=720, videoCodec='hevc')))
                self.assertFalse(wa._proxy_needed(dict(lib, height=720, videoCodec='h264')))   # 本来就快
                self.assertFalse(wa._proxy_needed(dict(lib, kind='image')))                   # 定格静帧
                outside = os.path.join(d, 'still.jpg')
                with open(outside, 'wb') as f:
                    f.write(b'x')
                self.assertFalse(wa._proxy_needed(dict(lib, path=outside)))                   # 不在素材库
            finally:
                os.remove(path)

    def test_inaccurate_frame_count_metadata_does_not_reject_a_good_proxy(self):
        # 流拷贝剪出来的片子，容器里记的帧数可能是错的（实测写着 754、实际 634）：
        # 不能只凭元数据就判代理对不上，要量代理的真实帧率，和原片的帧率对
        from unittest import mock
        wa = self.wa
        facts = {'/src.mp4': (10.0, 754), '/p.mp4': (10.0, 600)}
        sampled = []
        def with_measured(measured, fps=60.0):
            return mock.patch.multiple(wa, _video_facts=lambda p: facts[p], _video_fps=lambda p: fps,
                                       _proxy_sample_fps=lambda p: sampled.append(p) or measured)
        with with_measured(60.0):
            self.assertTrue(wa._proxy_consistent('/src.mp4', '/p.mp4'))
        self.assertEqual(sampled, ['/p.mp4'])                   # 量的是代理
        with with_measured(59.0):                               # 真的少了 10 帧（每秒少 1 帧）
            self.assertFalse(wa._proxy_consistent('/src.mp4', '/p.mp4'))
        with with_measured(30.0):                               # 帧率只有一半
            self.assertFalse(wa._proxy_consistent('/src.mp4', '/p.mp4'))
        with with_measured(60.0, fps=0.0):                      # 原片帧率读不出来，没法验证
            self.assertFalse(wa._proxy_consistent('/src.mp4', '/p.mp4'))
        with with_measured(0.0):                                # 代理量不出来
            self.assertFalse(wa._proxy_consistent('/src.mp4', '/p.mp4'))

    def test_a_one_frame_difference_in_the_metadata_counts_as_consistent_without_decoding(self):
        """真机素材：原片记 19888 帧、代理记 19889 帧，时长一模一样。这是容器元数据的舍入差，不是代理坏了。
        以前遇到这种差 1 帧就把代理整段解码一遍数帧——一条 5 分钟的素材 25 秒，而且是在打开工程的会话锁里做的，
        升级后第一次打开含两条这种素材的工程卡了 53 秒（2026-12-05 真机实测）"""
        from unittest import mock
        wa = self.wa
        def forbid(p):
            raise AssertionError('帧数只差一两帧时不该再去解码代理（%s）' % p)
        for src_n, proxy_n in ((19888, 19889), (19889, 19888), (600, 598), (754, 754)):
            with self.subTest(src=src_n, proxy=proxy_n):
                facts = {'/src.mp4': (331.8, src_n), '/p.mp4': (331.8, proxy_n)}
                with mock.patch.multiple(wa, _video_facts=lambda p: facts[p], _video_fps=lambda p: 60.0,
                                         _proxy_sample_fps=forbid, _decoded_frames=forbid):
                    self.assertTrue(wa._proxy_consistent('/src.mp4', '/p.mp4'))

    def test_checking_a_proxy_never_decodes_the_whole_file(self):
        """一致性检查会在打开工程的会话锁里同步执行：不许调用整段解码数帧（_decoded_frames）"""
        from unittest import mock
        wa = self.wa
        src = os.path.join(os.path.dirname(__file__), 'test_editor.py')       # 随便一个存在的文件，内容不会被读
        def forbid(p):
            raise AssertionError('一致性检查里不许整段解码（%s）' % p)
        with mock.patch.multiple(wa, _video_facts=lambda p: (10.0, 754) if p == src else (10.0, 600),
                                 _video_fps=lambda p: 60.0, _proxy_sample_fps=lambda p: 60.0, _decoded_frames=forbid):
            self.assertTrue(wa._proxy_consistent(src, src + '.proxy'))

    @unittest.skipUnless(shutil.which('ffmpeg'), '需要 ffmpeg')
    def test_sampling_reads_only_the_beginning_of_the_proxy_and_measures_its_frame_rate(self):
        with tempfile.TemporaryDirectory() as d:
            p30, p24, tiny = (os.path.join(d, n) for n in ('p30.mp4', 'p24.mp4', 'tiny.mp4'))
            self._video(p30, 20.0, scale='scale=320:180')
            self._video(p24, 20.0, fps=24, scale='scale=320:180')
            self._video(tiny, 1.5, scale='scale=320:180')
            from unittest import mock
            real_run, cmds = self.wa.run, []
            def rec(args, t=30):
                cmds.append(list(args)); return real_run(args, t)
            t = time.time()
            with mock.patch.object(self.wa, 'run', rec):
                m30 = self.wa._proxy_sample_fps(p30)
            took = time.time() - t
            self.assertAlmostEqual(m30, 30.0, delta=0.5)
            # 给 ffprobe 的读取区间就是「开头 PROXY_SAMPLE_SEC 秒」：素材再长也只解这一段
            cmd = cmds[-1]
            self.assertEqual(cmd[cmd.index('-read_intervals') + 1], '%%+%.2f' % self.wa.PROXY_SAMPLE_SEC)
            self.assertLess(took, 3.0, '只解码开头几秒，不该随素材长度线性增长')
            self.assertAlmostEqual(self.wa._proxy_sample_fps(p24), 24.0, delta=0.5)
            self.assertAlmostEqual(self.wa._proxy_sample_fps(tiny), 30.0, delta=0.5)     # 整条比取样窗口还短：按整条算
            self.assertEqual(self.wa._proxy_sample_fps(os.path.join(d, 'nope.mp4')), 0.0)

    @unittest.skipUnless(shutil.which('ffmpeg'), '需要 ffmpeg')
    def test_proxy_consistency(self):
        with tempfile.TemporaryDirectory() as d:
            src, good, short = (os.path.join(d, n) for n in ('src.mp4', 'good.mp4', 'short.mp4'))
            self._video(src, 2.0)
            self._video(good, 2.0, scale='scale=640:360')
            self._video(short, 1.0, scale='scale=640:360')
            self.assertTrue(self.wa._proxy_consistent(src, good))
            self.assertFalse(self.wa._proxy_consistent(src, short))
            # 元数据里的帧数不可信时（比如原片是流拷贝剪出来的），靠量代理的真实帧率来判断：
            # 帧率一样的算一致，帧率不一样的不算
            from unittest import mock
            real = {'good': self.wa._video_facts(good), 'src': self.wa._video_facts(src)}
            wrong_fps = os.path.join(d, 'wrong_fps.mp4')
            self._video(wrong_fps, 2.0, fps=24, scale='scale=640:360')
            real['wrong'] = self.wa._video_facts(wrong_fps)
            def facts(p):
                dur, n = real['src' if p == src else 'wrong' if p == wrong_fps else 'good']
                return dur, (n - 150 if p != src else n)            # 把代理这边记的帧数报少 150 帧，模拟不准的元数据
            with mock.patch.object(self.wa, '_video_facts', facts):
                self.assertTrue(self.wa._proxy_consistent(src, good))
                self.assertFalse(self.wa._proxy_consistent(src, wrong_fps))


class SpriteStatusTests(unittest.TestCase):
    def test_ready_status_does_not_outlive_the_file(self):
        # 缩略图拼图的「已生成」只记在内存里：清缓存/撤回授权把文件删掉以后，必须能重新生成
        wa = _load_web_app()
        rel = 'internal/sprite-test.jpg'
        wa._sprite_status[rel] = 'ready'
        with tempfile.TemporaryDirectory() as d:
            path = wa._sprite_path(rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as f:
                f.write(b'x')
            self.assertTrue(wa._sprite_ready(rel))
            os.remove(path)
            self.assertFalse(wa._sprite_ready(rel))


class EditorApiContractTests(unittest.TestCase):
    """用假引擎把接口契约钉住：不装 Concat 也能跑。"""

    def setUp(self):
        wa = self.wa = _load_web_app()
        if importlib.util.find_spec('flask') is None:
            self.skipTest('Flask is not installed in this Python environment')
        self._saved = {k: copy.deepcopy(v) for k, v in wa.EDIT_SESSION.items() if k != 'lock'}
        self._saved_preview = {k: copy.deepcopy(v) for k, v in wa.PREVIEW.items() if k != 'lock'}
        self._saved_tr = dict(wa.TRTASK)
        self._saved_ext = dict(wa.EXTASK)
        self._saved_pw = wa.SETTINGS.get('web_password')
        self._orig = {name: getattr(wa, name) for name in (
            '_edit_spawn', '_concat_engine_binary', 'ConcatEngine', '_export_worker', '_transcribe_worker')}
        wa.EDIT_SESSION.update({'engine': None, 'project': '', 'rev': 0, 'error': ''})
        wa.PREVIEW.update({'engine': None, 'loaded': False, 'rev': -2, 'gen': -1, 'project': ''})
        wa.TRTASK.update({'running': False, 'phase': '', 'error': '', 'count': 0, 'clipId': ''})
        with wa.extask_lk:
            wa.EXTASK.update({'running': False, 'phase': '', 'stage': '', 'pct': 0, 'error': '', 'output': '', 'job': ''})
        wa.SETTINGS['web_password'] = wa.hash_password('editor-pass')
        with wa.lk:
            self._saved_privacy = wa.ST.get('privacy_version')
            wa.ST['privacy_version'] = wa.PRIVACY_VERSION
        self.client = self._client()

    def _client(self):
        c = self.wa.app.test_client()
        self.assertEqual(c.post('/api/auth/login', json={'password': 'editor-pass'}).status_code, 200)
        return c

    def tearDown(self):
        wa = self.wa
        for session in (wa.EDIT_SESSION, wa.PREVIEW):
            if isinstance(session['engine'], FakeEngine):
                session['engine'] = None
        wa.EDIT_SESSION.update(self._saved)
        wa.PREVIEW.update(self._saved_preview)
        wa.TRTASK.update(self._saved_tr)
        with wa.extask_lk:
            wa.EXTASK.update(self._saved_ext)
        if self._saved_pw is None:
            wa.SETTINGS.pop('web_password', None)
        else:
            wa.SETTINGS['web_password'] = self._saved_pw
        with wa.lk:
            wa.ST['privacy_version'] = self._saved_privacy
        for name, value in self._orig.items():
            setattr(wa, name, value)

    def _attach(self, doc):
        eng = FakeEngine(doc)
        self.wa.EDIT_SESSION.update({'engine': eng,
                                     'project': os.path.join(self.wa.EDITOR_ROOT, 'projects', 'p')})
        os.makedirs(self.wa.EDIT_SESSION['project'], exist_ok=True)
        with open(os.path.join(self.wa.EDIT_SESSION['project'], 'concat.json'), 'w') as f:
            json.dump(doc['project'], f)
        return eng

    def _stub_preview(self, cls=None):
        """预览引擎不走 _edit_spawn，而是直接 new ConcatEngine：换成假引擎。"""
        made = []
        factory_cls = cls or FakeEngine

        def factory(*args, **kwargs):
            eng = factory_cls(_doc([]))
            made.append(eng)
            return eng
        self.wa.ConcatEngine = factory
        self.wa._concat_engine_binary = lambda: '/usr/bin/true'
        return made

    def test_state_returns_full_clip_properties(self):
        clip = _clip('c1', 'video', 0, 4.0, speed=2.0, flipH=True, blend='screen', muted=True,
                     crop={'left': 0.1, 'right': 0, 'top': 0, 'bottom': 0},
                     keys=[{'at': 0, 'property': 'scale', 'value': 1}],
                     videoEffects=[{'id': 'concat.adjust', 'params': {}, 'enabled': True}])
        self._attach(_doc([clip]))
        data = self.client.get('/api/editor/state').get_json()
        c = data['clips'][0]
        self.assertTrue(data['ok'])
        for key in ('speed', 'flipH', 'blend', 'muted', 'crop', 'keys', 'videoEffects'):
            self.assertEqual(c[key], clip[key], key)
        self.assertEqual((c['media'], c['track']), ('', 'T1'))
        self.assertEqual(data['fps'], 30.0)
        self.assertEqual([t['id'] for t in data['tracks']], ['T1', 'T2'])
        self.assertIn('proxy', data)

    def test_refused_command_is_400_not_success(self):
        eng = self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        eng.refuse = {'edit_apply'}
        resp = self.client.post('/api/editor/cmd', json={'op': 'addClip', 'mediaId': 'm1', 'trackId': 'T9', 'start': 0})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('引擎拒绝', resp.get_json()['error'])
        self.assertNotIn('project_save', [n for n, _ in eng.calls])      # 失败的命令不该被存盘

    def test_creating_command_without_created_id_is_reported(self):
        eng = self._attach(_doc([_clip('c1', 'video', 0, 4)],
                                media=[{'id': 'm1', 'kind': 'video', 'path': '/x.mp4', 'name': 'x.mp4', 'hasAudio': False}]))
        # 命令合法，但引擎没有造出新片段（createdId 为空）
        resp = self.client.post('/api/editor/cmd', json={'op': 'addClipAtFirstFree', 'mediaId': 'm1', 'start': 0})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('操作未生效', resp.get_json()['error'])
        self.assertNotIn('project_save', [n for n, _ in eng.calls])

    def test_op_outside_whitelist_rejected_before_touching_engine(self):
        eng = self._attach(_doc([]))
        resp = self.client.post('/api/editor/cmd', json={'op': 'formatDisk', 'path': '/'})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (400, 'op_not_allowed'))
        self.assertEqual(eng.calls, [])

    def test_export_width_follows_timeline_aspect(self):
        started = []
        wa = self.wa

        langs = []

        def fake_worker(eng, proj, args, out, lang=''):   # 不真的渲染：只记下参数，直接算完成
            started.append(args)
            langs.append(lang)
            with wa.extask_lk:
                wa.EXTASK.update({'running': False, 'phase': 'done'})
        wa._export_worker = fake_worker

        def export_with(height, width=1920, th=1080):
            self._attach(_doc([_clip('c1', 'video', 0, 1)], width=width, height=th))
            before = len(started)
            resp = self.client.post('/api/editor/export', json={'codec': 'h264', 'height': height, 'crf': 22})
            self.assertEqual(resp.status_code, 200, resp.get_json())
            for _ in range(200):                     # 渲染线程是异步起的，等它拿到参数
                if len(started) > before:
                    break
                time.sleep(0.01)
            args = started[-1]
            self.assertEqual(args['crf'], 22)
            self.assertEqual(os.path.dirname(args['output']), os.path.join(wa.EDITOR_ROOT, 'exports'))
            return args.get('width'), args.get('height')
        self.assertEqual(export_with(720), (1280, 720))
        self.assertEqual(export_with(480), (854, 480))
        self.assertEqual(export_with(2160), (3840, 2160))
        w, h = export_with(720, width=1080, th=1920)      # 竖屏时间线
        self.assertEqual((h, w % 2), (720, 0))
        self.assertAlmostEqual(w / h, 1080 / 1920, delta=0.01)
        # 请求里的界面语言交给导出线程（成片文件名的前缀跟它走）；不带就是空
        self._attach(_doc([_clip('c1', 'video', 0, 1)]))
        before = len(started)
        self.assertEqual(self.client.post('/api/editor/export', json={'codec': 'h264', 'lang': 'en'}).status_code, 200)
        for _ in range(200):
            if len(started) > before:
                break
            time.sleep(0.01)
        self.assertEqual(langs[-1], 'en')
        self.assertEqual(langs[0], '')
        self._attach(_doc([_clip('c1', 'video', 0, 1)]))
        self.assertEqual(self.client.post('/api/editor/export', json={'codec': 'h264'}).status_code, 200)
        self._attach(_doc([]))
        resp = self.client.post('/api/editor/export', json={'codec': 'h264'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('时间轴是空的', resp.get_json()['error'])
        self.assertFalse(self.wa.EXTASK['running'])         # 拒绝之后导出位要放掉

    def test_export_refused_while_cutout_model_is_missing(self):
        self.wa._export_worker = lambda *args, **kwargs: None
        self._attach(_doc([_clip('c1', 'video', 0, 1, cutout={'mode': 'auto', 'feather': 0.01})]))
        self.assertFalse(self.wa._cutout_model_ready())
        resp = self.client.post('/api/editor/export', json={'codec': 'h264'})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (409, 'cutout_model_missing'))
        self.assertFalse(self.wa.EXTASK['running'])

    def test_export_refused_while_another_is_running(self):
        self._attach(_doc([_clip('c1', 'video', 0, 1)]))
        with self.wa.extask_lk:
            self.wa.EXTASK['running'] = True
        resp = self.client.post('/api/editor/export', json={'codec': 'h264'})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (409, 'already_running'))

    def test_export_progress_never_goes_backwards(self):
        """渲染到 98% 之后引擎的收尾阶段把 fraction 归 0：进度不能倒退，也不能被当成卡死。"""
        wa = self.wa
        polls = [{'state': 'running', 'stage': 'rendering', 'fraction': 0.5},
                 {'state': 'running', 'stage': 'rendering', 'fraction': 0.98},
                 {'state': 'running', 'stage': 'rendering', 'fraction': 0.0},
                 {'state': 'running', 'stage': 'rendering', 'fraction': 0.0},
                 {'state': 'done', 'stage': 'done', 'fraction': 1.0}]
        seen = []
        eng = FakeEngine(_doc([]))
        raw_tool = eng.tool

        def tool(name, args=None, timeout=120):
            if name != 'export_status':
                return raw_tool(name, args, timeout)
            st = polls[min(len(seen), len(polls) - 1)]
            with wa.extask_lk:
                seen.append(wa.EXTASK['pct'])      # 每次轮询时界面读到的进度
            return {'text': '', 'json': dict(st), 'isError': False}
        eng.tool = tool
        out = os.path.join(wa.EDITOR_ROOT, 'exports', 'job-1.mp4')
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, 'wb') as f:
            f.write(b'x')
        slept = []
        orig_sleep = time.sleep
        time.sleep = lambda s: slept.append(s)
        try:
            self._orig['_export_worker'](eng, '/p/concat.json', {'output': out}, out)
        finally:
            time.sleep = orig_sleep
        self.assertEqual(seen, [0, 50, 98, 98, 98])  # 开头是导出前的 0；之后四次轮询：98% 之后停在 98%，不回到 0
        self.assertEqual(len(slept), 4)              # fraction 归 0 没有触发卡死中止
        self.assertEqual((wa.EXTASK['phase'], wa.EXTASK['pct']), ('done', 100))
        self.assertTrue(wa.EXTASK['output'].startswith('剪辑/'))

    def test_export_file_name_follows_the_ui_language(self):
        """成片默认文件名的前缀跟界面语言：英文界面下是 Edit-…，中文（或请求里没带语言）是 剪辑-…。
        文件夹名不随语言变——那是磁盘上的固定目录，界面靠它找到成片。"""
        wa = self.wa
        eng = FakeEngine(_doc([]))
        out = os.path.join(wa.EDITOR_ROOT, 'exports', 'job-name.mp4')
        os.makedirs(os.path.dirname(out), exist_ok=True)

        def run(lang):
            with open(out, 'wb') as f:
                f.write(b'x')
            if lang is None:
                self._orig['_export_worker'](eng, '/p/concat.json', {'output': out}, out)       # 老写法：4 个参数
            else:
                self._orig['_export_worker'](eng, '/p/concat.json', {'output': out}, out, lang)
            return wa.EXTASK['phase'], wa.EXTASK['output']

        self.assertRegex(run('en')[1], r'^剪辑/Edit-\d{8}-\d{6}\.mp4$')
        self.assertRegex(run('zh')[1], r'^剪辑/剪辑-\d{8}-\d{6}\.mp4$')
        self.assertRegex(run(None)[1], r'^剪辑/剪辑-\d{8}-\d{6}\.mp4$')
        self.assertEqual(wa._export_prefix('EN'), 'Edit')                 # 大小写不敏感
        self.assertEqual(wa._export_prefix('en', auto=True), 'Auto-Edit')
        self.assertEqual(wa._export_prefix('', auto=True), '剪辑')

    def test_text_patch_keeps_the_rest_of_the_style(self):
        """引擎对 patch.text 是整体替换：只发改动字段会把文字内容换成「Your text」、其余样式回到默认。"""
        style = {'content': '海边的一天', 'fontSize': 0.08, 'fontWeight': 400, 'color': '#ffffff',
                 'strokeWidth': 0.004, 'shadow': True}
        eng = self._attach(_doc([_clip('c1', 'text', 2, 3, text=dict(style))]))
        sent = lambda: [a for name, a in eng.calls if name == 'edit_apply'][-1]['command']    # noqa: E731

        resp = self.client.post('/api/editor/cmd', json={'op': 'updateClip', 'clipId': 'c1', 'patch': {
            'text': {'fontWeight': 700, 'fontSize': 0.12, 'color': '#ffd166'}}})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertEqual(sent()['patch']['text'], dict(style, fontWeight=700, fontSize=0.12, color='#ffd166'))

        eng.calls.clear()      # 同一个 batch 里连改两次：后一次不能把前一次改掉的字段冲回去
        resp = self.client.post('/api/editor/cmd', json={'op': 'batch', 'commands': [
            {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {'color': '#ff0000'}}},
            {'op': 'updateClip', 'clipId': 'c1', 'patch': {'text': {'content': '改过的标题'}}}]})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        cmds = sent()['commands']
        self.assertEqual(cmds[0]['patch']['text'], dict(style, color='#ff0000'))
        self.assertEqual(cmds[1]['patch']['text'], dict(style, color='#ff0000', content='改过的标题'))

        eng.calls.clear()      # 不带 text 的更新、文字样式不是对象的：原样透传
        self.client.post('/api/editor/cmd', json={'op': 'updateClip', 'clipId': 'c1', 'patch': {'volume': 0.5}})
        self.assertEqual(sent(), {'op': 'updateClip', 'clipId': 'c1', 'patch': {'volume': 0.5}})
        self.client.post('/api/editor/cmd', json={'op': 'updateClip', 'clipId': 'c404', 'patch': {'text': {'content': 'x'}}})
        self.assertEqual(sent()['patch']['text'], {'content': 'x'})       # 片段不存在：没有可补的，照原样发

    def _media_facts(self, frames_by_path):
        self._orig.setdefault('_video_facts', self.wa._video_facts)     # 一个用例里会换几次样本：原函数只记第一次
        self.wa._video_facts = lambda path: frames_by_path[path]
        self._stream_facts({})            # 没给画面流时长的样本一律当成「容器没写」：不去跑真的 ffprobe

    def _stream_facts(self, facts_by_path):
        self._orig.setdefault('_video_stream_facts', getattr(self.wa, '_video_stream_facts', None))
        self.wa._video_stream_facts = lambda path: facts_by_path.get(path, (0.0, 0, 0.0))

    def test_low_fps_media_is_trimmed_to_its_last_visible_frame(self):
        """引擎只把素材最后一帧画到「最后一帧时间点 + 1/时间线帧率」，低帧率素材末尾导出时是黑帧
        （实测 5～60fps 共 15 个样本）。交给引擎的时长要收到最后一个画得出来的输出帧。"""
        wa = self.wa
        clip = os.path.join(wa.DLDIR, 'low-fps.mp4')
        with open(clip, 'wb') as f:
            f.write(b'x')
        vis = lambda frames, duration: wa._edit_visible_duration(clip, duration, frames[0], 30.0)   # noqa: E731
        close = lambda got, frames: self.assertAlmostEqual(got * 30, frames, places=6)                # noqa: E731

        # 低帧率：容器时长比「最后一帧 + 1/30 秒」长，收到最后一个非黑帧
        for fps, frames in (('10/1', 20), ('15/1', 30), ('5/1', 10), ('6/1', 12), ('8/1', 16), ('12/1', 24)):
            self._media_facts({clip: (2.0, frames)})
            num, den = [int(x) for x in fps.split('/')]
            close(vis((num / den, 0), 2.0), int(math.ceil((frames - 1) * 30 * den / num + 0.99)))
        self._media_facts({clip: (3.4, 34)})          # 不是整数秒的时长同样对齐到输出帧
        close(vis((10.0, 0), 3.4), 100)

        # 常规帧率：一帧黑都没有，时长原样
        for fps, frames, duration in (('24/1', 48, 2.0), ('25/1', 50, 2.0), ('30000/1001', 60, 2.002),
                                      ('30/1', 60, 2.0), ('60/1', 120, 2.0), ('16/1', 32, 2.0)):
            self._media_facts({clip: (duration, frames)})
            num, den = [int(x) for x in fps.split('/')]
            self.assertEqual(vis((num / den, 0), duration), duration, fps)

        # 帧数不明 / 帧数与时长对不上（多半是可变帧率）/ 容器比画面长、但画面流没写时长（认不出是不是音轨拖在后面）：不动
        self._media_facts({clip: (2.0, 0)})
        self.assertEqual(vis((10.0, 0), 2.0), 2.0)
        self._media_facts({clip: (2.0, 12)})
        self.assertEqual(vis((30.0, 0), 2.0), 2.0)
        self._media_facts({clip: (2.5, 20)})
        self.assertEqual(vis((10.0, 0), 2.5), 2.5)
        self._media_facts({clip: (2.0, 20)})
        self.assertEqual(wa._edit_visible_duration(clip, None, 10.0, 30.0), None)
        self.assertEqual(wa._edit_visible_duration(clip, 2.0, 0, 30.0), 2.0)
        # 时间线帧率更高时，30fps 素材的最后一帧同样画不满：按时间线帧率收
        self._media_facts({clip: (2.0, 60)})
        self.assertAlmostEqual(wa._edit_visible_duration(clip, 2.0, 30.0, 60.0) * 60, 119, places=6)

    def test_add_media_sends_the_trimmed_duration_to_the_engine(self):
        wa = self.wa
        eng = self._attach(_doc([]))
        clip = os.path.join(wa.DLDIR, 'low-fps.mp4')
        with open(clip, 'wb') as f:
            f.write(b'x')
        probe = {'duration': 2.0, 'kind': 'video',
                 'video': {'codec': 'h264', 'width': 640, 'height': 360, 'frameRateFraction': '10/1'}}
        inner = eng.tool

        def tool(name, args=None, timeout=120):
            if name == 'media_probe':
                eng.calls.append((name, copy.deepcopy(args)))
                return {'text': '', 'json': copy.deepcopy(probe), 'isError': False}
            r = inner(name, args, timeout)
            if name == 'edit_apply':
                r['json'] = {'createdId': 'm-new'}       # 新造素材的命令必须带回 id，否则按「操作未生效」拒绝
            return r
        eng.tool = tool
        self._media_facts({clip: (2.0, 20)})
        sent = lambda: [a for name, a in eng.calls if name == 'edit_apply'][-1]['command']['item']   # noqa: E731

        resp = self.client.post('/api/editor/cmd', json={'op': 'addMedia', 'item': {'path': 'low-fps.mp4'}})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertAlmostEqual(sent()['duration'] * 30, 58, places=6)
        probe['video']['frameRateFraction'] = '30/1'
        self._media_facts({clip: (2.0, 60)})
        self.client.post('/api/editor/cmd', json={'op': 'addMedia', 'item': {'path': 'low-fps.mp4'}})
        self.assertEqual(sent()['duration'], 2.0)

    def test_audio_slightly_outlasting_picture_is_trimmed_to_the_last_visible_frame(self):
        """音轨比画面长的素材：多出来的那点时间没有画面，长出半个输出帧以上就是黑帧——排在最后是成片末尾的黑帧，
        夹在两段中间是切换处闪一帧黑（2026-12-26 ARM 实测）。画面流写明了时长、从 0 秒开始、和帧数对得上、
        音轨只长一点点时，时长同样收到最后一个画得出来的输出帧；长出不到半个输出帧的没有黑帧，不动。"""
        wa = self.wa
        clip = os.path.join(wa.DLDIR, 'av.mp4')
        with open(clip, 'wb') as f:
            f.write(b'x')

        def vis(frames, duration, fps, stream):      # (容器时长, 帧数) 和 (画面流时长, 帧数, 起始时间) 两份样本
            self._media_facts({clip: (duration, frames)})
            self._stream_facts({clip: stream})
            return wa._edit_visible_duration(clip, duration, fps, 30.0)

        self.assertAlmostEqual(vis(180, 7.528435, 24.0, (7.5, 180, 0.0)) * 30, 225, places=6)   # 实测那一支：画面 7.5 秒、音轨 7.528 秒
        self.assertAlmostEqual(vis(30, 1.017, 30.0, (1.0, 30, 0.0)) * 30, 30, places=6)           # 30fps：多 17 毫秒（过半个输出帧）→ 黑帧，收
        self.assertAlmostEqual(vis(30, 1.032, 30.0, (1.0, 30, 0.0)) * 30, 30, places=6)           # ARM 标定样本：多 32 毫秒，不收时末尾一帧黑
        self.assertAlmostEqual(vis(60, 1.06, 60.0, (1.0, 60, 0.0)) * 30, 31, places=6)           # 60fps：最后一帧本来能画到 1 + 1/30 秒，多 60 毫秒才出黑帧
        # 多出来不到半个输出帧：引擎不会多画一帧，没有黑帧，时长不动（ARM 标定：多 10.7 毫秒，导出 120 帧、末帧不是黑）
        self.assertEqual(vis(30, 1.005, 30.0, (1.0, 30, 0.0)), 1.005)
        self.assertEqual(vis(30, 1.010667, 30.0, (1.0, 30, 0.0)), 1.010667)
        self.assertEqual(vis(60, 1.0217, 60.0, (1.0, 60, 0.0)), 1.0217)
        # 应用自己导出的成片再拖回时间轴：容器时长只比「帧数÷帧率」多零点几微秒，不动
        self.assertEqual(vis(872, 29.066667, 30.0, (29.066667, 872, 0.0)), 29.066667)
        self.assertEqual(vis(180, 7.9, 24.0, (7.5, 180, 0.0)), 7.9)                             # 音轨长得多的：是素材本来的样子，不动
        # 画面流没写时长 / 帧数对不上 / 和按帧数算出来的长度对不上（多半可变帧率）/ 不是从 0 秒开始：不动
        for stream in ((0.0, 0, 0.0), (7.5, 179, 0.0), (7.2, 180, 0.0), (7.6, 180, 0.0), (7.5, 180, 0.033)):
            self.assertEqual(vis(180, 7.528435, 24.0, stream), 7.528435, stream)

    def test_add_media_sends_the_trimmed_duration_for_audio_outlasting_picture(self):
        wa = self.wa
        eng = self._attach(_doc([]))
        clip = os.path.join(wa.DLDIR, 'av.mp4')
        with open(clip, 'wb') as f:
            f.write(b'x')
        probe = {'duration': 7.528435, 'kind': 'video', 'audio': {'codec': 'aac'},
                 'video': {'codec': 'h264', 'width': 640, 'height': 360, 'frameRateFraction': '24/1'}}
        inner = eng.tool

        def tool(name, args=None, timeout=120):
            if name == 'media_probe':
                eng.calls.append((name, copy.deepcopy(args)))
                return {'text': '', 'json': copy.deepcopy(probe), 'isError': False}
            r = inner(name, args, timeout)
            if name == 'edit_apply':
                r['json'] = {'createdId': 'm-new'}
            return r
        eng.tool = tool
        self._media_facts({clip: (7.528435, 180)})
        self._stream_facts({clip: (7.5, 180, 0.0)})
        resp = self.client.post('/api/editor/cmd', json={'op': 'addMedia', 'item': {'path': 'av.mp4'}})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        item = [a for name, a in eng.calls if name == 'edit_apply'][-1]['command']['item']
        self.assertAlmostEqual(item['duration'] * 30, 225, places=6)

    def test_offline_cutout_creates_engine_data_dir_before_first_status_query(self):
        from pathlib import Path
        from unittest import mock
        import hashlib
        with tempfile.TemporaryDirectory() as root:
            data = Path(root, 'empty-home/.local/share/app.concat')
            image = Path(root, 'model.onnx')
            image.write_bytes(b'fake model')
            info = {'json': {'dirs': {'data': str(data)}}}
            meta = {'size': image.stat().st_size, 'sha256': hashlib.sha256(image.read_bytes()).hexdigest()}
            with mock.patch.object(self.wa, 'STATE_DIR', root), \
                    mock.patch.object(self.wa, 'CUTOUT_BUNDLED', str(image)), \
                    mock.patch.dict(self.wa.CUTOUT_MODEL, meta), \
                    mock.patch.object(self.wa, '_eng', return_value=info):
                self.assertTrue(self.wa._cutout_link(None))
                linked = data / 'cutout-models' / self.wa.CUTOUT_MODEL['file']
                self.assertEqual(linked.read_bytes(), image.read_bytes())
                self.assertTrue(self.wa._cutout_link(None))

    def test_cutout_cannot_be_enabled_without_model(self):
        self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        resp = self.client.post('/api/editor/cutout', json={'clipId': 'c1', 'on': True})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (409, 'cutout_model_missing'))
        self.assertEqual(self.client.post('/api/editor/cutout', json={'clipId': 'nope', 'on': True}).status_code, 400)

    def test_captions_need_a_video_first(self):
        self._attach(_doc([]))
        resp = self.client.post('/api/editor/captions', json={'captions': [{'start': 0, 'end': 1, 'text': 'x'}]})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('先添加视频片段', resp.get_json()['error'])
        resp = self.client.post('/api/editor/captions', json={'captions': [{'start': 2, 'end': 1, 'text': 'x'}]})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (400, 'captions_required'))

    def _media(self, has_audio=True):
        fd, src = tempfile.mkstemp(suffix='.mp4')
        with os.fdopen(fd, 'wb') as f:
            f.write(b'x')
        self.addCleanup(lambda: os.path.exists(src) and os.remove(src))
        return [{'id': 'm1', 'kind': 'video', 'name': 'a.mp4', 'path': src, 'hasAudio': has_audio}]

    def test_whisper_falls_back_to_image_without_overwriting_partial_state(self):
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(self.wa, 'STATE_DIR', root), \
                mock.patch.object(self.wa, 'WHISPER_BUNDLED', os.path.join(root, 'image')):
            saved = Path(root, 'whisper-models/faster-whisper-base')
            bundled = Path(root, 'image/faster-whisper-base')
            saved.mkdir(parents=True)
            (saved / 'model.bin').write_bytes(b'user')
            self.assertFalse(self.wa._whisper_models()[0]['ready'])
            bundled.mkdir(parents=True)
            for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
                (bundled / name).write_bytes(b'image')
            self.assertEqual(self.wa._whisper_local_model('base'), str(bundled))
            self.assertTrue(self.wa._whisper_models()[0]['ready'])
            self.assertIsNone(self.wa._whisper_local_model('small'))
            for name in ('config.json', 'tokenizer.json', 'vocabulary.json'):
                (saved / name).write_bytes(b'user')
            self.assertEqual(self.wa._whisper_local_model('base'), str(saved))
            self.assertEqual((saved / 'model.bin').read_bytes(), b'user')

    def test_editor_shows_only_installed_speech_features(self):
        from unittest import mock
        with mock.patch.object(self.wa, 'find_spec', return_value=None):
            page = self.client.get('/').get_data(as_text=True)
            self.assertRegex(page, r'<button id="edAutoCaptionSel"[^>]* disabled>')
            self.assertNotIn('id="edWhisperModel"', page)
            self.assertIn('id="edCaptionsAdd"', page)
        for ready, label in [(True, 'base（已就绪）'), (False, 'base（首次需下载）')]:
            models = [{'size': 'base', 'ready': ready}]
            with mock.patch.object(self.wa, 'find_spec', return_value=object()), \
                    mock.patch.object(self.wa, '_whisper_models', return_value=models):
                page = self.client.get('/').get_data(as_text=True)
                self.assertIn('<option value="base">' + label + '</option>', page)
                self.assertNotRegex(page, r'<button id="edAutoCaptionSel"[^>]* disabled>')

    def test_transcribe_checks_clip_and_audio(self):
        self._attach(_doc([_clip('c1', 'video', 0, 4, mediaId='m1')], media=self._media()))
        self.assertEqual(self.client.post('/api/editor/transcribe/start', json={'clipId': 'gone'}).status_code, 404)
        self._attach(_doc([_clip('c1', 'video', 0, 4, mediaId='m1')], media=self._media(has_audio=False)))
        resp = self.client.post('/api/editor/transcribe/start', json={'clipId': 'c1'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('没有声音', resp.get_json()['error'])
        self._attach(_doc([_clip('c1', 'video', 0, 0.1, mediaId='m1')], media=self._media()))
        self.assertEqual(self.client.post('/api/editor/transcribe/start', json={'clipId': 'c1'}).status_code, 400)

    def test_transcribe_window_maps_speed_back_to_source_time(self):
        # 时间轴上 3 秒的 2 倍速片段 = 源片里 6 秒；起点是源片时间
        self._attach(_doc([_clip('c1', 'video', 4, 3, sourceStart=2.0, speed=2.0, mediaId='m1')], media=self._media()))
        got = []
        self.wa._transcribe_worker = lambda *args: got.append(args)
        resp = self.client.post('/api/editor/transcribe/start', json={'clipId': 'c1', 'model': 'small'})
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertEqual((got[0][1], got[0][2], got[0][3]), (2.0, 6.0, 'small'))
        self.assertTrue(self.wa.TRTASK['running'])
        # 转写进行中不许再开一个
        self._attach(_doc([_clip('c1', 'video', 4, 3, sourceStart=2.0, speed=2.0, mediaId='m1')], media=self._media()))
        resp = self.client.post('/api/editor/transcribe/start', json={'clipId': 'c1'})
        self.assertEqual((resp.status_code, resp.get_json()['error']), (409, 'already_running'))

    def test_restart_recovery_reports_a_live_session(self):
        wa = self.wa
        proj = os.path.join(wa.EDITOR_ROOT, 'projects', 'restore-me')
        os.makedirs(proj, exist_ok=True)
        doc = _doc([_clip('c1', 'video', 0, 4)])
        with open(os.path.join(proj, 'concat.json'), 'w') as f:
            json.dump(doc['project'], f)
        wa._edit_last_set(proj)
        wa.EDIT_SESSION.update({'engine': None, 'project': ''})
        made = []

        def spawn():
            eng = FakeEngine(doc)
            made.append(eng)
            return eng
        wa._edit_spawn = spawn
        wa._concat_engine_binary = lambda: '/usr/bin/true'
        # 界面靠 has_session 决定「接着上次工程」还是「新建空项目」
        data = self.client.get('/api/editor/session').get_json()
        self.assertTrue(data['has_session'])
        self.assertTrue(data['recovered'])
        self.assertEqual([c['id'] for c in data['clips']], ['c1'])
        self.assertEqual(data['project'], proj)
        self.assertEqual([n for n, _ in made[0].calls], ['project_open', 'project_get'])

    def test_no_session_and_no_last_project_leaves_it_to_the_client(self):
        wa = self.wa
        wa._edit_last_set('')
        wa.EDIT_SESSION.update({'engine': None, 'project': ''})
        data = self.client.get('/api/editor/session').get_json()
        self.assertFalse(data['has_session'])
        self.assertNotIn('clips', data)
        self.assertEqual(self.client.get('/api/editor/state').status_code, 400)
        self.assertEqual(self.client.get('/api/editor/preview?time=1').status_code, 404)

    def test_withdraw_clears_editor_data_shares_and_ai_index(self):
        # 政策承诺撤回后回到首次使用状态：剪辑数据、分享页、AI 索引、排队的代理转码都不能留
        wa = self.wa
        eng = self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        os.makedirs(wa.PROXY_DIR, exist_ok=True)
        with open(os.path.join(wa.PROXY_DIR, 'p.mp4'), 'wb') as f:
            f.write(b'x')
        for path in (wa.SHARES_FILE, wa.DAILY_FILE, wa.SEM_STATE_FILE):
            with open(path, 'w') as f:
                f.write('{}')
        os.makedirs(wa.SEM_DIR, exist_ok=True)
        with open(os.path.join(wa.SEM_DIR, 'index.json'), 'w') as f:
            f.write('{"internal/a.jpg": {"caption": "birthday party"}}')
        os.makedirs(wa.SIMILAR_DIR, exist_ok=True)
        with open(os.path.join(wa.SIMILAR_DIR, 'hashes.json'), 'w') as f:
            f.write('{"internal/a.jpg": "00"}')
        with wa.PROXY['lk']:
            wa.PROXY['queue'].append(('/x.mp4', '/y.mp4'))
            wa.PROXY['active'] = {'src': '/x.mp4', 'name': 'x.mp4', 'pct': 40}
        with wa.sem_lk:
            wa.SEM_STATE['queue'] = [{'path': 'internal/a.jpg'}]
        self.addCleanup(lambda: [os.path.exists(x) and os.remove(x) for x in (wa.SHARES_FILE, wa.DAILY_FILE, wa.SEM_STATE_FILE)])
        resp = self.client.post('/api/privacy/withdraw')
        self.assertEqual(resp.status_code, 200, resp.get_json())
        self.assertTrue(eng.closed)                                   # 引擎进程关掉
        self.assertFalse(os.path.exists(wa.EDITOR_ROOT))              # 工程、代理、预览工程
        for path in (wa.SHARES_FILE, wa.DAILY_FILE, wa.SEM_STATE_FILE):
            self.assertFalse(os.path.exists(path), path)
        self.assertEqual(os.listdir(wa.SEM_DIR), [])                  # AI 索引目录清空
        self.assertEqual(os.listdir(wa.SIMILAR_DIR), [])
        with wa.PROXY['lk']:
            self.assertEqual((wa.PROXY['queue'], wa.PROXY['active']), ([], None))
        self.assertEqual(wa.SEM_STATE['queue'], [])
        # 会话也一并作废：之后的接口请求要先重新登录
        self.assertEqual(self.client.get('/api/editor/state').status_code, 401)

    def test_preview_uses_a_separate_engine_and_the_mirrored_project(self):
        wa = self.wa
        edit_engine = self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        made = self._stub_preview()
        resp = self.client.get('/api/editor/preview?time=1.5')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, 'image/jpeg')
        preview_engine = made[-1]
        self.assertIsNot(preview_engine, edit_engine)                # 编辑引擎不被预览占用
        self.assertEqual([n for n, _ in preview_engine.calls], ['project_open', 'preview_frame'])
        args = preview_engine.calls[-1][1]
        self.assertEqual((args['path'], args['time']), (wa.PREVIEW_PROJECT, 1.5))
        self.assertTrue(os.path.isfile(os.path.join(wa.PREVIEW_PROJECT, 'concat.json')))
        # 编辑后（rev 变了）要重新镜像，并且必须先 close 再 open（对已打开的工程 open 不读盘）
        wa.EDIT_SESSION['rev'] += 1
        self.assertEqual(self.client.get('/api/editor/preview?time=2.5').status_code, 200)
        self.assertEqual([n for n, _ in preview_engine.calls][-3:], ['project_close', 'project_open', 'preview_frame'])
        self.assertEqual(edit_engine.calls, [])                      # 预览全程不碰编辑引擎

    def test_preview_engine_errors_are_not_served_as_stale_frames(self):
        made = self._stub_preview()
        self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        self.assertEqual(self.client.get('/api/editor/preview?time=0.5').status_code, 200)
        made[-1].preview_error = 2                   # 重新镜像一次也还是失败
        resp = self.client.get('/api/editor/preview?time=1.5')
        self.assertEqual(resp.status_code, 503)
        self.assertIn('media file missing', resp.get_json()['error'])
        self.assertTrue(made[-1].closed)            # 状态不对的预览进程被关掉
        self.assertEqual(len(made), 1)
        made[-1].preview_error = 1                   # 只失败一次：重新镜像后就好了
        resp = self.client.get('/api/editor/preview?time=2.5')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(made), 2)               # 上一步关掉的那个在这里被重开

    def test_only_the_newest_queued_preview_is_rendered(self):
        self._attach(_doc([_clip('c1', 'video', 0, 4)]))
        gate, rendering = threading.Event(), threading.Event()

        class Gated(FakeEngine):
            def tool(self, name, args=None, timeout=120):
                if name == 'preview_frame' and not gate.is_set():
                    rendering.set()                  # 第一帧正在渲染……
                    gate.wait(5)
                return FakeEngine.tool(self, name, args, timeout)
        self._stub_preview(Gated)
        # 三个客户端先登录好（登录接口有节流，别放进计时窗口里）
        clients = {key: self._client() for key in ('1', '2', '3')}
        out = {}

        def fetch(key):
            out[key] = clients[key].get('/api/editor/preview?time=' + key).status_code

        def queued(count):
            for _ in range(500):
                if self.wa.PREVIEW_GEN['n'] >= count:
                    return True
                time.sleep(0.01)
            return False
        first = threading.Thread(target=fetch, args=('1',))
        first.start()
        self.assertTrue(rendering.wait(5))
        base = self.wa.PREVIEW_GEN['n']
        # 播放头一路拖过去，后面又排了两个请求（先排 '2' 再排 '3'，顺序要确定）
        later = []
        for key, count in (('2', 1), ('3', 2)):
            t = threading.Thread(target=fetch, args=(key,))
            t.start()
            later.append(t)
            self.assertTrue(queued(base + count))
        gate.set()                                   # 第一帧渲染完
        first.join(5)
        for t in later:
            t.join(5)
        self.assertEqual(out, {'1': 200, '2': 204, '3': 200})   # 中间那帧已经没人要了


class SlowEngineCallLogTests(unittest.TestCase):
    """引擎调用慢的时候要留日志，而且「排在别的调用后面」和「引擎自己慢」分开记。

    2026-12-01 真机上打开一个 25 片段的工程用过一次 51 秒，之后同一个容器里再也复现不了；
    当时没有任何计时，分不清是等锁还是引擎慢。
    """

    def _engine(self):
        if APP_DIR not in sys.path:          # 单独跑这个类时，别的用例类还没把应用目录加进来
            sys.path.insert(0, APP_DIR)
        from concat_engine import ConcatEngine
        return ConcatEngine.__new__(ConcatEngine)      # 不启动进程，只测日志这一个方法

    def test_fast_calls_are_silent(self):
        with self.assertNoLogs('luna.concat', level='WARNING') if hasattr(self, 'assertNoLogs') else _NoLogGuard('luna.concat'):
            self._engine()._log_if_slow('tools/call', {'name': 'project_open'}, 0.2, 1.5)

    def test_slow_engine_and_long_wait_are_logged_separately(self):
        with self.assertLogs('luna.concat', level='WARNING') as cm:
            self._engine()._log_if_slow('tools/call', {'name': 'project_open'}, 0.1, 51.2)
            self._engine()._log_if_slow('tools/call', {'name': 'edit_apply'}, 12.3, 0.05)
            self._engine()._log_if_slow('tools/list', None, 2.0, 0.0)
        text = '\n'.join(cm.output)
        self.assertIn('tools/call project_open engine 51.2s, waited 0.1s', text)
        self.assertIn('tools/call edit_apply engine 0.1s, waited 12.3s', text)
        self.assertIn('tools/list engine 0.0s, waited 2.0s', text)

    def test_bad_params_do_not_raise(self):
        self._engine()._log_if_slow('tools/call', 'not-a-dict', 5.0, 0.0)


class _NoLogGuard:
    """Python 3.9 没有 assertNoLogs：用挂处理器的方式断言没有日志。"""

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        import logging
        self.records = []

        class H(logging.Handler):
            def emit(self, record):
                self.records.append(record)
        self.handler = H()
        logging.getLogger(self.name).addHandler(self.handler)
        return self

    def __exit__(self, *exc):
        import logging
        logging.getLogger(self.name).removeHandler(self.handler)
        if exc[0] is None:
            assert not self.records, [r.getMessage() for r in self.records]
        return False


class SemanticSettingsTests(unittest.TestCase):
    """AI 搜索的设置接口：可选功能，应用不带预置地址，两个服务都填全才允许启用。"""
    KEYS = ('ai_semantic_enabled', 'ai_vision_url', 'ai_vision_model', 'ai_embedding_url', 'ai_embedding_model')

    def setUp(self):
        wa = self.wa = _load_web_app()
        if importlib.util.find_spec('flask') is None:
            self.skipTest('Flask is not installed in this Python environment')
        self._saved = {k: copy.deepcopy(wa.SETTINGS.get(k)) for k in self.KEYS}
        wa.SETTINGS.update(wa.SEM_DEFAULTS)
        wa.SETTINGS['web_password'] = wa.hash_password('editor-pass')
        with wa.lk:
            self._saved_privacy = wa.ST.get('privacy_version')
            wa.ST['privacy_version'] = wa.PRIVACY_VERSION
        self.client = wa.app.test_client()
        self.assertEqual(self.client.post('/api/auth/login', json={'password': 'editor-pass'}).status_code, 200)

    def tearDown(self):
        wa = self.wa
        wa.SETTINGS.update(self._saved)
        wa.save_settings({k: v for k, v in self._saved.items() if v is not None})
        wa.SETTINGS.pop('web_password', None)
        with wa.lk:
            wa.ST['privacy_version'] = self._saved_privacy

    def post(self, body):
        return self.client.post('/api/semantic/settings', json=body)

    def test_defaults_carry_no_service_address(self):
        d = self.wa.SEM_DEFAULTS
        self.assertFalse(d['ai_semantic_enabled'])
        self.assertEqual((d['ai_vision_url'], d['ai_embedding_url']), ('', ''))   # 发版不带任何预置地址
        self.assertEqual(self.client.get('/api/semantic/settings').get_json()['enabled'], False)

    def test_cannot_enable_without_both_services(self):
        r = self.post({'ai_semantic_enabled': True})
        self.assertEqual((r.status_code, r.get_json()['error']), (400, '请填写画面描述服务地址'))
        r = self.post({'ai_semantic_enabled': True, 'ai_vision_url': 'http://nas.lan:8080'})
        self.assertEqual((r.status_code, r.get_json()['error']), (400, '请填写向量化服务地址'))
        r = self.post({'ai_semantic_enabled': True, 'ai_vision_url': 'http://nas.lan:8080', 'ai_embedding_url': 'nas.lan:8081'})
        self.assertEqual((r.status_code, r.get_json()['error']), (400, '向量化服务地址要以 http:// 或 https:// 开头'))
        self.assertFalse(self.client.get('/api/semantic/settings').get_json()['enabled'])

    def test_enable_with_both_services_then_turn_off(self):
        body = {'ai_semantic_enabled': True, 'ai_vision_url': ' http://nas.lan:8080 ', 'ai_vision_model': 'vl:2b',
                'ai_embedding_url': 'http://nas.lan:8081', 'ai_embedding_model': 'emb:0.6b'}
        self.assertEqual(self.post(body).status_code, 200)
        got = self.client.get('/api/semantic/settings').get_json()
        self.assertTrue(got['enabled'])
        self.assertEqual((got['ai_vision_url'], got['ai_vision_model'], got['ai_embedding_url']), ('http://nas.lan:8080', 'vl:2b', 'http://nas.lan:8081'))
        self.assertTrue(self.wa._sem_cfg()[0])
        self.assertEqual(self.post({'ai_semantic_enabled': False}).status_code, 200)
        self.assertFalse(self.client.get('/api/semantic/settings').get_json()['enabled'])

    def test_switch_on_with_empty_address_counts_as_off(self):
        # 升级前靠着旧默认值把开关打开、地址却是空的：不能当成已启用去请求空地址
        self.wa.SETTINGS.update({'ai_semantic_enabled': True, 'ai_vision_url': '', 'ai_embedding_url': ''})
        self.assertFalse(self.wa._sem_cfg()[0])


if __name__ == '__main__':
    unittest.main()
