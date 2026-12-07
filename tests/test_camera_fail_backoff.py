"""相机「端口通、但列文件失败」时的退避与日志节流（2026-12-07）。

从巡检截图里看到的：测试实例把网关地址当相机（80 端口通、列文件必然失败）并开着自动同步，日志面板里全是同样三行——
    检测到 Luna 已连接，开始自动同步检查 / 列文件失败: [Errno 61] Connection refused / 自动同步未开始: 扫描相机文件失败
后台探测每 12 秒一圈：端口通就判「已连接」→ 触发自动检查 → 列文件失败 → 判「未连接」→ 下一圈又「已连接」……
十来分钟就把 150 条的日志面板刷满，顶栏的相机状态也每 12 秒闪一下。相机出错、或相机 IP 被别的设备占着时，用户看到的就是这样。

这里用假时钟把后台探测一步一步推进（每步 12 秒），触发的自动检查在当前线程里立即执行。
LUNA_TEST_APP：换一份 app 目录来跑（做反向对照用：拿去掉修复的版本跑，测试必须失败）。
"""
import os
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_background_workers import _Patch, _load_web_app   # noqa: E402

REASON_FIRST = '检测到 Luna 已连接，开始自动同步检查'
REASON_RETRY = '检测到 Luna 有响应，重试自动同步检查'
STEP = 12                      # keeper() 每圈 sleep 的秒数


class _Stop(BaseException):
    """让 keeper() 跑完一圈就从循环里出来（它是 except Exception，所以得是 BaseException）"""


class _Clock:
    """time 的替身：time() 由测试推进；sleep() 推进时钟并结束这一圈"""

    def __init__(self, start=1000000.0):
        self.t = start

    def time(self):
        return self.t

    def sleep(self, secs):
        self.t += secs
        raise _Stop()

    def __getattr__(self, name):
        return getattr(time, name)


class _InlineThreads:
    """threading 的替身：Thread(...).start() 不另起线程，直接在当前线程里跑 target"""

    def __init__(self, app):
        self.started = 0
        self.app = app
        self.connected_when_triggered = []      # 每次触发自动检查的那一刻，界面上的「已连接」是什么

    def __getattr__(self, name):
        return getattr(threading, name)

    def Thread(self, target=None, kwargs=None, **_):
        started = self

        class _T:
            def start(self):
                started.started += 1
                started.connected_when_triggered.append(bool(started.app.ST['connected']))
                target(**(kwargs or {}))
        return _T()


class _HeldLock:
    """一把「已经被别人拿着」的锁：acquire(blocking=False) 永远失败"""

    def acquire(self, blocking=False):
        return False

    def release(self):
        pass


class _WarnLog:
    """log 的替身：warning 收集起来（keeper 会把每一圈里的异常吞掉、只记一条 warning），其余照旧"""

    def __init__(self, real, sink):
        self._real, self._sink = real, sink

    def warning(self, message, *args, **kwargs):
        self._sink.append(message)

    def __getattr__(self, name):
        return getattr(self._real, name)


class CameraFailBackoffTests(unittest.TestCase):

    def setUp(self):
        self.wa = _load_web_app()
        self.clock = _Clock()
        self.threads = None                  # 在 setUp 里等应用模块加载好再建
        self.reachable = True
        self.lists = 0
        self.listing_fails = True

        def list_files():
            self.lists += 1
            if self.listing_fails:
                raise OSError('[Errno 61] Connection refused')
            return []
        self.client = types.SimpleNamespace(connect=lambda: None, list_files=list_files)
        with self.wa.lk:
            self.wa.ST['privacy_version'] = self.wa.PRIVACY_VERSION
            self.wa.ST['auto_sync'] = True
            self.wa.ST['connected'] = False
            self.saved_log = list(self.wa.ST['log'])
            self.wa.ST['log'] = []
        self.wa.cam_fail_clear()
        self.threads = _InlineThreads(self.wa)
        self.warnings = []
        self.enter(_Patch(self.wa, time=self.clock, threading=self.threads, CAMERA_CLIENT=self.client, log=_WarnLog(self.wa.log, self.warnings),
                          wifi_on_target=lambda: True, cam_on=lambda: self.reachable,
                          load_wifi_state=lambda: None, refresh_wifi_backend=lambda **kw: None, current_ssid=lambda: 'Luna'))

    def enter(self, patcher):
        patcher.__enter__()
        self.addCleanup(patcher.__exit__, None, None, None)

    def tearDown(self):
        try:
            with self.wa.lk:
                self.wa.ST['log'] = self.saved_log
                self.wa.ST['auto_sync'] = False
            self.wa.cam_fail_clear()
        finally:
            self.assertEqual(self.warnings, [], '后台探测那一圈里有异常被吞掉了（keeper 只记一条 warning）：%s' % self.warnings)

    def tick(self, n=1):
        """后台探测跑 n 圈（每圈 12 秒）"""
        for _ in range(n):
            with self.assertRaises(_Stop):
                self.wa.keeper()

    def log(self):
        with self.wa.lk:
            return list(self.wa.ST['log'])

    def connected(self):
        with self.wa.lk:
            return self.wa.ST['connected']

    # ---------- 正常的相机：一切照旧 ----------

    def test_a_healthy_camera_is_checked_once_and_never_backs_off(self):
        self.listing_fails = False
        self.tick(5)
        self.assertEqual(self.threads.started, 1, '探测到相机时触发一次自动检查，之后不重复触发')
        self.assertTrue(self.connected())
        self.assertEqual(self.lists, 1)
        self.assertFalse(self.wa.cam_fail_active())
        self.assertIn(REASON_FIRST, self.log())
        self.assertNotIn(REASON_RETRY, self.log())

    def test_auto_sync_off_means_no_check_and_no_log(self):
        self.listing_fails = False
        with self.wa.lk:
            self.wa.ST['auto_sync'] = False
        self.tick(3)
        self.assertEqual((self.threads.started, self.lists, self.log()), (0, 0, []))

    def test_with_auto_sync_off_a_camera_that_only_answers_the_port_still_shows_as_connected(self):
        with self.wa.lk:
            self.wa.ST['auto_sync'] = False
        self.assertFalse(self.wa.refresh())               # 用户点过一次扫描：列不出文件
        self.assertTrue(self.wa.cam_fail_active())
        self.tick(5)
        self.assertTrue(self.connected(), '没开自动同步就没有那个循环：端口通照旧算「已连接」（和以前一样）')
        self.assertEqual((self.threads.started, self.lists), (0, 1), '也没有谁去反复列文件')

    # ---------- 端口通、列文件失败 ----------

    def test_backoff_starts_at_30s_doubles_and_caps_at_10min(self):
        waits = []
        for _ in range(8):
            self.wa.cam_fail_note()
            waits.append(int(self.wa.CAM_FAIL['next_at'] - self.clock.t))      # 距现在多久再试（累计）
        self.assertEqual(waits, [30, 60, 120, 240, 480, 600, 600, 600])      # 每次失败后从当时起算

    def test_a_failing_camera_is_retried_on_the_backoff_schedule_not_every_12s(self):
        self.tick(300)                                   # 一小时
        self.assertEqual(self.lists, 10, '第一次 + 30/60/120/240/480/600/600/600 秒后的重试')   # 修复前：300 次
        self.assertTrue(self.wa.cam_fail_active())

    def test_the_same_failure_is_logged_at_most_once_every_half_hour(self):
        self.tick(300)                                   # 一小时 = 10 次尝试；修复前：900 行
        log = self.log()
        listed = [m for m in log if m.startswith('列文件失败:')]
        self.assertEqual(len(listed), 2, '一小时里记两轮：开头一轮，30 分钟后的第一次重试再一轮（之后 30 分钟内不再记）：%s' % log)
        self.assertEqual(len(log), 6, '每一轮都是「触发 / 列文件失败 / 未开始」三行在一起：%s' % log)
        self.assertEqual(log[:3], [REASON_FIRST, '列文件失败:[Errno 61] Connection refused', '自动同步未开始: 扫描相机文件失败'], log)
        self.assertEqual(log[3], REASON_RETRY, log)
        self.assertEqual(log.count(REASON_FIRST), 1)

    def test_the_camera_is_not_shown_as_connected_while_the_listing_keeps_failing(self):
        self.tick(60)                                    # 12 分钟
        self.assertFalse(self.connected(), '退避期间端口通也不算「已连接」')
        # 修复前：每一圈先判「已连接」、触发检查，列文件失败后才改回「未连接」——状态灯每 12 秒闪一下。
        # 所以要看的是「触发检查的那一刻」界面上的状态，而不是一圈跑完之后的
        self.assertTrue(self.threads.started >= 2)
        seen = self.threads.connected_when_triggered
        self.assertEqual(seen[0], True, '第一次：相机刚出现，先当作连上并检查（这时还不知道列文件会失败）')
        self.assertFalse(any(seen[1:]), '之后的每一次重试，触发时界面都不该是「已连接」：%s' % seen)

    def test_a_manual_scan_still_logs_every_failure(self):
        self.tick(20)
        before = len([m for m in self.log() if m.startswith('列文件失败:')])
        self.assertFalse(self.wa.refresh())
        self.assertFalse(self.wa.refresh())
        after = len([m for m in self.log() if m.startswith('列文件失败:')])
        self.assertEqual(after - before, 2, '用户自己点「扫描」：每次失败都要记，不走节流')

    def test_the_background_worker_waits_out_the_backoff_too(self):
        self.assertFalse(self.wa.refresh())
        lists = self.lists
        self.assertEqual(self.wa.auto_sync_once(), 0)
        self.assertEqual(self.lists, lists, '还在退避时间里：后台那一轮不重复去列文件')
        self.clock.t += 31
        self.assertEqual(self.wa.auto_sync_once(), 0)
        self.assertEqual(self.lists, lists + 1, '退避到了：照常重试')

    # ---------- 恢复 ----------

    def test_a_successful_scan_clears_the_backoff_and_the_camera_counts_as_connected_again(self):
        self.tick(60)
        self.assertTrue(self.wa.cam_fail_active())
        self.listing_fails = False
        started = self.threads.started
        self.assertTrue(self.wa.refresh())               # 用户点了扫描（或某次重试成功了）：成功本身就说明恢复
        self.assertFalse(self.wa.cam_fail_active())
        self.tick(3)
        self.assertTrue(self.connected(), '扫描成功后相机算「已连接」')
        self.assertEqual(self.threads.started, started, '扫描刚成功过，后台探测不再重复检查')

    def test_recovery_through_a_retry_takes_exactly_one_check(self):
        self.tick(30)                                    # 在退避里
        self.assertTrue(self.wa.cam_fail_active())
        self.listing_fails = False
        self.clock.t = self.wa.CAM_FAIL['next_at'] + 1   # 到下一次重试的时间
        started = self.threads.started
        lists = self.lists
        self.tick(4)
        self.assertEqual(self.lists, lists + 1)
        self.assertEqual(self.threads.started, started + 1, '重试一次成功，之后不重复触发')
        self.assertTrue(self.connected())
        self.assertFalse(self.wa.cam_fail_active())

    def test_a_new_failure_after_a_good_period_is_logged_at_once(self):
        self.listing_fails = False
        self.tick(2)
        self.listing_fails = True
        # 探测只看端口通不通，发现不了这种失败；是后台每一轮（每 30 秒）自己列文件时发现的
        self.assertEqual(self.wa.auto_sync_once(), 0)
        self.assertEqual(len([m for m in self.log() if m.startswith('列文件失败:')]), 1, '新的失败马上记一行')
        self.assertTrue(self.wa.cam_fail_active())
        self.assertFalse(self.connected())
        for _ in range(40):                               # 接着 28 分钟里：不再重复记
            self.clock.t += 30
            self.wa.auto_sync_once()
            self.tick(1)
        self.assertEqual(self.log(), [REASON_FIRST, '自动同步检查完成，没有新文件', self.log()[-1][:6] + '[Errno 61] Connection refused'], self.log())

    def test_the_camera_coming_back_after_being_gone_is_checked_right_away(self):
        self.tick(120)                                   # 退避已经到 10 分钟一档
        self.reachable = False                           # 相机关机 / 重启：端口不通
        self.tick(11)                                    # 132 秒 > CAM_FAIL_GONE_SECS
        self.assertFalse(self.wa.cam_fail_active(), '消失了一阵：退避清掉')
        self.reachable = True
        self.listing_fails = False
        lists = self.lists
        self.tick(1)
        self.assertEqual(self.lists, lists + 1, '相机一回来就检查，不用再等 10 分钟')
        self.assertTrue(self.connected())

    def test_a_brief_blip_does_not_reset_the_backoff(self):
        self.tick(120)
        self.reachable = False
        self.tick(3)                                     # 36 秒后又通了：只是抖了一下
        self.reachable = True
        self.assertTrue(self.wa.cam_fail_active(), '端口抖一下不重置退避（否则每抖一次就触发一轮）')

    def test_the_already_running_line_is_throttled_too(self):
        """退避到点时，后台那一轮和探测那一轮会同时触发，后者拿不到锁时记「自动同步已在运行」。
        实际日志里这一行 8 小时出现了 29 次（没走节流）；现在跟着同一套节流。"""
        self.tick(120)                                   # 在退避里；开头那一轮已经记过
        before = len(self.log())
        real_lock = self.wa.auto_sync_lk
        self.wa.auto_sync_lk = _HeldLock()               # 假装后台那一轮正拿着锁
        try:
            self.clock.t = self.wa.CAM_FAIL['next_at'] + 1
            self.tick(1)                                 # 到点了：探测这一路触发，但拿不到锁
        finally:
            self.wa.auto_sync_lk = real_lock
        self.assertEqual(self.log()[before:], [], '离上一轮记录还不到 30 分钟：触发那一行和「已在运行」都不记')

    def test_turning_auto_sync_back_on_clears_the_backoff(self):
        self.tick(120)                                   # 退避已经到 10 分钟一档
        self.assertGreaterEqual(self.wa.CAM_FAIL['n'], len(self.wa.CAM_FAIL_BACKOFF))
        lists = self.lists
        saved = self.wa.SETTINGS.get('web_password')
        self.wa.SETTINGS['web_password'] = self.wa.hash_password('test-pass')
        try:
            with self.wa.app.test_client() as c:
                self.assertEqual(c.post('/api/auth/login', json={'password': 'test-pass'}).status_code, 200)
                self.assertEqual(c.post('/api/auto-sync', json={'enabled': True}).status_code, 200)
        finally:
            if saved is None:
                self.wa.SETTINGS.pop('web_password', None)
            else:
                self.wa.SETTINGS['web_password'] = saved
        self.assertEqual(self.lists, lists + 1, '打开自动同步：不等旧退避，立刻检查一次')
        self.assertEqual((self.wa.CAM_FAIL['n'], int(self.wa.CAM_FAIL['next_at'] - self.clock.t)), (1, 30),
                         '相机还是列不出文件：从头开始一轮新的退避（30 秒），不是沿用原来的 10 分钟')
        self.assertEqual(self.log()[-4:], ['自动同步已开启', '自动同步已开启，开始检查', '列文件失败:[Errno 61] Connection refused',
                                          '自动同步未开始: 扫描相机文件失败'])


if __name__ == '__main__':
    unittest.main()
