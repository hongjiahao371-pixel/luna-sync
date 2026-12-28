"""在新建的离线容器中，通过工作台接口验证真实的 Concat 引擎。运行命令见 README。"""
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from PIL import Image


def check_mali_export(log_path, offset):
    """只检查本次导出追加的日志，不能让前一次的 GPU 记录掩盖软件回退。"""
    with log_path.open('rb') as stream:
        stream.seek(offset)
        lines = stream.read().decode(errors='replace').splitlines()
    draws = [line for line in lines if 'export: drawing on' in line]
    if not draws or not all('Mali-G610 (IntegratedGpu, Vulkan)' in line for line in draws):
        raise RuntimeError(f'未确认本次导出使用 Mali-G610，请保留原配置。{draws}')
    for line in lines:
        if 'export: drawing on' in line or 'export: encoding with' in line:
            print(line)


def smoke(root):
    config = root / 'config.json'
    config.write_text(json.dumps({'camera_host': '192.0.2.1', 'wifi_backend': 'none',
                                  'download_dir': str(root / 'media'), 'state_dir': str(root / 'state')}))
    os.environ.update(HOME=str(root), LUNA_CONFIG=str(config))
    import web_app

    client = web_app.app.test_client()
    require_mali = os.environ.get('LUNA_REQUIRE_MALI') == '1'
    # NAS 第一次从机械盘加载 FFmpeg 动态库时可能超过半分钟。
    media_timeout = 120 if require_mali else 30

    def api(path, data=None):
        response = client.get(path) if data is None else client.post(path, json=data)
        result = response.get_json()
        if response.status_code != 200 or not result or result.get('ok') is False:
            raise RuntimeError(f'{path} HTTP {response.status_code}: {response.data[:500]!r}')
        return result

    def export():
        if require_mali:
            log_path = Path(web_app.EDITOR_ROOT, 'engine.log')
            offset = log_path.stat().st_size if log_path.exists() else 0
        api('/api/editor/export', {'codec': 'h264', 'height': 240})
        deadline = time.monotonic() + 120
        while (status := api('/api/editor/export/status'))['running']:
            if time.monotonic() > deadline:
                raise TimeoutError(status)
            time.sleep(0.5)
        assert status['phase'] == 'done', status
        if require_mali:
            check_mali_export(log_path, offset)
        return Path(web_app.DLDIR) / status['output']

    password = secrets.token_hex(16)
    api('/api/privacy', {'accepted': True})
    api('/api/auth/setup', {'password': password, 'confirm': password})
    engine = api('/api/concat/engine')
    assert engine['available'], engine
    try:
        project = api('/api/editor/session', {'action': 'new', 'name': 'smoke'})
        assert project['timelineId'], project
        fonts = api('/api/editor/fonts')
        names = {f['family'] for f in fonts['families']}
        assert fonts['ready'] and {'Hanken Grotesk', 'LXGW WenKai', 'Noto Sans CJK SC'} <= names, names
        print(f'{len(names)} font families, default: {fonts["default"]}')

        def preview():
            response = client.get('/api/editor/preview?time=0.2')
            assert response.status_code == 200, response.data[:500]
            with Image.open(io.BytesIO(response.data)) as image:
                gray = image.convert('L')
            low, high = gray.getextrema()
            assert high - low > 128, 'empty title preview'
            return gray.tobytes()

        title = {'content': '剪辑测试', 'fontFamily': 'Noto Sans CJK SC', 'fontSize': 0.1, 'color': '#ffffff'}
        view = api('/api/editor/cmd', {'op': 'addTextClip', 'start': 0, 'duration': 0.5,
                                        'above': True, 'style': title})
        clip = view['clips'][0]
        assert clip['text']['fontFamily'] == title['fontFamily'], clip
        before = preview()
        # 和界面「应用排版」一样，只改字体。确认文字保留、引擎实际画出的字形也有变化。
        changed = api('/api/editor/cmd', {'op': 'updateClip', 'clipId': clip['id'],
                                           'patch': {'text': {'fontFamily': 'LXGW WenKai'}}})
        text = changed['clips'][0]['text']
        assert text['content'] == title['content'] and text['fontFamily'] == 'LXGW WenKai', text
        after = preview()
        assert before != after, 'font change had no effect on the rendered frame'
        print('Noto Sans CJK SC and LXGW WenKai produced different title previews')

        output = export()
        codec = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                         '-show_entries', 'stream=codec_name', '-of', 'csv=p=0',
                                         str(output)], text=True, timeout=media_timeout).strip()
        assert codec == 'h264', codec
        frame = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(output), '-frames:v', '1',
                                         '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], timeout=media_timeout)
        assert frame and max(frame) - min(frame) > 128, 'empty exported title'
        print(f'Preview and H.264 export OK ({output.stat().st_size} bytes)')
        # 音轨多出 32、54 和 11 ms。前两段须收短到最后一个画面，最后一段保留原时长。
        api('/api/editor/session', {'action': 'new', 'name': 'timing'})
        media = []
        for color, duration in [('white', 2.032), ('yellow', 2.054), ('cyan', 2.011)]:
            path = Path(web_app.DLDIR) / f'{color}.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color={color}:s=320x180:r=30:d=2',
                            '-f', 'lavfi', '-i', f'anullsrc=r=48000:cl=mono:d={duration}',
                            '-c:v', 'libx264', '-c:a', 'aac', str(path)], check=True, timeout=media_timeout)
            media.append(path.name)
        view = api('/api/editor/cmd', {'op': 'importClips', 'paths': media})
        spans = [c['duration'] for c in view['clips'] if c['kind'] == 'video']
        assert len(spans) == 3 and spans[:2] == [2, 2] and 2 < spans[2] < 2 + 1/60, spans
        # 每帧缩成一个平均色块，检查切点两侧和片尾，黑帧、错帧都会使测试失败。
        pixels = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(export()),
                                          '-vf', 'scale=1:1:flags=area', '-pix_fmt', 'rgb24',
                                          '-f', 'rawvideo', '-'], timeout=max(60, media_timeout))
        frames = list(zip(pixels[::3], pixels[1::3], pixels[2::3]))
        assert len(frames) == 180, len(frames)
        assert all(min(f) > 180 for f in frames[:60])
        assert all(min(f[:2]) > 180 and f[2] < 50 for f in frames[60:120])
        assert all(f[0] < 50 and min(f[1:]) > 180 for f in frames[120:])
        print('180 frames, two clean cuts and no black frames')
        if require_mali:
            print('Mali-G610 Vulkan compositing OK')
    except Exception:
        print(web_app._engine_error_tail())
        raise
    finally:
        for session in (web_app.PREVIEW, web_app.EDIT_SESSION):
            if session['engine']:
                session['engine'].close()

    if os.environ.get('LUNA_REQUIRE_INTEL') == '1':
        check_intel_exports(Path(web_app.EDITOR_ROOT, 'engine.log'))


def check_intel_exports(log_path):
    """临时工程只做两次串行导出，分别核对每次合成和编码使用的设备。"""
    lines = [line for line in log_path.read_text(encoding='utf-8', errors='replace').splitlines()
             if 'export: drawing on' in line or 'export: encoding with' in line]
    for line in lines:
        print(line)
    if len(lines) != 4:
        raise RuntimeError(f'两次导出应有 4 条合成和编码记录，实际有 {len(lines)} 条')
    jobs = set()
    for drawing, encoding in zip(lines[::2], lines[1::2]):
        job = drawing.partition('[export ')[2].partition(']')[0]
        if not job or job in jobs:
            raise RuntimeError('导出任务号缺失或重复')
        jobs.add(job)
        gpu = drawing.partition('export: drawing on ')[2]
        if not (gpu.startswith(('Intel(R) ', 'Intel ')) and gpu.endswith(' (IntegratedGpu, Vulkan)')):
            raise RuntimeError(f'{job} 未确认使用 Intel 核显进行 Vulkan 合成')
        if not encoding.endswith('export: encoding with libopenh264 (software)'):
            raise RuntimeError(f'{job} 未确认使用 libopenh264 软件编码')
    print('Intel Vulkan compositing OK')


if __name__ == '__main__':
    if os.environ.get('LUNA_REQUIRE_INTEL') == '1' and os.environ.get('CONCAT_HARDWARE_ENCODE') != '0':
        raise SystemExit('Intel 合成自测需要 CONCAT_HARDWARE_ENCODE=0')
    with tempfile.TemporaryDirectory() as directory:
        smoke(Path(directory))
