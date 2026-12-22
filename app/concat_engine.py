# -*- coding: utf-8 -*-
"""Concat (jub0t/Concat) 无头引擎集成：通过官方 MCP 接口驱动剪辑与导出。

工作流（全部经官方 `concat --mcp headless` 的 JSON-RPC）：
  project_create → media_import(素材库文件) → clips_add_sequence(按序排布)
  → export_start/export_wait(导出成片)
掐头去尾不由 Concat 做（0.2.8 导出器不认 clip_trim，实测 3.02s 项目导出
3.53s 全长），由调用方先用 ffmpeg 精准预切，再把切好的片段喂进来。

沙箱：无头模式只写 CONCAT_MCP_ROOTS 列出的目录，项目/导出/素材都必须在其中。
"""
import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time

import font_catalog

log = logging.getLogger('luna.concat')

ENGINE_CANDIDATES = [
    '/Applications/Concat.app/Contents/MacOS/concat',   # macOS
    '/usr/bin/concat',                                   # Linux .deb/.rpm
    os.path.expanduser('~/Applications/Concat.app/Contents/MacOS/concat'),
]

class ConcatEngine:
    """一个 `concat --mcp headless` 进程，JSON-RPC over stdio。

    线程安全：所有请求在一把锁上串行——导出线程每秒轮询 export_status 的同时，
    界面线程还会发预览/编辑请求，两路并发读写同一根管道会让响应串号、大报文互相
    截断。stdout 由独立线程读进队列，call() 才能真的按 timeout 返回，而不是卡死
    在 readline 上把锁一直占着。
    """

    def __init__(self, binary, roots, stderr_path=None, nice=0):
        self.binary = binary
        self.roots = roots
        env = dict(os.environ)
        for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'):
            env.pop(k, None)
        env['CONCAT_MCP_ROOTS'] = roots
        # 引擎的 stderr 默认丢弃；给了路径就落盘（导出失败时唯一能看出原因的地方）
        self._stderr = None
        err = subprocess.DEVNULL
        if stderr_path:
            try:
                os.makedirs(os.path.dirname(stderr_path), exist_ok=True)
                self._stderr = open(stderr_path, 'ab')
                err = self._stderr
            except Exception:
                self._stderr = None
        cmd = [binary, '--mcp', 'headless']
        if nice and shutil.which('nice'):
            # nice(1) 直接 exec 成引擎进程，pid 不变。给预览引擎用：解码原片时它会把 CPU 吃满，
            # 不降优先级的话，同一颗 CPU 上的编辑命令会被拖慢
            cmd = ['nice', '-n', str(int(nice))] + cmd
        # 引擎只在启动时扫一遍字体：先把排在最前面的思源黑体简体中文字面备好（镜像构建时取过，这里是给热补丁升级
        # 上来的镜像补；取不出来不影响启动，只是字体缺的字借到的是日文写法）
        font_catalog.install_first()
        self.p = subprocess.Popen(cmd,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=err, env=env)
        self._lk = threading.Lock()
        self._q = queue.Queue()
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()
        self._id = 0
        self._send({'jsonrpc': '2.0', 'method': 'initialize', 'params': {
            'protocolVersion': '2025-06-18', 'capabilities': {},
            'clientInfo': {'name': 'luna-sync', 'version': '1.0'}}})
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def _pump(self):
        try:
            for raw in self.p.stdout:
                try:
                    self._q.put(raw.decode('utf-8', 'replace'))
                except Exception:
                    break
        finally:
            self._q.put(None)

    def _send(self, obj):
        self.p.stdin.write((json.dumps(obj) + '\n').encode('utf-8'))
        self.p.stdin.flush()

    def alive(self):
        return self.p.poll() is None

    # 慢调用记日志的门槛：等内部锁超过 1 秒，或引擎自己处理超过 8 秒
    SLOW_WAIT = 1.0
    SLOW_ENGINE = 8.0

    def call(self, method, params, timeout=120):
        entered = time.monotonic()
        with self._lk:
            locked = time.monotonic()
            if not self.alive():
                raise RuntimeError('concat engine exited')
            self._id += 1
            rid = self._id
            self._send({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise RuntimeError('concat mcp timeout: ' + method)
                try:
                    line = self._q.get(timeout=min(left, 0.5))
                except queue.Empty:
                    if not self.alive():
                        raise RuntimeError('concat engine stdout closed')
                    continue
                if line is None:
                    raise RuntimeError('concat engine stdout closed')
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get('id') != rid:
                    # 事件通知，或上一轮超时后迟到的响应：都不是这一问的答案
                    continue
                if 'error' in msg:
                    raise RuntimeError('concat mcp: ' + json.dumps(msg['error'])[:200])
                res = msg.get('result') or {}
                texts = [c.get('text', '') for c in res.get('content', [])
                         if c.get('type') == 'text']
                text = '\n'.join(texts)
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                # isError：引擎拒绝了一条命令，text 是它给窗口看的那句话
                self._log_if_slow(method, params, locked - entered, time.monotonic() - locked)
                return {'text': text, 'json': parsed, 'isError': bool(res.get('isError'))}

    def _log_if_slow(self, method, params, waited, engine_s):
        """慢调用留一条日志：等内部锁的时间（排在别的调用后面）和引擎自身的耗时分开记。

        2026-12-01 真机上打开一个 25 片段的工程用过一次 51 秒，之后同一个容器里再也复现不了；
        当时没有任何计时，分不清是排队还是引擎慢。渲染原片的预览帧本来就可能超过门槛，属正常。
        """
        try:
            if waited < self.SLOW_WAIT and engine_s < self.SLOW_ENGINE:
                return
            name = params.get('name') if isinstance(params, dict) else None
            log.warning('concat slow call: %s%s engine %.1fs, waited %.1fs for the pipe lock'
                        % (method, (' ' + str(name)) if name else '', engine_s, waited))
        except Exception:
            pass

    def tool(self, name, arguments, timeout=300):
        return self.call('tools/call', {'name': name, 'arguments': arguments}, timeout)

    def close(self):
        try:
            self.p.stdin.close()
            self.p.terminate()
            self.p.wait(timeout=10)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass
        finally:
            if self._stderr is not None:
                try:
                    self._stderr.close()
                except Exception:
                    pass
                self._stderr = None

def _elf_machine(path):
    """读 ELF 头 e_machine；非 ELF（脚本/文本）返回 None。0x3E=x86_64，0xB7=AArch64。"""
    try:
        with open(path, 'rb') as f:
            head = f.read(20)
        if head[:4] != b'\x7fELF' or len(head) < 20:
            return None
        import struct
        return struct.unpack_from('<H', head, 18)[0]
    except Exception:
        return None


def _host_elf_machine():
    import platform
    return {'x86_64': 62, 'amd64': 62, 'aarch64': 183, 'arm64': 183}.get(platform.machine().lower())


def detect_engine(explicit=None):
    host_mach = _host_elf_machine()
    for cand in ([explicit] if explicit else []) + ENGINE_CANDIDATES:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            # 架构守卫：错架构的引擎二进制 spawn 即死（Exec format error），
            # 会让拼接误入兜底、编辑会话报含糊错误——直接跳过给出干净失败。
            mach = _elf_machine(cand)
            if mach is not None and host_mach is not None and mach != host_mach:
                log.warning('concat engine arch mismatch, skipped: %s' % cand)
                continue
            return cand
    which = shutil.which('concat')
    return which

def _adapt_video(eng, video):
    """按引擎版本适配画幅参数：0.2.8={w,h,fps}；≥0.2.9={w,h,rateNum,rateDen}。"""
    if not video:
        return None
    try:
        ver = (eng.tool('concat_version', {}, 30)['json'] or {}).get('concat', '')
    except Exception:
        ver = ''
    # '0.2.9' → (0,2,9)：注意 9 在 patch 位（.split('.')[1] 是 minor=2，别用错）
    try:
        ver_t = tuple(int(x) for x in ver.split('.') if x.isdigit())
    except ValueError:
        ver_t = ()
    shape = dict(video)
    fps = shape.pop('fps', None)
    if ver_t and ver_t >= (0, 2, 9):
        shape.setdefault('rateNum', max(1, round((fps or 30) * 1000)))
        shape.setdefault('rateDen', 1000)
    elif fps is not None:
        shape['fps'] = fps
    return shape

def run_concat_job(binary, work_root, media_files, out_path, progress=None, video=None):
    """把（已按有效区间预切好的）片段序列交给 Concat 引擎拼接导出。

    media_files: 有序绝对路径列表；out_path: 成片输出绝对路径。
    返回导出文件路径。progress(done,total) 可选回调。
    video 可选画幅（width/height/fps）；版本 schema 不同由 _adapt_video
    自动适配（0.2.8 认 fps，0.2.9 认 rateNum/rateDen）。
    """
    projects = os.path.join(work_root, 'projects')
    exports = os.path.join(work_root, 'exports')
    for d in (projects, exports):
        os.makedirs(d, exist_ok=True)
    roots = ':'.join({os.path.dirname(os.path.commonprefix([os.path.dirname(f) + os.sep
                                                            for f in media_files]) or work_root)
                      for f in media_files} | {work_root})
    # 素材可能分处不同子目录——统一把公共库根与工作根都放进沙箱
    roots = ':'.join(sorted({work_root} | {os.path.dirname(f) for f in media_files} |
                            {os.path.dirname(os.path.dirname(media_files[0]))}))
    eng = ConcatEngine(binary, roots)
    try:
        name = 'luna-%d' % int(time.time() * 1000 % 100000000)
        create_args = {'location': projects, 'name': name}
        vshape = _adapt_video(eng, video)
        if vshape:
            create_args['video'] = vshape
        r = eng.tool('project_create', create_args, 60)
        proj = os.path.join(projects, name)
        # 0.2.9 create 即 open；老版/异常路径兜底显式 open（已开则幂等返回）
        try:
            eng.tool('project_open', {'path': proj}, 60)
        except Exception:
            pass
        ids = []
        for f in media_files:
            r = eng.tool('media_import', {'path': proj, 'file': f}, 300)
            cid = (r['json'] or {}).get('createdId')
            if not cid:
                raise RuntimeError('concat media_import failed: ' + os.path.basename(f))
            ids.append(cid)
            if progress:
                progress(min(ids.index(cid) + 1, len(ids)), len(ids))
        eng.tool('clips_add_sequence', {'path': proj, 'mediaIds': ids, 'start': 0}, 300)
        if progress:
            progress(len(ids), len(ids))
        engine_out = os.path.join(exports, 'luna-concat.mp4')
        r = eng.tool('export_start', {'path': proj, 'output': engine_out,
                                      'codec': 'h264'}, 60)
        job = (r['json'] or {}).get('job')
        if not job:
            raise RuntimeError('concat export_start failed: ' + (r['text'] or '')[:120])
        st = {}
        for _ in range(120):
            st = eng.tool('export_wait', {'job': job, 'timeoutSeconds': 30}, 90)['json'] or {}
            if st.get('state') in ('done', 'failed', 'cancelled'):
                break
            time.sleep(1)
        if st.get('state') != 'done' or not os.path.isfile(engine_out) or os.path.getsize(engine_out) == 0:
            raise RuntimeError('concat export failed: ' + json.dumps(st)[:200])
        if os.path.exists(out_path):
            os.remove(out_path)
        shutil.move(engine_out, out_path)
        try:
            eng.tool('project_close', {'path': proj, 'save': False}, 60)
        except Exception:
            pass
        return out_path
    finally:
        eng.close()
