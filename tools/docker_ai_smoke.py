"""CI 在断网、空数据卷的临时容器中运行。只用合成素材，验证实际模型推理与工作台接口。"""
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPCookieProcessor, Request


def check_matting(path):
    """直接用 CPU 推理一帧，防止缺少模型或推理库时引擎静默返回黑画面。"""
    import numpy as np
    import onnxruntime as ort

    session = ort.InferenceSession(str(path), providers=['CPUExecutionProvider'])
    inputs = {f'r{i}i': np.zeros((1, 1, 1, 1), dtype=np.float32) for i in range(1, 5)}
    inputs['src'] = np.zeros((1, 3, 96, 160), dtype=np.float32)
    inputs['downsample_ratio'] = np.array([1.0], dtype=np.float32)
    alpha, = session.run(['pha'], inputs)
    assert alpha.shape == (1, 1, 96, 160) and np.isfinite(alpha).all(), alpha.shape
    print('RVM CPU inference OK', alpha.shape)


def check_editor(root, server):
    client = build_opener(HTTPCookieProcessor(CookieJar()))

    def api(path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request('http://127.0.0.1:8765/api/' + path, data=body,
                      headers={'Content-Type': 'application/json'})
        try:
            with client.open(req, timeout=120) as response:
                result = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f'{path} HTTP {error.code}: {error.read(500)!r}') from error
        if result.get('ok') is False:
            raise RuntimeError(f'{path}: {result}')
        return result

    def wait_for(job):
        deadline = time.monotonic() + 240
        while (status := api(f'editor/{job}/status'))['running']:
            if time.monotonic() > deadline:
                raise TimeoutError(status)
            time.sleep(1)
        assert status['phase'] == 'done' and not status['error'], status
        return status

    for _ in range(120):
        if server.poll() is not None:
            raise RuntimeError(f'entrypoint exited: {server.returncode}')
        try:
            api('auth-state')
            break
        except URLError:
            time.sleep(0.5)
    else:
        raise TimeoutError('entrypoint did not start the web service')

    password = secrets.token_hex(16)
    api('privacy', {'accepted': True})
    api('auth/setup', {'password': password, 'confirm': password})
    models = api('editor/models')
    assert any(m['size'] == 'base' and m['ready'] for m in models['whisper']), models
    assert models['cutout']['state'] == 'ready', models
    check_matting(root / 'state/cutout-models/rvm-mobilenetv3.onnx')

    # Ubuntu 的 FFmpeg 自带 flite。在红色空景上生成语音，不需要挂载个人素材。
    source = root / 'media/speech.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=320x180:r=30:d=8',
                    '-f', 'lavfi', '-i', "flite=text='Hello world. This is a test of speech recognition.':voice=slt",
                    '-shortest', '-c:v', 'libx264', '-c:a', 'aac', str(source)], check=True, timeout=60)
    api('editor/session', {'action': 'new', 'name': 'offline-ai'})
    view = api('editor/cmd', {'op': 'importClips', 'paths': [source.name]})
    clip = next(c for c in view['clips'] if c['kind'] == 'video')
    api('editor/transcribe/start', {'clipId': clip['id'], 'model': 'base', 'language': 'en'})
    status = wait_for('transcribe')
    captions = [c['text']['content'] for c in api('editor/state')['clips'] if c['kind'] == 'text']
    assert status['count'] > 0 and any(t.strip() for t in captions), (status, captions)
    print('Whisper base captions on timeline:', captions)

    api('editor/cmd', {'op': 'setTimelineBackground', 'background': {'kind': 'color', 'color': '#00ff00'}})
    view = api('editor/cutout', {'clipId': clip['id'], 'on': True})
    video = next(c for c in view['clips'] if c['id'] == clip['id'])
    assert video['cutout']['subject'] == 'person', video
    # Concat 遇到无人空景会保留原画。在正中补一笔保留前景，验证模型缓存和最终合成。
    api('editor/cmd', {'op': 'addCutoutStroke', 'clipId': clip['id'],
                       'stroke': {'tool': 'brush', 'size': 0.25, 'points': [[0.5, 0.5]]}})
    api('editor/export', {'codec': 'h264', 'height': 240})
    output = root / 'media' / wait_for('export')['output']
    # 确认引擎实际调用了 RVM，避免误用内置的低精度后备模型。
    model, = root.glob('state/editor/projects/*/cache/masks/*-person/model')
    masks = list(model.parent.glob('*.png'))
    print('Cut-out model and mask count:', model.read_text().strip(), len(masks))
    assert model.read_text().strip() == 'rvm-mobilenetv3' and len(masks) > 1

    def sample(crop):
        pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(output), '-frames:v', '1',
                                         '-vf', f'crop={crop},scale=1:1:flags=area', '-pix_fmt', 'rgb24',
                                         '-f', 'rawvideo', '-'], timeout=30)
        return tuple(pixel)

    center, corner = sample('20:20'), sample('20:20:48:28')
    print('Cut-out export foreground / background RGB:', center, corner)
    assert center[0] > 150 and max(center[1:]) < 100, center
    assert corner[1] > 150 and max(corner[0], corner[2]) < 100, corner
    api('editor/close', {})


def smoke(root):
    config = root / 'config.json'
    config.write_text(json.dumps({'camera_host': '192.0.2.1', 'wifi_backend': 'none',
                                  'download_dir': str(root / 'media'), 'state_dir': str(root / 'state')}))
    env = dict(os.environ, HOME=str(root), LUNA_CONFIG=str(config), LUNA_BIND_HOST='127.0.0.1',
               LUNA_TLS='off', HF_HUB_OFFLINE='1', OMP_NUM_THREADS='2')
    with subprocess.Popen(['/entrypoint.sh'], env=env) as server:
        try:
            check_editor(root, server)
        finally:
            server.terminate()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        smoke(Path(directory))
