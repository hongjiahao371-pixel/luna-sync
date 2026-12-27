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


def smoke(root):
    config = root / 'config.json'
    config.write_text(json.dumps({'camera_host': '192.0.2.1', 'wifi_backend': 'none',
                                  'download_dir': str(root / 'media'), 'state_dir': str(root / 'state')}))
    os.environ.update(HOME=str(root), LUNA_CONFIG=str(config))
    import web_app

    client = web_app.app.test_client()

    def api(path, data=None):
        response = client.get(path) if data is None else client.post(path, json=data)
        result = response.get_json()
        if response.status_code != 200 or not result or result.get('ok') is False:
            raise RuntimeError(f'{path} HTTP {response.status_code}: {response.data[:500]!r}')
        return result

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

        api('/api/editor/export', {'codec': 'h264', 'height': 240})
        deadline = time.monotonic() + 120
        while (status := api('/api/editor/export/status'))['running']:
            if time.monotonic() > deadline:
                raise TimeoutError(status)
            time.sleep(0.5)
        assert status['phase'] == 'done', status
        output = Path(web_app.DLDIR) / status['output']
        codec = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                         '-show_entries', 'stream=codec_name', '-of', 'csv=p=0',
                                         str(output)], text=True, timeout=30).strip()
        assert codec == 'h264', codec
        frame = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(output), '-frames:v', '1',
                                         '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], timeout=30)
        assert frame and max(frame) - min(frame) > 128, 'empty exported title'
        print(f'Preview and H.264 export OK ({output.stat().st_size} bytes)')
    except Exception:
        print(web_app._engine_error_tail())
        raise
    finally:
        for session in (web_app.PREVIEW, web_app.EDIT_SESSION):
            if session['engine']:
                session['engine'].close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        smoke(Path(directory))
