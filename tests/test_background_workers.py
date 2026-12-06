"""后台线程的健壮性与取帧方式（2026-12-05）。

真机日志：升级后第一次打开 25 片段的工程，缩略图条线程给一条 292 秒的 4K60 素材整段解码时 ffmpeg 超时，
异常没人接，线程直接退出——之后所有缩略图条（时间轴胶片、素材库悬停预览）都生成不出来，直到重启。
同一台机器上，自动剪辑的画面分析对长片也是整段解码，超时后那条素材被悄悄跳过。

相机素材（4K60 HEVC）软解每秒只有二三十帧，整段解码的耗时和素材长度成正比。两处都改成「只解关键帧」之后
耗时与素材长度无关（真机实测：292 秒的素材，缩略图条 3.4 秒、画面分析 13.5 秒）。
"""
import importlib
import importlib.util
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

from PIL import Image

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


def _load_web_app():
    if 'web_app' in sys.modules:
        return sys.modules['web_app']
    if importlib.util.find_spec('flask') is None:
        raise unittest.SkipTest('Flask is not installed in this Python environment')
    root = tempfile.mkdtemp(prefix='luna-workers-')
    config = {'camera_host': '192.0.2.1', 'camera_ssid': '', 'camera_password': '',
              'wifi_backend': 'none', 'wifi_iface': None,
              'download_dir': os.path.join(root, 'downloads'),
              'state_dir': os.path.join(root, 'state'), 'web_port': 18779}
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
    # LUNA_TEST_APP：换一份 app 目录来跑（做反向对照用：拿去掉保护的版本跑，测试必须失败）
    app_dir = os.environ.get('LUNA_TEST_APP') or os.path.abspath(os.path.join(REPO, 'app'))
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    return importlib.import_module('web_app')


class _StopLoop(BaseException):
    """只在测试里用：让一个测试起的工作线程从循环里出来"""


class _Patch:
    """临时替换模块属性，退出时恢复。web_app 在测试进程里只有一份，别把别的用例的东西改坏。"""

    def __init__(self, obj, **attrs):
        self.obj, self.attrs = obj, attrs

    def __enter__(self):
        self.saved = {k: getattr(self.obj, k) for k in self.attrs}
        for k, v in self.attrs.items():
            setattr(self.obj, k, v)
        return self.obj

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(self.obj, k, v)
        return False


def _fake_run(calls, seek_ok=True, full_ok=True, last_keyframe=None, keyframes=None, per_second=None):
    """替身 run()：按命令长什么样决定成败，并记下每一条命令。

    seek_ok      定位取关键帧的命令成不成
    last_keyframe 最后一个关键帧的时间：-ss 超过它就取不到帧（和真 ffmpeg 一样）
    keyframes    整段只解关键帧时写出的帧亮度列表（None = 不走这条分支）
    per_second   整段解码（每秒一帧）时写出的帧亮度列表
    """
    def run(args, t=30):
        args = list(args)
        calls.append(args)
        out = args[-1]
        joined = ' '.join(args)
        ok = True
        if '-skip_frame' in args and '-frames:v' in args:          # 定位取一帧
            ok = seek_ok and (last_keyframe is None or float(args[args.index('-ss') + 1]) <= last_keyframe)
        elif 'fps=1/' in joined:                                   # 整段解码拼成一条
            ok = full_ok
        levels = None                                                  # 出帧的命令：按给定的亮度写一组画面
        if os.path.basename(out) == 'f_%04d.jpg' and keyframes is not None:
            levels = per_second if joined.startswith('ffmpeg -y -i ') and 'fps=1,scale=256:-2' in joined else keyframes
        if levels is not None:
            d = os.path.dirname(out)
            for f in os.listdir(d):
                if f.endswith('.jpg'):
                    os.remove(os.path.join(d, f))
            for i, level in enumerate(levels):
                Image.new('L', (64, 36), level).save(os.path.join(d, 'f_%04d.jpg' % (i + 1)))
            return types.SimpleNamespace(returncode=0, stdout='')
        if ok:
            with open(out, 'wb') as f:
                f.write(('%s|%d' % (joined, len(calls))).encode())
            return types.SimpleNamespace(returncode=0, stdout='')
        return types.SimpleNamespace(returncode=1, stdout='')
    return run


def _video(wa, name='v.mp4'):
    path = os.path.join(wa.DLDIR, name)
    with open(path, 'wb') as f:
        f.write(b'not-a-real-video')
    return path


class SpriteTimesTests(unittest.TestCase):

    def test_twelve_cells_cover_the_video_without_touching_the_end(self):
        wa = _load_web_app()
        for dur in (7.0, 60.0, 291.776):
            ts = wa._sprite_times(dur)
            self.assertEqual(len(ts), wa.SPRITE_FRAMES)
            self.assertTrue(all(0 < t < dur for t in ts), (dur, ts))
            self.assertEqual(ts, sorted(ts), ts)
            self.assertLess(max(ts), dur - 0.04)          # 贴到片尾的话最后一个时间点后面没有关键帧
            self.assertGreater(min(ts), 0)


class SpriteGenerateTests(unittest.TestCase):

    def setUp(self):
        self.wa = _load_web_app()
        self.calls = []
        _video(self.wa)

    def _generate(self, **fake):
        strip = self.wa._sprite_path('v.mp4')
        self.addCleanup(lambda: os.path.exists(strip) and os.remove(strip))
        with _Patch(self.wa, run=_fake_run(self.calls, **fake), _video_duration=lambda p: self.dur):
            return self.wa._sprite_generate('v.mp4')

    def _seeks(self):
        return [c for c in self.calls if '-skip_frame' in c and '-frames:v' in c]

    def _full(self):
        return [c for c in self.calls if any('fps=1/' in a for a in c)]

    def test_long_video_is_sampled_by_seeking_to_keyframes(self):
        """长素材不再整段解码：12 个时间点各定位一次，只解关键帧，再拼成一条"""
        self.dur = 291.776
        self.assertEqual(self._generate(), 'ready')
        seeks = self._seeks()
        self.assertEqual(len(seeks), 12)
        for cmd in seeks:
            self.assertIn('-skip_frame', cmd)
            self.assertEqual(cmd[cmd.index('-skip_frame') + 1], 'nokey')
        self.assertEqual(len(self._full()), 0)
        self.assertEqual(len([c for c in self.calls if any(a.startswith('tile=') for a in c)]), 1)
        self.assertTrue(os.path.isfile(self.wa._sprite_path('v.mp4')))

    def test_short_video_is_still_decoded_in_one_pass(self):
        """短片的关键帧少，取出来 12 格只有一两幅画面：照旧整段解码、每格取区间中点那一帧"""
        self.dur = 5.9
        self.assertEqual(self._generate(), 'ready')
        self.assertEqual(self._seeks(), [])
        self.assertEqual(len(self._full()), 1)
        self.assertIn('fps=1/0.48183', ' '.join(self._full()[0]))

    def test_falls_back_to_one_pass_when_seeking_does_not_work(self):
        self.dur = 120.0
        self.assertEqual(self._generate(seek_ok=False), 'ready')
        self.assertGreaterEqual(len(self._seeks()), 1)
        self.assertEqual(len(self._full()), 1)

    def test_nothing_is_left_behind_when_both_ways_fail(self):
        self.dur = 120.0
        self.assertEqual(self._generate(seek_ok=False, full_ok=False), 'failed')
        self.assertFalse(os.path.exists(self.wa._sprite_path('v.mp4')))
        self.assertFalse(os.path.exists(self.wa._sprite_path('v.mp4') + '.tmp.jpg'))

    def test_missing_source_is_reported_not_raised(self):
        with _Patch(self.wa, run=_fake_run(self.calls), _video_duration=lambda p: 10.0):
            self.assertEqual(self.wa._sprite_generate('nope/none.mp4'), 'missing')

    def test_seek_backs_off_when_past_the_last_keyframe(self):
        """定位取到的是「时间点处或之后」的第一个关键帧：落在最后一个关键帧之后就没帧可取，要往前挪"""
        out = os.path.join(self.wa.STATE_DIR, 'seek-test.png')
        with _Patch(self.wa, run=_fake_run(self.calls, last_keyframe=10.0)):
            self.assertTrue(self.wa._sprite_keyframe('v.mp4', 12.0, out, time.time() + 60))
            self.assertEqual(float(self.calls[-1][self.calls[-1].index('-ss') + 1]), 10.0)
            self.assertTrue(os.path.isfile(out))
            before = len(self.calls)
            self.assertFalse(self.wa._sprite_keyframe('v.mp4', 0.05, out + '.2', time.time() - 1))   # 已经超时
            self.assertEqual(len(self.calls), before)

    def test_each_cell_gets_the_keyframe_nearest_to_its_own_time(self):
        """定位取到的是「定位点处或之后」的第一个关键帧。相机素材关键帧隔 2 秒一个：按目标时间直接定位，
        每一格都会取到后面那一个关键帧（比所在时间段晚 1~2 秒，第一格不是片头、最后一格和前一格重复）。
        定位点提前 1 秒之后：每一格离自己的时间不超过 1 秒，第一格是第一帧，最后一格不重复"""
        wa = self.wa
        gop, last = 2.0, 22.0                                   # 关键帧在 0, 2, 4 … 22 秒；素材 23.7 秒
        picked = []

        def run(args, t=30):
            self.calls.append(list(args))
            if '-ss' not in args:
                with open(args[-1], 'wb') as f:
                    f.write(b'x')
                return types.SimpleNamespace(returncode=0, stdout='')
            at = float(args[args.index('-ss') + 1])
            kf = math.ceil(round(at / gop, 6)) * gop              # 定位点处或之后的第一个关键帧
            if at <= last and kf <= last + 1e-6:
                picked.append(min(kf, last))
                with open(args[-1], 'wb') as f:
                    f.write(b'png')
                return types.SimpleNamespace(returncode=0, stdout='')
            return types.SimpleNamespace(returncode=1, stdout='')
        times = wa._sprite_times(23.7)
        with _Patch(wa, run=run):
            td = tempfile.mkdtemp(dir=wa.STATE_DIR)
            self.addCleanup(shutil.rmtree, td, True)
            self.assertTrue(wa._sprite_by_seeks(wa.DLDIR + '/v.mp4', 23.7, os.path.join(td, 'strip.jpg')))
        self.assertEqual(len(picked), 12)
        self.assertEqual(picked[0], 0.0, picked)                  # 第一格是片头的第一帧
        self.assertEqual(picked[-1], last, picked)                # 最后一格用到最后一个关键帧
        self.assertEqual(len(set(picked)), len(picked))           # 没有重复的格子
        for t, kf in zip(times, picked):
            self.assertLessEqual(abs(kf - t), wa.SPRITE_SEEK_LEAD + 1e-6, (t, kf))

    def test_a_time_before_the_lead_still_gets_the_first_frame_and_gives_up_after_that(self):
        """目标时间比「提前量」还小（第一格）：定位到片头去取；片头都取不到就不再重复试"""
        out = os.path.join(self.wa.STATE_DIR, 'lead-test.png')
        with _Patch(self.wa, run=_fake_run(self.calls, seek_ok=False)):
            self.assertFalse(self.wa._sprite_keyframe('v.mp4', 0.5, out, time.time() + 60))
        seeks = [float(c[c.index('-ss') + 1]) for c in self.calls if '-ss' in c]
        self.assertEqual(seeks, [0.0])                           # 只试了片头一次，没有反复试同一个点

    def test_existing_strip_is_reused(self):
        path = self.wa._sprite_path('v.mp4')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(b'x')
        self.assertEqual(self._generate(), 'ready')          # 用完由 _generate 登记的清理删掉
        self.assertEqual(self.calls, [])


class SpriteWorkerTests(unittest.TestCase):

    def test_worker_survives_a_video_that_raises_and_keeps_going(self):
        """2026-12-01 真机：一条素材 ffmpeg 超时，异常冲出循环，线程退出，后面的缩略图条全都没人生成"""
        wa = _load_web_app()
        done = threading.Event()
        seen = []

        def generate(rel):
            if rel == 'a.mp4':
                raise subprocess.TimeoutExpired(['ffmpeg'], 600)
            if rel == 'c.mp4':
                done.set()
                return 'missing'
            return 'ready'
        t = threading.Thread(target=wa._sprite_worker, daemon=True)
        with _Patch(wa, _sprite_generate=generate, _sprite_q=['a.mp4', 'b.mp4', 'c.mp4'],
                    _sprite_status={}, _sprite_fail={}):
            wa._sprite_status.clear()      # 字典被替换过以后，模块里的引用要以新字典为准
            with wa.lk:
                saved_privacy = wa.ST['privacy_version']
                wa.ST['privacy_version'] = wa.PRIVACY_VERSION
            try:
                t.start()
                self.assertTrue(done.wait(15), 'c.mp4 没被处理：线程在 a.mp4 出错后退出了')
                # c.mp4 已处理完，a、b 排在它前面，一定已经处理过了
                self.assertEqual(wa._sprite_status['a.mp4'], 'failed')
                self.assertEqual(wa._sprite_status['b.mp4'], 'ready')
                self.assertEqual(wa._sprite_status['c.mp4'], 'missing')
                self.assertIn('a.mp4', wa._sprite_fail)
                self.assertIn('c.mp4', wa._sprite_fail)
                self.assertNotIn('b.mp4', wa._sprite_fail)
            finally:
                with wa.lk:
                    wa.ST['privacy_version'] = saved_privacy
        t.join(3)

    def test_failed_video_is_not_retried_on_every_request(self):
        wa = _load_web_app()
        q = []
        with _Patch(wa, _sprite_q=q, _sprite_status={}, _sprite_fail={}):
            wa._sprite_status.clear()
            wa._sprite_fail.clear()
            wa._sprite_fail['a.mp4'] = time.time()
            wa._sprite_enqueue('a.mp4')
            self.assertEqual(q, [])                          # 刚失败：这次刷新页面不再排它
            wa._sprite_fail['a.mp4'] = time.time() - wa.SPRITE_RETRY_SEC - 1
            wa._sprite_enqueue('a.mp4')
            self.assertEqual(q, ['a.mp4'])                   # 过了退避时间：可以再试
            wa._sprite_enqueue('a.mp4')
            self.assertEqual(q, ['a.mp4'])                   # 不重复排队
            wa._sprite_status['a.mp4'] = 'generating'
            q.clear()
            wa._sprite_enqueue('a.mp4')
            self.assertEqual(q, [])                          # 正在生成：不重复排


def _write(path, data):
    with open(path, 'wb') as f:
        f.write(data)


class StaleExportTests(unittest.TestCase):
    """上次没走完的导出，启动后在后台收尾。

    真机 exports/ 里留着 4 个共 2.1GB（2026-12-05 实测）：两个是引擎的隐藏临时文件（写了一半），
    另两个是完整能播的成片——其中一个 28 分钟——只是没来得及搬进素材库的「剪辑」。所以不能把目录整个清掉。
    """

    def setUp(self):
        self.wa = wa = _load_web_app()
        self.d = os.path.join(wa.EDITOR_ROOT, 'exports')
        os.makedirs(self.d, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.d, True)
        # 时长探测的替身：名字里带 ok 的读得出时长（完整），其它的读不出（半截）
        self.durations = {}
        def run(args, t=30):
            name = args[-1]
            dur = self.durations.get(os.path.basename(name))
            if dur is None:
                return types.SimpleNamespace(returncode=1, stdout='')
            return types.SimpleNamespace(returncode=0, stdout=str(dur) + '\n')
        patcher = _Patch(wa, run=run)
        patcher.__enter__()
        self.addCleanup(patcher.__exit__, None, None, None)
        # 这几个测试共用进程里同一份 web_app：动到的全局状态退出时都还原，素材库里的「剪辑」每次从空开始
        for key, value in (('privacy_version', wa.PRIVACY_VERSION), ('lib_rev', 0)):
            old = wa.ST.get(key)
            wa.ST[key] = value
            self.addCleanup(wa.ST.__setitem__, key, old)
        self.out_dir = os.path.join(wa.DLDIR, '剪辑')
        shutil.rmtree(self.out_dir, True)
        os.makedirs(self.out_dir)
        self.addCleanup(shutil.rmtree, self.out_dir, True)
        old_pw = wa.SETTINGS.get('web_password')
        wa.SETTINGS['web_password'] = wa.hash_password('test-pass')
        self.addCleanup(wa.SETTINGS.__setitem__, 'web_password', old_pw)

    def _put(self, name, mtime=None):
        path = os.path.join(self.d, name)
        with open(path, 'wb') as f:
            f.write(b'x' * 1024)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _recover(self):
        self.wa._exports_recover(os.listdir(self.d))

    def test_unfinished_files_are_removed(self):
        """引擎的隐藏临时文件、写了一半的成片都删掉；别的文件和子目录不动"""
        self.durations['edit-20261114-114433.mp4'] = 0            # 探测不出时长 = 没写完
        self._put('.edit-20261112-001532.concat-video.mp4')
        self._put('edit-20261114-114433.mp4')
        self._put('notes.txt')
        os.makedirs(os.path.join(self.d, 'keep-me'))
        self._recover()
        self.assertEqual(sorted(os.listdir(self.d)), ['keep-me', 'notes.txt'])
        self.assertEqual(self.wa.ST['log'][-1], '已清理上次没导完的半截文件 2 个')
        self.assertEqual(self.wa.ST['lib_rev'], 0)                 # 没有往素材库里放东西

    def test_finished_export_is_moved_into_the_library(self):
        """写完了、只是没来得及搬走的成片：补搬进「剪辑」，文件名用成片写完的时刻"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 1686.93
        self._put('edit-20261115-162545.mp4', mtime=stamp)
        self._recover()
        out_dir = self.out_dir
        final = os.path.join(out_dir, '剪辑-20261115-173712.mp4')
        self.assertEqual(os.listdir(self.d), [])
        self.assertEqual(os.listdir(out_dir), [os.path.basename(final)])
        self.assertEqual(os.path.getsize(final), 1024)
        self.assertEqual(int(os.path.getmtime(final)), int(stamp))
        self.assertEqual(self.wa.ST['log'][-1], '上次导出完成但没搬进「剪辑」的成片已补上：' + os.path.basename(final))
        self.assertEqual(self.wa.ST['lib_rev'], 1)                 # 页面靠这个数字发现素材库变了
        with self.wa.app.test_client() as c:
            self.assertEqual(c.post('/api/auth/login', json={'password': 'test-pass'}).status_code, 200)
            self.assertEqual(c.get('/api/state').get_json()['lib_rev'], 1)

    def test_an_export_identical_to_one_already_in_the_library_is_not_copied_again(self):
        """真机上的情形：这部成片导出完成后没搬进素材库，用户没看到、后来又导了（素材库里已有一部逐字节相同的）。
        不再放第二份，日志说明是哪一部；清掉残留的那份"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 32.07
        _write(self._put('edit-20261114-114433.mp4', mtime=stamp), b'')          # 占位，避免下面误读
        os.remove(os.path.join(self.d, 'edit-20261114-114433.mp4'))
        src = self._put('edit-20261115-162545.mp4', mtime=stamp)
        existing = os.path.join(self.out_dir, '剪辑-20261114-161905.mp4')       # 名字不一样、内容相同
        _write(existing, b'x' * 1024)
        self._recover()
        self.assertEqual(os.listdir(self.d), [])
        self.assertEqual(os.listdir(self.out_dir), ['剪辑-20261114-161905.mp4'])
        self.assertEqual(self.wa.ST['lib_rev'], 0)                 # 素材库没变
        self.assertEqual(self.wa.ST['log'][-1], '之前没搬进「剪辑」的成片素材库里已经有了（剪辑-20261114-161905.mp4，内容相同），没有重复放')

    def test_an_export_of_the_same_size_but_different_content_is_still_delivered(self):
        """只凭大小相同不能当成重复：内容不同就照常放进去"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 32.07
        self._put('edit-20261115-162545.mp4', mtime=stamp)
        _write(os.path.join(self.out_dir, '剪辑-20261114-161905.mp4'), b'y' * 1024)
        self._recover()
        self.assertEqual(os.listdir(self.d), [])
        self.assertEqual(sorted(os.listdir(self.out_dir)), ['剪辑-20261114-161905.mp4', '剪辑-20261115-173712.mp4'])
        self.assertEqual(self.wa.ST['lib_rev'], 1)

    def test_an_existing_file_that_cannot_be_read_is_not_mistaken_for_a_duplicate(self):
        """判断「是不是同一部」时读不了的现有文件不算相同：否则残留的成片会被当成重复删掉，用户手里就没有完整的那份了"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 32.07
        src = self._put('edit-20261115-162545.mp4', mtime=stamp)
        self.assertFalse(self.wa._same_content(src, os.path.join(self.out_dir, '不存在.mp4')))   # 读不到 = 不相同
        if os.geteuid() == 0:
            return                                              # root 不受权限位限制，下面这段只对普通用户有意义
        existing = os.path.join(self.out_dir, '剪辑-20261114-161905.mp4')
        _write(existing, b'x' * 1024)
        os.chmod(existing, 0)
        self.addCleanup(os.chmod, existing, 0o644)
        self._recover()
        self.assertEqual(os.listdir(self.d), [])               # 没被当成重复：照常补搬
        self.assertEqual(sorted(os.listdir(self.out_dir)), ['剪辑-20261114-161905.mp4', '剪辑-20261115-173712.mp4'])

    def test_a_broken_copy_from_an_interrupted_move_is_replaced_by_the_finished_one(self):
        """上次搬到一半被停掉：素材库里那个同名文件是坏的（比完整的短）——用完整的那份把它换掉"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 1686.93
        self._put('edit-20261115-162545.mp4', mtime=stamp)
        final = os.path.join(self.out_dir, '剪辑-20261115-173712.mp4')
        _write(final, b'x' * 100)                              # 只搬过去一小段
        self._recover()
        self.assertEqual(os.listdir(self.d), [])
        with open(final, 'rb') as f:
            self.assertEqual(len(f.read()), 1024)
        self.assertEqual(self.wa.ST['lib_rev'], 1)

    def test_failed_copy_leaves_no_broken_file_in_the_library(self):
        """exports 和素材库不在同一个盘上，搬 = 复制再删。复制到一半失败：素材库里不能留下一个播不了的文件"""
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 1686.93
        self._put('edit-20261115-162545.mp4', mtime=stamp)
        def copy2(src, dst, *a, **k):
            with open(dst, 'wb') as f:
                f.write(b'half')                                    # 写了一半
            raise OSError(28, 'No space left on device')
        with _Patch(self.wa.shutil, copy2=copy2), self.assertLogs(self.wa.log.name, 'WARNING') as logs:
            self._recover()
        self.assertTrue(any('exports recover' in line for line in logs.output), logs.output)
        self.assertEqual(os.listdir(self.out_dir), [])                            # 素材库里干干净净
        self.assertEqual(os.listdir(self.d), ['edit-20261115-162545.mp4'])      # 源文件还在，下次启动再试

    def test_recovery_runs_in_the_background_on_the_files_listed_before_serving(self):
        """搬一个 2GB 的成片要十几秒，不能卡住启动；清单在开始对外服务之前列好"""
        gate, started, names = threading.Event(), threading.Event(), []

        def slow_tidy(got, parts):
            names.extend(got)
            started.set()
            gate.wait(5)
        self._put('.edit-1.tmp')
        with _Patch(self.wa, _startup_tidy=slow_tidy):
            t0 = time.time()
            self.wa._exports_init()
            took = time.time() - t0
            self.assertTrue(started.wait(5))
            self._put('edit-new.mp4')                               # 开始服务之后才出现的文件：不是上次剩下的
            gate.set()
        self.assertLess(took, 1.0)
        self.assertEqual(names, ['.edit-1.tmp'])

    def test_startup_also_removes_render_temp_files_left_in_the_library(self):
        """接线：收尾线程跑完 exports/ 之后要接着清素材库里的渲染临时文件（单独测过 _render_parts_cleanup，这里测启动路径真的调到它）"""
        part_dir = os.path.join(self.wa.DLDIR, '拼接')
        os.makedirs(part_dir, exist_ok=True)
        stale = os.path.join(part_dir, '拼接-20010101-000000.mp4' + self.wa.RENDER_PART)
        with open(stale, 'wb') as f:
            f.write(b'x')
        self.addCleanup(shutil.rmtree, part_dir, True)
        self.assertEqual(os.listdir(self.d), [])                   # exports/ 是空的：只有素材库里有临时文件
        self.wa._exports_init()
        for _ in range(60):                                        # 后台线程：最多等 3 秒
            if not os.path.exists(stale):
                break
            time.sleep(0.05)
        self.assertFalse(os.path.exists(stale))

    def test_a_crash_in_the_export_recovery_does_not_skip_the_temp_file_cleanup(self):
        """两件事在同一个后台线程里：前一件抛异常不能把后一件带掉"""
        part_dir = os.path.join(self.wa.DLDIR, '拼接')
        os.makedirs(part_dir, exist_ok=True)
        stale = os.path.join(part_dir, '拼接-20010101-000000.mp4' + self.wa.RENDER_PART)
        _write(stale, b'x')
        self.addCleanup(shutil.rmtree, part_dir, True)
        self._put('edit-20010101-000000.mp4')
        with _Patch(self.wa, _exports_recover=lambda names: (_ for _ in ()).throw(RuntimeError('boom'))):
            self.wa._startup_tidy(['edit-20010101-000000.mp4'], self.wa._render_part_names())
        self.assertFalse(os.path.exists(stale))

    def test_a_render_started_after_startup_is_not_touched_by_the_cleanup(self):
        """收尾线程补搬一个 2GB 的成片要十几秒。期间用户发起的渲染已经写出了自己的临时文件：
        清理只能动「启动时列好」的那一批，现列现删会把人家正在写的文件删掉（那次渲染就白做了）"""
        wa = self.wa
        part_dir = os.path.join(wa.DLDIR, '自动剪辑')
        os.makedirs(part_dir, exist_ok=True)
        self.addCleanup(shutil.rmtree, part_dir, True)
        stale = os.path.join(part_dir, 'Auto-Edit-20261115-170000.mp4' + wa.RENDER_PART)
        fresh = os.path.join(part_dir, 'Auto-Edit-20261205-090000.mp4' + wa.RENDER_PART)
        _write(stale, b'old')

        def recover(names):
            _write(fresh, b'being written now')                  # 补搬到一半，用户发起了新的渲染
        self._put('edit-20261115-162545.mp4')                     # exports/ 里有东西：收尾线程会起
        with _Patch(wa, _exports_recover=recover):
            wa._exports_init()                                    # 走真实的 _startup_tidy
            for _ in range(100):                                  # 后台线程：最多等 5 秒
                if not os.path.exists(stale) and os.path.exists(fresh):
                    break
                time.sleep(0.05)
            time.sleep(0.2)
        self.assertFalse(os.path.exists(stale), '上次剩下的临时文件应该被清掉')
        with open(fresh, 'rb') as f:
            self.assertEqual(f.read(), b'being written now')      # 启动之后才出现的那个没被碰
        self.assertEqual(wa.ST['log'][-1], '已清理上次没渲染完的成片临时文件 1 个')

    def test_recovery_stops_when_the_privacy_policy_is_withdrawn_halfway(self):
        """收尾到一半用户撤回了授权：剩下的文件不动（撤回之后不该再往素材库里放东西）"""
        wa = self.wa
        stamp = time.mktime((2026, 11, 15, 17, 37, 12, 0, 0, -1))
        self.durations['edit-20261115-162545.mp4'] = 1686.93
        self.durations['edit-20261114-114433.mp4'] = 32.07
        self._put('edit-20261114-114433.mp4', mtime=stamp)
        self._put('edit-20261115-162545.mp4', mtime=stamp)
        self.assertEqual(sorted(os.listdir(self.d)), ['edit-20261114-114433.mp4', 'edit-20261115-162545.mp4'])
        calls = []

        def accepted():
            calls.append(1)
            return len(calls) <= 2                                  # 进函数查一次、第一个文件前查一次：之后撤回
        with _Patch(wa, privacy_accepted=accepted):
            wa._exports_recover(sorted(os.listdir(self.d)))
        self.assertEqual(sorted(os.listdir(self.d)), ['edit-20261115-162545.mp4'])   # 第二个没动
        self.assertEqual(len(os.listdir(self.out_dir)), 1)

    def test_nothing_left_over_starts_no_recovery(self):
        with _Patch(self.wa, _startup_tidy=lambda got, parts: self.fail('exports 目录是空的、素材库里也没有渲染临时文件，不该起收尾线程')):
            self.wa._exports_init()
        self.assertTrue(os.path.isdir(self.d))
        __import__('shutil').rmtree(self.d, ignore_errors=True)
        self.wa._exports_init()                                     # 目录不存在时建出来
        self.assertTrue(os.path.isdir(self.d))

    def test_recovery_waits_until_the_privacy_policy_is_accepted(self):
        self._put('.edit-1.tmp')
        self.wa.ST['privacy_version'] = ''
        self._recover()
        self.assertEqual(os.listdir(self.d), ['.edit-1.tmp'])

    def test_delivering_a_finished_export_copies_then_renames_then_removes_the_source(self):
        """剪辑工作台导出完成后的「搬进素材库」也走同一套：跨盘复制到一半出错，素材库里不留坏文件，源文件还在"""
        wa = self.wa
        src = self._put('edit-20261115-162545.mp4')
        final = os.path.join(self.out_dir, '剪辑-20261115-173712.mp4')
        real_copy2 = shutil.copy2

        def copy2(a, b, *x, **k):
            _write(b, b'half')
            raise OSError(28, 'No space left on device')
        with _Patch(wa.shutil, copy2=copy2):
            with self.assertRaises(OSError):
                wa._deliver_finished(src, final)
        self.assertEqual(os.listdir(self.out_dir), [])
        self.assertEqual(os.listdir(self.d), ['edit-20261115-162545.mp4'])      # 源文件没丢
        self.assertIs(shutil.copy2, real_copy2)
        wa._deliver_finished(src, final)
        self.assertEqual(os.listdir(self.d), [])
        self.assertEqual(os.listdir(self.out_dir), ['剪辑-20261115-173712.mp4'])

    def test_a_finished_export_that_could_not_be_delivered_is_kept_for_the_next_startup(self):
        """导出已经渲染完、只是放进素材库失败（空间不够）：以前连成片一起删掉，几十分钟白费。现在留着，下次启动补放"""
        wa = self.wa
        src = self._put('edit-20261115-162545.mp4')
        self.durations['edit-20261115-162545.mp4'] = 32.07
        eng = types.SimpleNamespace(tool=lambda *a, **k: {'json': {'job': 'j1', 'state': 'done', 'fraction': 1.0}})

        def _eng(eng_, name, args=None, timeout=120):
            return {'json': {'job': 'j1'}}
        def fail(src, final):
            raise OSError(28, 'No space left on device')
        with _Patch(wa, _eng=_eng, _deliver_finished=fail, _engine_error_tail=lambda: ''):
            wa._export_worker(eng, 'p', {}, src)
        self.assertTrue(os.path.isfile(src))
        # 界面靠这个错误码告诉用户「成片还在，重启后会自动补放」；系统报错原文放在 engine_error 里备查
        self.assertEqual(wa.EXTASK['error'], 'export_deliver_failed')
        self.assertIn('No space left', wa.EXTASK['engine_error'])
        self.assertEqual(wa.EXTASK['running'], False)
        # 渲染没跑完就失败的，照旧删掉，错误码也不一样
        src2 = self._put('edit-20261115-162600.mp4')
        with _Patch(wa, _eng=lambda *a, **k: {'json': {'text': 'engine is offline'}}, _engine_error_tail=lambda: ''):
            wa._export_worker(eng, 'p', {}, src2)                 # export_start 没给出任务号 = 没开始渲染
        self.assertFalse(os.path.exists(src2))
        self.assertNotEqual(wa.EXTASK['error'], 'export_deliver_failed')

    def test_playable_means_the_duration_can_be_read(self):
        """完整性判断靠 ffprobe 读时长：导出中途被打断的文件缺收尾信息，读不出来"""
        probe = self.wa._export_is_playable
        self.durations['ok.mp4'] = 32.07
        self.durations['zero.mp4'] = 0
        self.assertTrue(probe(os.path.join(self.d, 'ok.mp4')))
        self.assertFalse(probe(os.path.join(self.d, 'zero.mp4')))
        self.assertFalse(probe(os.path.join(self.d, 'broken.mp4')))            # 探测报错、没有输出
        self.assertFalse(probe(os.path.join(self.d, 'missing.mp4')))


class LibraryRenderTests(unittest.TestCase):
    """往素材库里写成片（自动剪辑、视频拼接）先写临时名、成了才换成正式名。

    以前是直接往正式文件名里写：渲染到一半失败、或者应用被停掉，素材库里就留下一个播不了的半截成片——
    卡片还在、点开报错、没人清理（2026-12-05 读代码发现，和 exports/ 里那 4 个残留是同一类毛病）。
    """

    def setUp(self):
        self.wa = wa = _load_web_app()
        self.dirs = [os.path.join(wa.DLDIR, n) for n in ('剪辑', '自动剪辑', '拼接')]
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
        self.addCleanup(lambda: [shutil.rmtree(d, True) for d in self.dirs])
        for key, value in (('privacy_version', wa.PRIVACY_VERSION), ('lib_rev', 0)):
            old = wa.ST.get(key)
            wa.ST[key] = value
            self.addCleanup(wa.ST.__setitem__, key, old)
        src = os.path.join(wa.DLDIR, 'a.mp4')                     # 一段「素材」：拼接 / 自动剪辑的输入
        with open(src, 'wb') as f:
            f.write(b'x' * 64)
        self.addCleanup(os.remove, src)

    def _listing(self, folder):
        return sorted(os.listdir(os.path.join(self.wa.DLDIR, folder)))

    def test_a_finished_render_gets_its_final_name(self):
        final = os.path.join(self.dirs[2], '拼接-20010101-000000.mp4')
        self.wa._library_render(final, lambda part: _write(part, b'movie'))
        self.assertEqual(self._listing('拼接'), ['拼接-20010101-000000.mp4'])
        with open(final, 'rb') as f:
            self.assertEqual(f.read(), b'movie')

    def test_a_failed_render_leaves_nothing_in_the_library(self):
        final = os.path.join(self.dirs[2], '拼接-20010101-000000.mp4')

        def half_done(part):
            with open(part, 'wb') as f:
                f.write(b'half')
            raise RuntimeError('ffmpeg montage failed')
        with self.assertRaises(RuntimeError):
            self.wa._library_render(final, half_done)
        self.assertEqual(self._listing('拼接'), [])                 # 没有半截的正式文件，也没有临时文件

    def test_an_empty_output_is_not_renamed(self):
        """渲染没报错却没产出东西（或产出 0 字节）：不能给用户一个空的成片"""
        for label, how in (('没产出文件', lambda part: None), ('产出 0 字节', lambda part: _write(part, b''))):
            with self.subTest(how=label):
                with self.assertRaises(RuntimeError):
                    self.wa._library_render(os.path.join(self.dirs[2], '拼接-x.mp4'), how)
                self.assertEqual(self._listing('拼接'), [])

    def test_the_temporary_name_is_hidden_from_the_library_index(self):
        """渲染进行中，素材库页面上不该出现一个打不开的卡片：临时名以 .part 结尾，local_files() 不收"""
        part = os.path.join(self.dirs[1], '自动剪辑-20010101-000000.mp4' + self.wa.RENDER_PART)
        with open(part, 'wb') as f:
            f.write(b'growing')
        self.assertTrue(part.endswith('.part'))
        self.assertEqual([k for k in self.wa.local_files() if k.endswith('.part')], [])

    def test_auto_cut_failure_leaves_no_broken_file(self):
        wa = self.wa
        plan = [{'kind': 'video', 'src': 'a.mp4', 'start': 0, 'dur': 5}]

        def explode(plan, music, part):
            with open(part, 'wb') as f:
                f.write(b'half')
            raise RuntimeError('ffmpeg montage failed')
        with _Patch(wa, _video_highlight_segments=lambda rel, d, i: plan, _plan_montage=lambda *a: plan, _render_montage=explode):
            wa._autocut_worker(['a.mp4'], [], 30, '', lang='en')
        self.assertEqual(self._listing('自动剪辑'), [])
        self.assertEqual(wa.EDIT['error'][:20], 'ffmpeg montage failed'[:20])

    def test_auto_cut_success_names_the_file_in_the_ui_language(self):
        wa = self.wa
        plan = [{'kind': 'video', 'src': 'a.mp4', 'start': 0, 'dur': 5}]
        with _Patch(wa, _video_highlight_segments=lambda rel, d, i: plan, _plan_montage=lambda *a: plan,
                    _render_montage=lambda p, m, part: _write(part, b'movie')):
            wa._autocut_worker(['a.mp4'], [], 30, '', lang='en')
        names = self._listing('自动剪辑')
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith('Auto-Edit-') and names[0].endswith('.mp4'), names)
        self.assertEqual(wa.EDIT['output'], '自动剪辑/' + names[0])
        self.assertEqual(wa.ST['lib_rev'], 1)                 # 素材库里多了成片：通知页面重新扫描

    def test_concat_engine_failure_then_ffmpeg_failure_leaves_no_broken_file(self):
        wa = self.wa

        def broken_engine(binary, work, parts, out_path, video=None):
            _write(out_path, b'half')                              # 引擎渲染到一半出错
            raise RuntimeError('concat export failed')
        engine = wa._concat_engine_binary()
        calls = []

        def run(args, t=30):
            calls.append(list(args))
            if args[0] == 'ffprobe':
                return types.SimpleNamespace(returncode=0, stdout=json.dumps(
                    {'streams': [{'width': 1920, 'height': 1080, 'r_frame_rate': '30/1'}], 'format': {'duration': 10}}))
            _write(args[-1], b'half')                               # ffmpeg 兜底也写了一半才失败
            return types.SimpleNamespace(returncode=1, stderr='boom')
        with _Patch(wa, _concat_engine_binary=lambda: '/x/concat', run_concat_job=broken_engine, run=run):
            wa._concat_worker(['a.mp4'], [])
        self.assertEqual(self._listing('拼接'), [])
        self.assertEqual(wa.CCTASK['error'], 'mux_failed')
        self.assertTrue(calls[-1][-3:-1] == ['-f', 'mp4'])         # 临时名没有 .mp4 后缀：容器格式要写明
        self.assertTrue(calls[-1][-1].endswith(wa.RENDER_PART))
        def ok_run(args, t=30):
            _write(args[-1], b'movie')
            return types.SimpleNamespace(returncode=0)
        self.assertEqual(wa.ST['lib_rev'], 0)                 # 两条路都失败了：素材库没变，不通知
        with _Patch(wa, _concat_engine_binary=lambda: None, run=ok_run, _concat_probe=lambda p: (1920, 1080, 30, 10.0)):
            wa._concat_worker(['a.mp4'], [])
        names = self._listing('拼接')
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith('拼接-') and names[0].endswith('.mp4'), names)
        self.assertEqual(wa.CCTASK['engine'], 'FFmpeg')
        self.assertEqual(wa.ST['lib_rev'], 1)                 # 拼接成功：通知页面重新扫描

    def test_montage_command_states_the_container_format(self):
        wa = self.wa
        plan = [{'kind': 'video', 'src': 'a.mp4', 'start': 0, 'dur': 5}]
        calls = []

        def run(args, t=30):
            calls.append(list(args))
            if args[0] == 'ffprobe':
                return types.SimpleNamespace(returncode=0, stdout=json.dumps({'streams': [{'width': 1920, 'height': 1080}]}))
            _write(args[-1], b'movie')
            return types.SimpleNamespace(returncode=0, stderr='')
        out = os.path.join(self.dirs[1], 'x.mp4' + wa.RENDER_PART)
        with _Patch(wa, run=run, _has_audio=lambda p: False):
            wa._render_montage(plan, '', out)
        self.assertEqual(calls[-1][-3:], ['-f', 'mp4', out])

    def test_a_delivered_export_tells_the_open_page_to_rescan(self):
        """剪辑工作台导出完成：成片进了素材库，要通知已经打开着的页面重新扫描。
        以前不通知——导出完切到「本地已下载」，刚导出的成片不在列表里，要等下一次扫描才出现
        （2026-12-06 录介绍视频时从成片抽帧里看出来）"""
        wa = self.wa
        out = os.path.join(wa.EDITOR_ROOT, 'exports', 'edit-20261206-120000.mp4')
        os.makedirs(os.path.dirname(out), exist_ok=True)

        eng = types.SimpleNamespace(tool=lambda name, args=None, timeout=120: {'json': {'state': 'done', 'fraction': 1.0}})

        def start(e, name, args=None, timeout=120):
            _write(out, b'movie')                             # 引擎开始导出并写出了成片
            return {'json': {'job': 'j1'}}
        self.assertEqual(wa.ST['lib_rev'], 0)
        with _Patch(wa, _eng=start, _engine_error_tail=lambda: ''):
            wa._export_worker(eng, 'p', {}, out)
        self.assertEqual(wa.EXTASK['phase'], 'done', wa.EXTASK)
        names = [n for n in self._listing('剪辑') if n.startswith('剪辑-')]      # 成片文件名用的是入库时刻
        self.assertEqual(len(names), 1, names)
        with open(os.path.join(self.dirs[0], names[0]), 'rb') as f:
            self.assertEqual(f.read(), b'movie')
        self.assertEqual(os.listdir(os.path.dirname(out)), [])                  # exports/ 里的源文件已经搬走
        self.assertEqual(wa.ST['lib_rev'], 1)
        for holder, key, value in ((wa.SETTINGS, 'web_password', wa.hash_password('test-pass')), (wa.ST, 'privacy_version', wa.PRIVACY_VERSION)):
            old = holder.get(key); holder[key] = value; self.addCleanup(holder.__setitem__, key, old)
        with wa.app.test_client() as c:                       # 页面轮询的状态接口里带着这个数字
            self.assertEqual(c.post('/api/auth/login', json={'password': 'test-pass'}).status_code, 200)
            self.assertEqual(c.get('/api/state').get_json()['lib_rev'], 1)

    def test_temp_files_left_by_interrupted_renders_are_removed_at_startup(self):
        """应用被停掉时渲染到一半的临时文件：下次启动清掉。别的工具留下的 .part 不动（不一定是我们的）"""
        left = {'剪辑': ['a.mp4.luna.part', '成片.mp4'], '自动剪辑': ['b.mp4.luna.part'], '拼接': ['c.mp4.luna.part', 'd.mp4.part', 'e.mp4']}
        for folder, names in left.items():
            os.makedirs(os.path.join(self.wa.DLDIR, folder), exist_ok=True)
            for n in names:
                with open(os.path.join(self.wa.DLDIR, folder, n), 'wb') as f:
                    f.write(b'x')
        self.wa._render_parts_cleanup(self.wa._render_part_names())
        self.assertEqual(self._listing('剪辑'), ['成片.mp4'])
        self.assertEqual(self._listing('自动剪辑'), [])
        self.assertEqual(self._listing('拼接'), ['d.mp4.part', 'e.mp4'])
        self.assertEqual(self.wa.ST['log'][-1], '已清理上次没渲染完的成片临时文件 3 个')
        self.wa._render_parts_cleanup(self.wa._render_part_names())   # 没有可清理的不记日志


class VideoThumbTests(unittest.TestCase):

    def test_thumbnail_decodes_only_a_keyframe(self):
        """卡片缩略图是一条一条排着生成的：4K60 素材解到第 1 秒那一帧要 3 秒，只解关键帧 0.3 秒"""
        wa = _load_web_app()
        calls = []

        def run(args, t=30):
            calls.append(list(args))
            if '-ss' not in args:                       # 第一次（带定位）失败 → 不带定位再试
                with open(args[-1], 'wb') as f:
                    f.write(b'jpg')
                return types.SimpleNamespace(returncode=0, stdout='')
            return types.SimpleNamespace(returncode=1, stdout='')
        out = os.path.join(wa.STATE_DIR, 'thumb-test.jpg')
        self.addCleanup(lambda: os.path.exists(out) and os.remove(out))
        with _Patch(wa, run=run):
            wa.extract_thumb('/downloads/a.mp4', out)
        self.assertEqual(len(calls), 2)
        for cmd in calls:
            self.assertEqual(cmd[cmd.index('-skip_frame') + 1], 'nokey')
            self.assertLess(cmd.index('-skip_frame'), cmd.index('-i'))       # 解码器选项要放在 -i 前面
            self.assertIn('-threads', cmd)
        self.assertEqual(calls[0][2:4], ['-ss', '1'])          # ['ffmpeg', '-y', '-ss', '1', …]
        self.assertNotIn('-ss', calls[1])
        self.assertTrue(os.path.isfile(out))

    def test_camera_stream_thumbnail_keeps_its_user_agent(self):
        wa = _load_web_app()
        calls = []

        def run(args, t=30):
            calls.append(list(args))
            with open(args[-1], 'wb') as f:
                f.write(b'jpg')
            return types.SimpleNamespace(returncode=0, stdout='')
        out = os.path.join(wa.STATE_DIR, 'thumb-stream.jpg')
        self.addCleanup(lambda: os.path.exists(out) and os.remove(out))
        with _Patch(wa, run=run):
            wa.extract_thumb('http://192.168.42.1/DCIM/VID_1.mp4', out, stream=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][calls[0].index('-user_agent') + 1], 'LunaDL/0.1')
        self.assertIn('nokey', calls[0])


class MotionProfileTests(unittest.TestCase):

    def setUp(self):
        self.wa = _load_web_app()
        self.calls = []
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))

    def _profile(self, keyframes, per_second=None, dur=72.0, shape=(60.0, 3840, 2160), decode_seconds=None):
        def seconds(src):
            return (dur * shape[0] * shape[1] * shape[2] / 1e6 / self.wa.MOTION_DECODE_MPX_PER_SEC
                    if decode_seconds is None else decode_seconds)
        with _Patch(self.wa, run=_fake_run(self.calls, keyframes=keyframes, per_second=per_second or list(range(int(dur)))),
                    _video_duration=lambda p: dur,
                    _video_shape=lambda p: shape, _motion_decode_seconds=seconds):
            return self.wa._motion_profile('v.mp4', self.tmp, 'x')

    def test_heavy_video_is_sampled_from_keyframes_only(self):
        """整段解码估算超过预算：读一遍文件只解关键帧，分数摊回每秒一格"""
        scores, cuts = self._profile(list(range(36)), dur=72.0, shape=(60.0, 3840, 2160))
        kf = [c for c in self.calls if '-skip_frame' in c]
        self.assertEqual(len(kf), 1)
        self.assertIn('vfr', kf[0])
        self.assertEqual([c for c in self.calls if any('fps=1,scale=256:-2' in a for a in c)], [])
        self.assertEqual(len(scores), 70)                   # 36 个关键帧 → 35 个分数 × 2 秒
        self.assertEqual(cuts, [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'fx')))

    def test_cheap_video_keeps_one_frame_per_second(self):
        scores, cuts = self._profile([90], [20, 24, 28, 32, 36], dur=5.0, shape=(30.0, 640, 360), decode_seconds=0.5)
        self.assertEqual(len(scores), 4)
        full = [c for c in self.calls if any(a == 'fps=1,scale=256:-2' for a in c)]
        self.assertEqual(len(full), 1)
        self.assertEqual([c for c in self.calls if '-skip_frame' in c], [])

    def test_few_keyframes_fall_back_to_one_pass(self):
        """整段只有两三个关键帧的片子取不出足够的画面：照旧整段解码"""
        scores, cuts = self._profile([20, 40, 60], dur=72.0, shape=(60.0, 3840, 2160))
        self.assertEqual(len([c for c in self.calls if '-skip_frame' in c]), 1)
        self.assertEqual(len([c for c in self.calls if any(a == 'fps=1,scale=256:-2' for a in c)]), 1)
        self.assertEqual(len(scores), 71)

    def test_decode_estimate_decides_which_way(self):
        wa = self.wa
        with _Patch(wa, _video_duration=lambda p: 72.0, _video_shape=lambda p: (60.0, 3840, 2160)):
            self.assertAlmostEqual(wa._motion_decode_seconds('v'), 72 * 60 * 3840 * 2160 / 1e6 / wa.MOTION_DECODE_MPX_PER_SEC)
            with _Patch(wa, _video_duration=lambda p: None):
                self.assertEqual(wa._motion_decode_seconds('v'), 0)
            with _Patch(wa, _video_shape=lambda p: None):
                self.assertEqual(wa._motion_decode_seconds('v'), 0)      # 估不出来：按不贵处理

    def test_cut_threshold_grows_with_the_sampling_gap(self):
        """两张画面隔 2 秒比隔 1 秒差得多：同样的走动，不能因为换了采样就被当成切镜"""
        def strip(level, hold=4):                      # 36 个关键帧覆盖 72 秒（隔 2 秒），中间跳到另一个亮度
            return [100] * 20 + [level] * hold + [100] * 12
        _, cuts_far = self._profile(strip(148), dur=72.0, shape=(60.0, 3840, 2160))          # 关键帧，差 48
        self.assertEqual(cuts_far, [])
        _, cuts_near = self._profile([90], [100, 100, 148, 100, 100], dur=5.0, shape=(30.0, 640, 360),
                                     decode_seconds=0.5)                                     # 每秒一帧，差 48
        self.assertEqual(cuts_near, [2, 3])                  # 一帧闪变的进出各算一次（原有行为）
        _, cuts_real = self._profile(strip(170), dur=72.0, shape=(60.0, 3840, 2160))         # 差 70：真切镜
        self.assertEqual(cuts_real, [40, 48])                # 摊回每秒一格：第 20、24 个分数各落在第 40、48 秒

    def test_video_shape_reads_fields_by_name(self):
        wa = self.wa
        for rate, want in (('65576250/1094093', 65576250 / 1094093), ('30/1', 30.0), ('0/0', 0.0), ('25', 25.0)):
            def run(args, t=30, _rate=rate):
                return types.SimpleNamespace(returncode=0, stdout=json.dumps({'streams': [
                    {'width': 3840, 'height': 2160, 'avg_frame_rate': _rate}]}))
            with _Patch(wa, run=run):
                shape = wa._video_shape('v.mp4')
            self.assertAlmostEqual(shape[0], want, places=5)
            self.assertEqual(shape[1:], (3840, 2160))
        with _Patch(wa, run=lambda a, t=30: types.SimpleNamespace(returncode=1, stdout='not json')):
            self.assertIsNone(wa._video_shape('v.mp4'))


class SemanticWorkerTests(unittest.TestCase):

    def test_worker_survives_a_failing_index_write(self):
        """索引文件写不进去（磁盘满、文件损坏）不能让索引线程退出：下一条还要接着做"""
        wa = _load_web_app()
        done = threading.Event()
        state = {'writes': 0}

        def save(idx):
            state['writes'] += 1
            if state['writes'] == 1:
                raise OSError('disk full')
            if 'b.jpg' in idx:
                done.set()
        t = threading.Thread(target=wa._sem_worker, daemon=True)
        with _Patch(wa, _sem_caption_for=lambda rel: 'a caption', _sem_embed=lambda caps: [[0.1, 0.2]],
                    _sem_load_index=lambda: {}, _sem_save_index=save, _save_sem_state=lambda: None,
                    SEM_STATE={'queue': [{'path': 'a.jpg'}, {'path': 'b.jpg'}], 'failed': {}, 'running': True}):
            with wa.lk:
                saved_privacy = wa.ST['privacy_version']
                wa.ST['privacy_version'] = wa.PRIVACY_VERSION
            try:
                t.start()
                self.assertTrue(done.wait(20), 'b.jpg 没被索引：线程在写 a.jpg 的索引失败后退出了')
                self.assertEqual(wa.SEM_STATE['failed'], {'a.jpg': 1})
            finally:
                with wa.lk:
                    wa.ST['privacy_version'] = saved_privacy
        t.join(3)


if __name__ == '__main__':
    unittest.main()
