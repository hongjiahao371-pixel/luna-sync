import os, sys, json, time, threading, socket, subprocess, logging, io, mimetypes, ipaddress, struct, math
import hashlib, hmac, re, secrets, ssl, datetime, shutil, zipfile, base64, tempfile
# faster-whisper 的 tiny/small 首次使用要从 Hugging Face 拉模型，国内直连不通：
# 默认走镜像站；用户自己设了 HF_ENDPOINT 就尊重。
os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
import luna_client
import urllib.request, urllib.error
from importlib.util import find_spec
from flask import Flask, jsonify, request, render_template, send_file, Response, abort, redirect
from werkzeug.exceptions import HTTPException
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import luna_client
from concat_engine import ConcatEngine, detect_engine, run_concat_job
from luna_client import LunaClient, file_kind, _timestamp_from_name
from downloader import download_file
import font_catalog
import wifi
try:
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat
except Exception:
    Image = None

with open(os.environ.get('LUNA_CONFIG', '/app/config.json')) as config_file:
    CFG = json.load(config_file)
logging.basicConfig(level='INFO', format='%(asctime)s %(levelname)s %(message)s', stream=sys.stdout)
log = logging.getLogger('luna')
app = Flask(__name__)

PRIVACY_VERSION = '2026-11-25'
PRIVACY_POLICY_URL = '/privacy'
TERMS_URL = '/terms'
DECLINED_URL = '/declined'

TLS_ENABLED = False

@app.after_request
def security_headers(response):
    if request.path == '/':
        response.headers['Cache-Control'] = 'no-store, max-age=0'
    if TLS_ENABLED and request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return response

HOST = CFG['camera_host']
DLDIR = os.environ.get('DOWNLOAD_DIR') or CFG['download_dir']
def configured_wifi_backend():
    return os.environ.get('LUNA_WIFI_BACKEND') or CFG.get('wifi_backend', 'auto')

# Appliance deployments (UGOS store package) set this to swap the in-app Wi-Fi
# controls for guidance pointing at the system's own Wi-Fi settings.
WIFI_GUIDANCE = (os.environ.get('LUNA_WIFI_GUIDANCE') or str(CFG.get('wifi_guidance') or '')).strip().lower()
# Store builds must not expose any in-app Wi-Fi collection surface at all:
# the form is hidden in the UI and the collection endpoints refuse to run.
STORE_WIFI_LOCKED = bool(WIFI_GUIDANCE)

WIFI_BACKEND = wifi.configure(configured_wifi_backend(), CFG.get('wpa_ctrl'))
IFACE = None
backend_lk = threading.Lock()

def config_value(value):
    text = str(value or '').strip()
    return '' if text.upper().startswith('YOUR_') else text

CAM_SSID = config_value(CFG.get('camera_ssid'))
DEF_PW = config_value(CFG.get('camera_password')) or None
AUTO_INTERVAL = max(10, int(CFG.get('auto_sync_interval_sec', 30)))
STATE_DIR = os.environ.get('STATE_DIR') or CFG.get('state_dir', '/state')
THUMB_DIR = os.path.join(STATE_DIR, 'thumbs')
ENC_DIR = os.path.join(STATE_DIR, 'encoded')
PREVIEW_SRC_DIR = os.path.join(STATE_DIR, 'preview_sources')
LIV_DIR = os.path.join(STATE_DIR, 'liv')
WIFI_FILE = os.path.join(STATE_DIR, 'wifi.json')
SETTINGS_FILE = os.path.join(STATE_DIR, 'settings.json')
PICKS_FILE = os.path.join(STATE_DIR, 'picks.json')
TAGS_FILE = os.path.join(STATE_DIR, 'tags.json')
TRASH_DIR = os.path.join(DLDIR, '.trash')
TRASH_KEEP_DAYS = 7
PROJECTS_FILE = os.path.join(STATE_DIR, 'projects.json')
SHARES_FILE = os.path.join(STATE_DIR, 'shares.json')
SCORES_CACHE_TTL = 86400
SCORES_FILE = os.path.join(STATE_DIR, 'scores.json')
for d in (DLDIR, THUMB_DIR, ENC_DIR, PREVIEW_SRC_DIR, LIV_DIR, TRASH_DIR):
    os.makedirs(d, exist_ok=True)

CAMERA_AUTH_FILE = os.path.join(STATE_DIR, 'camera_auth.json')

SECRET_ENC_PREFIX = 'enc:v1:'

WIFI_KEY_FILE = os.path.join(STATE_DIR, 'wifi.key')
def _secret_key():
    """Per-install 256-bit key kept in a 0600 file in the state directory."""
    try:
        if os.path.exists(WIFI_KEY_FILE):
            with open(WIFI_KEY_FILE) as key_file:
                key = bytes.fromhex(key_file.read().strip())
            if len(key) == 32:
                return key
        key = secrets.token_bytes(32)
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(WIFI_KEY_FILE, 'w') as key_file:
            key_file.write(key.hex())
        os.chmod(WIFI_KEY_FILE, 0o600)
        return key
    except Exception as e:
        log.warning('secret_key:' + str(e)[:50])
        return None

def _secret_keystream(key, nonce, length):
    stream = bytearray()
    counter = 0
    while len(stream) < length:
        block = hmac.new(key, nonce + counter.to_bytes(4, 'big'), hashlib.sha256).digest()
        stream.extend(block)
        counter += 1
    return bytes(stream[:length])

def encrypt_secret(plaintext):
    """Encrypt a credential for at-rest storage (HMAC-SHA256 CTR + MAC tag)."""
    data = str(plaintext or '').encode('utf-8')
    key = _secret_key()
    if not data or key is None:
        return ''
    nonce = secrets.token_bytes(12)
    mask = _secret_keystream(key, nonce, len(data))
    cipher = bytes(a ^ b for a, b in zip(data, mask))
    tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
    return SECRET_ENC_PREFIX + base64.b64encode(nonce + tag + cipher).decode('ascii')


def decrypt_secret(token):
    """Inverse of encrypt_secret; legacy plaintext values are returned as-is."""
    token = str(token or '')
    if not token.startswith(SECRET_ENC_PREFIX):
        return token
    try:
        raw = base64.b64decode(token[len(SECRET_ENC_PREFIX):])
        nonce, tag, cipher = raw[:12], raw[12:44], raw[44:]
        key = _secret_key()
        if key is None or len(cipher) == 0:
            return ''
        if not hmac.compare_digest(hmac.new(key, nonce + cipher, hashlib.sha256).digest(), tag):
            return ''
        mask = _secret_keystream(key, nonce, len(cipher))
        return bytes(a ^ b for a, b in zip(cipher, mask)).decode('utf-8')
    except Exception:
        return ''


# 注意：load_camera_auth() 在模块导入时就被调用（CAMERA_CLIENT 那一行），它依赖的
# decrypt_secret 必须定义在它前面。曾经定义在 400 行之后，凡是存过 camera_auth.json
# 的安装每次启动都 NameError、悄悄退回编译进程序的默认值。

def load_camera_auth():
    """Per-device camera handshake data: env override > state config > vendor
    default. The first run persists a per-install copy (encrypted at rest) so
    each deployment owns its own auth data instead of relying solely on a
    compiled-in constant."""
    payloads = None
    env = (os.environ.get('LUNA_CAMERA_AUTH') or '').strip()
    if env:
        payloads = [part for part in re.split(r'[,;\s]+', env) if part]
    if not payloads:
        try:
            if os.path.exists(CAMERA_AUTH_FILE):
                with open(CAMERA_AUTH_FILE) as auth_file:
                    data = json.load(auth_file)
                payloads = [decrypt_secret(str(h)) for h in data.get('payloads', []) if h]
        except Exception as e:
            log.warning('load_camera_auth:' + str(e)[:50])
            payloads = None
    parsed = []
    for hex_text in payloads or []:
        try:
            blob = bytes.fromhex(re.sub(r'[^0-9a-fA-F]', '', hex_text))
            if blob:
                parsed.append(blob)
        except ValueError:
            continue
    if not parsed:
        parsed = [bytes(p) for p in luna_client.AUTH_PAYLOADS]
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            if not os.path.exists(CAMERA_AUTH_FILE):
                with open(CAMERA_AUTH_FILE, 'w') as auth_file:
                    json.dump({'payloads': [encrypt_secret(p.hex()) for p in parsed]}, auth_file)
                os.chmod(CAMERA_AUTH_FILE, 0o600)
        except Exception as e:
            log.warning('save_camera_auth:' + str(e)[:50])
    return parsed

def _camera_bind_ip():
    """Source IP of the camera Wi-Fi interface, when it is up on this host.
    Binding the camera socket to it keeps the plaintext vendor channel
    reachable only from the isolated camera network. Reads the runtime IFACE
    that refresh_wifi_backend maintains; returns None when unknown."""
    try:
        iface = IFACE
        if not iface:
            return None
        out = run(['ip', '-4', '-o', 'addr', 'show', 'dev', iface], 10)
        m = re.search(r'inet\s+(\d+\.\d+\.\d+\.\d+)', out.stdout or '')
        if m:
            return m.group(1)
    except Exception:
        pass
    return None

CAMERA_CLIENT = LunaClient(HOST, auth_payloads=load_camera_auth())

lk = threading.RLock()
scan_lk = threading.Lock()
refresh_lk = threading.Lock()
auto_sync_lk = threading.Lock()
preview_lk = threading.Lock()
picks_lk = threading.Lock()
tags_lk = threading.Lock()
alb_lk = threading.Lock()
_scan_cache = {'ts': 0, 'data': None, 'rescan_ts': 0}
SCAN_CACHE_TTL = 8
SCAN_RESCAN_INTERVAL = 12

def bool_value(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on'):
        return True
    if text in ('0', 'false', 'no', 'off'):
        return False
    return default

def load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE) as settings_file:
                data = json.load(settings_file)
            return data if isinstance(data, dict) else {}
    except Exception as e:
        log.warning('load_settings:' + str(e)[:50])
    return {}

def save_settings(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        current = load_settings()
        current.update(data)
        with open(SETTINGS_FILE, 'w') as f:
            json.dump(current, f)
        os.chmod(SETTINGS_FILE, 0o600)
    except Exception as e:
        log.warning('save_settings:' + str(e)[:50])

def rewrite_settings(mutate):
    """Apply mutations to the on-disk settings in one pass (supports key removal)."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        current = load_settings()
        mutate(current)
        with open(SETTINGS_FILE, 'w') as f:
            json.dump(current, f)
        os.chmod(SETTINGS_FILE, 0o600)
    except Exception as e:
        log.warning('rewrite_settings:' + str(e)[:50])

SETTINGS = load_settings()

def _triggered_scan():
    now = time.time()
    with scan_lk:
        if _scan_cache['data'] is not None and now - _scan_cache['ts'] < SCAN_CACHE_TTL:
            return _scan_cache['data'], True
        if now - _scan_cache['rescan_ts'] >= SCAN_RESCAN_INTERVAL:
            wifi.rescan(IFACE)
            _scan_cache['rescan_ts'] = now
        r = wifi.scan(IFACE)
        _scan_cache['data'] = r.stdout
        _scan_cache['ts'] = now
        return r.stdout, False

ST = {'connected': False, 'wifi_conn': False, 'files': [], 'queue': [], 'current': None,
      'completed': 0, 'log': [], 'wifi_current': '', 'wifi_target': CAM_SSID, 'wifi_password': None,
      'wifi_saved': False, 'transcodes': {}, 'auto_sync': bool_value(SETTINGS.get('auto_sync'), bool_value(CFG.get('auto_sync'), False)),
      'auto_sync_lrv': bool_value(SETTINGS.get('auto_sync_lrv'), bool_value(CFG.get('auto_sync_lrv'), True)),
      'last_auto_sync': '', 'privacy_version': str(SETTINGS.get('privacy_version') or ''), 'lib_rev': 0,
      'active_key': None}
auto_downloads = set()
cancel = threading.Event()
last_auto_notice = 0

def addlog(m):
    with lk:
        ST['log'].append(m); ST['log'] = ST['log'][-150:]
    log.info(m)

def privacy_accepted():
    with lk:
        return ST['privacy_version'] == PRIVACY_VERSION

def run(args, t=30):
    return subprocess.run(args, capture_output=True, text=True, timeout=t)

TLS_DIR = os.path.join(STATE_DIR, 'tls')

def tls_mode():
    return (os.environ.get('LUNA_TLS') or str(CFG.get('tls') or 'auto')).strip().lower()

def _write_tls_files(cert_pem, key_pem, cert_path, key_path):
    os.makedirs(os.path.dirname(cert_path), exist_ok=True)
    flag = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(cert_path, flag, 0o644)
    with os.fdopen(fd, 'wb') as f:
        f.write(cert_pem)
    fd = os.open(key_path, flag, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(key_pem)

def generate_self_signed_certificate(cert_path, key_path):
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Luna Sync')])
        now = datetime.datetime.now(datetime.timezone.utc)
        san = x509.SubjectAlternativeName([
            x509.DNSName('localhost'),
            x509.DNSName('LunaSync'),
            x509.IPAddress(ipaddress.ip_address('127.0.0.1')),
            x509.IPAddress(ipaddress.ip_address('::1')),
        ])
        cert = (x509.CertificateBuilder()
                .subject_name(subject).issuer_name(subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650))
                .add_extension(san, critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=False)
                .sign(key, hashes.SHA256()))
        _write_tls_files(cert.public_bytes(serialization.Encoding.PEM),
                         key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.TraditionalOpenSSL,
                                           serialization.NoEncryption()),
                         cert_path, key_path)
        return True
    except Exception as cert_error:
        log.warning('tls(cryptography):' + str(cert_error)[:80])
    try:
        result = run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256',
                      '-days', '3650', '-nodes',
                      '-keyout', key_path, '-out', cert_path,
                      '-subj', '/CN=Luna Sync',
                      '-addext', 'subjectAltName=DNS:localhost,DNS:LunaSync,IP:127.0.0.1,IP:::1'], 60)
        if result.returncode == 0 and os.path.exists(cert_path) and os.path.exists(key_path):
            os.chmod(key_path, 0o600)
            return True
        log.warning('tls(openssl):' + (result.stderr or '')[:80])
    except Exception as openssl_error:
        log.warning('tls(openssl):' + str(openssl_error)[:80])
    return False

def build_ssl_context():
    mode = tls_mode()
    if mode in ('off', 'false', '0', 'no', 'disabled'):
        return None
    cert = os.environ.get('LUNA_TLS_CERT') or CFG.get('tls_cert')
    key = os.environ.get('LUNA_TLS_KEY') or CFG.get('tls_key')
    custom = bool(cert and key)
    if not custom:
        cert = os.path.join(TLS_DIR, 'cert.pem')
        key = os.path.join(TLS_DIR, 'key.pem')
        if not (os.path.exists(cert) and os.path.exists(key)):
            if not generate_self_signed_certificate(cert, key):
                addlog('TLS 证书生成失败，已回退明文 HTTP；建议安装 python3-cryptography 或配置 LUNA_TLS_CERT/LUNA_TLS_KEY')
                return None
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        return context
    except Exception as e:
        addlog('TLS 证书加载失败(' + str(cert) + '): ' + str(e)[:60] + '，已回退明文 HTTP')
        return None

def refresh_wifi_backend(start_wpa=False):
    global WIFI_BACKEND, IFACE
    with backend_lk:
        old_backend, old_iface = WIFI_BACKEND, IFACE
        WIFI_BACKEND = wifi.configure(configured_wifi_backend(), CFG.get('wpa_ctrl'))
        IFACE = wifi.detect_interface(CFG.get('wifi_iface'))
        changed = (old_backend, old_iface) != (WIFI_BACKEND, IFACE)
    if start_wpa and WIFI_BACKEND == 'wpa_supplicant' and IFACE:
        wifi.ensure_wpa_supplicant(IFACE)
    if changed:
        addlog('WiFi 后端更新: ' + WIFI_BACKEND + '，无线网卡: ' + (IFACE or '未检测到'))
    return WIFI_BACKEND, IFACE

def current_ssid():
    refresh_wifi_backend()
    return wifi.current_ssid(IFACE)

def camera_client_cidr():
    configured = CFG.get('camera_client_cidr') or CFG.get('camera_client_ip')
    if configured:
        return configured if '/' in str(configured) else str(configured) + '/24'
    try:
        host = ipaddress.ip_address(HOST)
        network = ipaddress.ip_network(str(host) + '/24', strict=False)
        last = int(str(host).rsplit('.', 1)[1])
        client_last = 2 if last != 2 else 3
        return str(ipaddress.ip_address(int(network.network_address) + client_last)) + '/24'
    except Exception:
        return ''

def ensure_camera_ipv4():
    if WIFI_BACKEND != 'wpa_supplicant' or not IFACE:
        return
    try:
        run(['ip', 'link', 'set', IFACE, 'up'], 8)
    except Exception:
        pass
    cidr = camera_client_cidr()
    if not cidr:
        return
    ip = cidr.split('/', 1)[0]
    try:
        current = run(['ip', '-4', 'addr', 'show', 'dev', IFACE], 5)
        if ip in current.stdout:
            return
        result = run(['ip', 'addr', 'replace', cidr, 'dev', IFACE], 8)
        if result.returncode == 0:
            addlog('已配置相机网段地址 ' + cidr)
        else:
            addlog('配置相机网段地址失败: ' + (result.stderr or result.stdout).strip()[:80])
    except Exception as e:
        log.warning('camera_ipv4:' + str(e)[:60])

def wifi_on_target():
    if not wifi.requires_target_ssid():
        return True
    with lk:
        target = ST.get('wifi_target') or CAM_SSID
    cur = current_ssid()
    ok = bool(cur and (cur == target if target else looks_like_luna_ssid(cur)))
    if ok:
        ensure_camera_ipv4()
    return ok


def debounced_connection(probe_ok, previous, failures):
    if probe_ok:
        return True, 0
    failures += 1
    return bool(previous and failures < 2), failures


def cam_on():
    try:
        socket.create_connection((HOST, 80), 2).close(); return True
    except OSError:
        return False

# 相机「端口通、但列文件失败」时的退避与日志节流（2026-12-07）。
# 以前：后台探测到端口通就判「已连接」→ 触发自动同步检查 → 列文件失败 → 判「未连接」→ 12 秒后又「已连接」……
# 每一轮往日志里写同样三行，十来分钟就把日志面板刷满，顶栏的相机状态也每 12 秒闪一下
# （相机出错、或相机 IP 被别的设备占着时就会这样；巡检截图里看到才发现）。
# 现在：列文件失败后按 CAM_FAIL_BACKOFF 退避，到时间才重试；退避期间端口通也不算「已连接」；
# 同一种失败：第一次记一轮（一轮里相继出现的几行照常一起记），之后最多 30 分钟提醒一轮。手动扫描不受节流，每次都记。
# （30 分钟是按实际运行定的：先按 5 分钟上线，巡检实例跑 8 小时仍有约 140 行；而相机状态灯和相机页的提示一直在说明「相机不可达」，
#   日志没必要这么频繁地重复。实际日志：以前每 12 秒 3 行 → 退避后每 10 分钟一轮）
CAM_FAIL = {'n': 0, 'next_at': 0.0, 'logged_at': 0.0, 'round_at': 0.0, 'down_since': 0.0}
CAM_FAIL_BACKOFF = (30, 60, 120, 240, 480, 600)
CAM_FAIL_LOG_SECS = 1800
CAM_FAIL_ROUND_SECS = 6
CAM_FAIL_GONE_SECS = 120      # 端口连续这么久不通（相机关机或重启过）→ 再出现时立刻检查，不等退避

def cam_fail_active():
    """上一次列文件失败之后还没成功过。"""
    return CAM_FAIL['n'] > 0

def cam_fail_waiting():
    """还在退避时间里。"""
    return cam_fail_active() and time.time() < CAM_FAIL['next_at']

def cam_fail_clear():
    with lk:
        CAM_FAIL.update(n=0, next_at=0.0, logged_at=0.0, round_at=0.0)

def cam_fail_note():
    """列文件失败了一次：记次数，算出下一次重试的时间。"""
    with lk:
        delay = CAM_FAIL_BACKOFF[min(CAM_FAIL['n'], len(CAM_FAIL_BACKOFF) - 1)]
        CAM_FAIL['n'] = min(CAM_FAIL['n'] + 1, 9999)
        CAM_FAIL['next_at'] = time.time() + delay

def cam_fail_log(message):
    """自动检查那一轮里的日志行：同一种失败 30 分钟内只记一轮（6 秒内相继出现的几行算同一轮）。"""
    now = time.time()
    with lk:
        if now - CAM_FAIL['round_at'] > CAM_FAIL_ROUND_SECS:
            if now - CAM_FAIL['logged_at'] <= CAM_FAIL_LOG_SECS:
                return
            CAM_FAIL['logged_at'] = now
        CAM_FAIL['round_at'] = now
    addlog(message)

def load_saved_wifi():
    try:
        if os.path.exists(WIFI_FILE):
            with open(WIFI_FILE) as wifi_file:
                data = json.load(wifi_file)
            if data.get('ssid') and data.get('password'):
                data['password'] = decrypt_secret(data.get('password'))
                if not data.get('password'):
                    log.warning('saved wifi password unreadable (key mismatch?)')
                    return None
                return data
            if data.get('ssid'):
                log.warning('saved wifi has no password: ' + data.get('ssid', '')[:60])
    except Exception as e:
        log.warning('load_saved_wifi:' + str(e)[:50])
        pass
    return None

def save_wifi(ssid, pw):
    try:
        if STORE_WIFI_LOCKED:
            addlog('商店版不保存 WiFi（应用内不收集 Wi-Fi 信息）')
            return
        existing = load_saved_wifi() or {}
        if not pw and existing.get('ssid') == ssid and existing.get('password'):
            pw = existing['password']
        if not pw and CAM_SSID and DEF_PW and ssid == CAM_SSID:
            pw = DEF_PW
        if not pw:
            addlog('未保存 WiFi: 密码为空')
            return
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(WIFI_FILE, 'w') as f:
            json.dump({'ssid': ssid, 'password': encrypt_secret(pw)}, f)
        os.chmod(WIFI_FILE, 0o600)
        with lk:
            ST['wifi_target'] = ssid; ST['wifi_password'] = pw; ST['wifi_saved'] = True
        addlog('已记住 WiFi: ' + ssid)
    except Exception as e:
        log.warning('save_wifi:' + str(e)[:50])

wifi_state_lk = threading.Lock()
wifi_state_loaded = False

def load_wifi_state():
    global wifi_state_loaded
    with wifi_state_lk:
        if wifi_state_loaded:
            return
        saved = load_saved_wifi()
        with lk:
            if saved and saved.get('ssid') and saved.get('password'):
                ST['wifi_target'] = saved['ssid']
                ST['wifi_password'] = saved['password']
                ST['wifi_saved'] = True
                message = '加载记住的WiFi: ' + saved['ssid']
            elif CAM_SSID and DEF_PW:
                ST['wifi_target'] = CAM_SSID
                ST['wifi_password'] = DEF_PW
                ST['wifi_saved'] = False
                message = '加载配置中的WiFi: ' + CAM_SSID
            else:
                message = ''
        wifi_state_loaded = True
    if message:
        addlog(message)

def looks_like_luna_ssid(ssid):
    return str(ssid or '').strip().lower().startswith('luna ')

def is_camera_ssid(ssid):
    return bool(ssid and ((CAM_SSID and ssid == CAM_SSID) or (not CAM_SSID and looks_like_luna_ssid(ssid))))

def try_connect(ssid, pw):
    refresh_wifi_backend(start_wpa=True)
    if not wifi.can_control():
        addlog('当前为手动连接模式，不管理 WiFi')
        return cam_on()
    if not IFACE:
        addlog('未检测到无线网卡')
        return False
    addlog('连接 ' + ssid + ' ...')
    found = False
    for _ in range(3):
        stdout, _ = _triggered_scan()
        found = ssid in (line.split(':', 1)[0] for line in stdout.splitlines())
        if found:
            break
        time.sleep(2)
    if not found:
        if WIFI_BACKEND != 'wpa_supplicant':
            addlog('未扫到 ' + ssid); return False
        addlog('本轮未扫到 ' + ssid + '，继续尝试连接')
    result = wifi.connect(IFACE, ssid, pw)
    if result.returncode != 0:
        addlog('连接失败: ' + (result.stderr or result.stdout).strip()[:80])
    ok = False
    detail = ''
    for _ in range(35):
        time.sleep(1)
        if WIFI_BACKEND == 'wpa_supplicant':
            state = run(['wpa_cli', '-i', IFACE, '-p', CFG.get('wpa_ctrl', '/run/wpa_supplicant'), 'status'], 2)
            fields = {}
            for line in state.stdout.splitlines():
                if '=' in line:
                    k, v = line.split('=', 1)
                    fields[k] = v
            if fields.get('wpa_state') == 'COMPLETED' and fields.get('ssid') == ssid:
                ok = True
                break
            if fields.get('wpa_state'):
                detail = '（wpa_state=' + fields['wpa_state'] + '）'
        elif current_ssid() == ssid:
            ok = True
            break
    if ok:
        ensure_camera_ipv4()
        addlog('已连 ' + ssid)
    else:
        addlog('连接 ' + ssid + ' 失败' + detail)
    return ok

def _restore_capture_mtime(dest, name=None):
    """下载完成后把文件名里的拍摄时间写回 mtime/atime，
    让文件管理器与外部工具按修改时间排序时等于拍摄时间。
    文件名无时间戳（如重命名过的文件）则不动。"""
    try:
        base = os.path.basename(dest) if not name else name
        cap = _timestamp_from_name(base)
        if cap:
            ts = time.mktime(cap.timetuple())
            os.utime(dest, (ts, ts))
    except OSError:
        pass

def trigger_auto_sync_check(reason):
    if not privacy_accepted():
        return
    with lk:
        enabled = ST['auto_sync']
    if not enabled:
        return
    if cam_fail_active():
        cam_fail_log(reason)
    else:
        addlog(reason)
    threading.Thread(target=auto_sync_once, kwargs={'manual': True}, daemon=True).start()

def keeper():
    camera_failures = 0
    while True:
        try:
            if not privacy_accepted():
                time.sleep(2)
                continue
            load_wifi_state()
            refresh_wifi_backend()
            cur = current_ssid()
            with lk:
                ST['wifi_current'] = cur
            on_target = wifi_on_target()
            reachable = on_target and cam_on()
            now = time.time()
            if reachable:
                CAM_FAIL['down_since'] = 0.0
            elif not CAM_FAIL['down_since']:
                CAM_FAIL['down_since'] = now
            elif now - CAM_FAIL['down_since'] >= CAM_FAIL_GONE_SECS:
                cam_fail_clear()              # 相机消失了一阵又回来：当作重新连接，不用等退避
            with lk:
                auto_on = ST['auto_sync']
            # 开着自动同步、且上次列文件失败后还没成功过：端口通也不算「已连接」，等退避到了再自动检查一次。
            # 没开自动同步时不会有这个循环，照旧按端口通不通显示
            blocked = reachable and auto_on and cam_fail_active()
            probe_ok = reachable and not blocked
            with lk:
                was_connected = ST['connected']
                if on_target:
                    connected, camera_failures = debounced_connection(
                        probe_ok, was_connected, camera_failures,
                    )
                else:
                    connected, camera_failures = False, 0
                ST['connected'] = connected
            if blocked:
                if now >= CAM_FAIL['next_at']:
                    trigger_auto_sync_check('检测到 Luna 有响应，重试自动同步检查')
            elif probe_ok and not was_connected:
                trigger_auto_sync_check('检测到 Luna 已连接，开始自动同步检查')
        except Exception as e:
            log.warning('keeper:' + str(e)[:50])
        time.sleep(12)

CAMERA_IDLE_CLOSE_SECS = max(60, int(CFG.get('camera_idle_close_secs', 600)))
_camera_last_activity = time.time()

def camera_keepalive_worker():
    """Keep the camera session warm while sync is active, and CLOSE it after
    an idle period: the vendor channel is plaintext, so its exposure window
    should be limited to active transfers instead of 24/7."""
    global _camera_last_activity
    while True:
        try:
            if privacy_accepted() and wifi_on_target() and cam_on():
                busy = ST['queue'] or AUTO['running'] or EDIT['running']
                if busy:
                    _camera_last_activity = time.time()
                    CAMERA_CLIENT.keepalive()
                elif CAMERA_CLIENT.auth is not None:
                    if time.time() - _camera_last_activity > CAMERA_IDLE_CLOSE_SECS:
                        CAMERA_CLIENT.close()
                        addlog('相机连接空闲超时，已断开（下次同步自动重连）')
                        _camera_last_activity = time.time()
        except Exception as e:
            log.warning('camera_keepalive:' + str(e)[:60])
        time.sleep(3)

def local_files():
    out = {}
    if os.path.isdir(DLDIR):
        for root, dirs, files in os.walk(DLDIR):
            # 剪枝隐藏目录：.trash 等回收/内部目录绝不能重新进入素材库索引
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in files:
                if f.endswith('.part'):
                    continue
                p = os.path.join(root, f)
                # never follow user-visible symlinks: a planted link would turn
                # the library browser into an arbitrary file reader
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                rel = os.path.relpath(p, DLDIR)
                out[rel] = {'path': p, 'size': os.path.getsize(p)}
    return out

def local_items():
    loc = local_files()
    with lk:
        meta = {f.get('id', f['name']): dict(f) for f in ST['files']}
    with tags_lk:
        tag_map = load_tags()
    items = []
    for key, info in sorted(loc.items()):
        name = os.path.basename(key)
        item = meta.get(key) or meta.get('internal/' + key) or {'id': key, 'name': name, 'kind': file_kind(name), 'date': '', 'time': '', 'size_text': ''}
        item = dict(item)
        item.setdefault('id', key)
        item['bytes'] = info['size']
        item['status'] = '完成(本地)'
        item['tags'] = tag_map.get(key, [])
        items.append(item)
    return items

def safe_path(base, name):
    # realpath containment: a symlink planted inside the tree that resolves
    # outside the base (arbitrary file read) is rejected the same as '../'
    root = os.path.realpath(os.path.abspath(base))
    path = os.path.realpath(os.path.join(root, name))
    if path == root or not path.startswith(root + os.sep):
        abort(400)
    return path

def local_path(name):
    loc = local_files()
    if name in loc:
        return loc[name]['path']
    storage, base = split_file_id(name)
    if storage == 'internal':
        legacy = safe_path(DLDIR, base)
        if os.path.isfile(legacy):
            return legacy
    path = safe_path(DLDIR, name)
    return path if os.path.isfile(path) else None

def split_file_id(value):
    parts = value.split('/', 1)
    if len(parts) == 2 and parts[0] in ('internal', 'external') and parts[1]:
        return parts[0], parts[1]
    return 'internal', os.path.basename(value)

def file_key(item):
    return item.get('id') or ((item.get('storage') or 'internal') + '/' + item['name'])


def local_file_info(item, local):
    info = local.get(file_key(item))
    if info is None and item.get('storage') == 'internal':
        info = local.get(item['name'])
    return info


def local_file_complete(item, local):
    info = local_file_info(item, local)
    if info is None:
        return False
    if item.get('bytes_exact') and item.get('bytes') is not None:
        return info['size'] == item['bytes']
    return True


def local_dest_for(item):
    return safe_path(DLDIR, file_key(item))

def refresh(quiet_fail=False):
    """quiet_fail=True：这是自动检查那一轮，失败日志走节流（cam_fail_log）；手动扫描不传，照常每次都记。"""
    if not privacy_accepted():
        return False
    with refresh_lk:
        if not (wifi_on_target() and cam_on()):
            with lk:
                ST['connected'] = False
            return False
        try:
            CAMERA_CLIENT.connect()
            files = CAMERA_CLIENT.list_files()
            loc = local_files()
            for f in files:
                key = file_key(f)
                f['id'] = key
                f['status'] = '完成' if local_file_complete(f, loc) else '就绪'
            with lk:
                ST['files'] = files; ST['connected'] = True
            cam_fail_clear()                   # 列文件成功：之前的失败和退避一笔勾销
            return True
        except Exception as e:
            if quiet_fail:
                cam_fail_log('列文件失败:' + str(e)[:60])
            else:
                addlog('列文件失败:' + str(e)[:60])
            cam_fail_note()
            with lk:
                ST['connected'] = False
            return False

def enqueue(names, source='manual'):
    loc = local_files()
    added = 0
    skipped = []
    with lk:
        if source == 'auto' and not ST['auto_sync']:
            return 0, [{'name': name, 'reason': 'auto_disabled'} for name in names]
        current = ST['current'].get('id') if ST['current'] else None
        known = {file_key(f): f for f in ST['files']}
        by_name = {f['name']: file_key(f) for f in ST['files']}
        for name in names:
            key = name if name in known else by_name.get(name, name)
            item = known.get(key)
            if item and local_file_complete(item, loc):
                skipped.append({'name': name, 'reason': 'already_local'})
                continue
            if key in ST['queue'] or key == current:
                if source != 'auto' and key in ST['queue']:
                    auto_downloads.discard(key)
                skipped.append({'name': name, 'reason': 'already_queued'})
                continue
            if key not in known:
                skipped.append({'name': name, 'reason': 'not_available'})
                continue
            ST['queue'].append(key)
            if source == 'auto':
                auto_downloads.add(key)
            added += 1
    return added, skipped

def stop_auto_sync_downloads():
    with lk:
        kept = []
        removed = 0
        for key in ST['queue']:
            if key in auto_downloads:
                auto_downloads.discard(key)
                removed += 1
            else:
                kept.append(key)
        ST['queue'] = kept
        active_key = ST['active_key']
        current = ST['current']
        stop_current = active_key in auto_downloads or bool(current and current.get('source') == 'auto')
        if stop_current:
            cancel.set()
    return removed, stop_current

def auto_sync_once(manual=False):
    if not privacy_accepted():
        return 0
    if not auto_sync_lk.acquire(blocking=False):
        if manual:
            # 退避到点时后台那一轮刚好也在检查（两边同时触发）：这一行也走节流，否则每一轮重试都会重复出现
            (cam_fail_log if cam_fail_active() else addlog)('自动同步已在运行')
        return 0
    try:
        with lk:
            if not ST['auto_sync']:
                return 0
            busy = bool(ST['current'] or ST['queue'])
        if busy:
            if manual:
                addlog('自动同步队列执行中，本轮无需重复扫描')
            return 0
        if not manual and cam_fail_waiting():
            return 0                           # 上次列文件失败后还在退避：到时间由后台探测那一路重试
        if not prepare_auto_sync_connection():
            if manual:
                addlog('自动同步未开始: 相机未就绪')
            return 0
        if not refresh(quiet_fail=True):
            if manual:
                cam_fail_log('自动同步未开始: 扫描相机文件失败')
            return 0
        with lk:
            include_lrv = ST['auto_sync_lrv']
            files = list(ST['files'])
            names = [file_key(f) for f in files if include_lrv or f.get('kind') != 'LRV']
            skipped_lrv = len(files) - len(names)
        if skipped_lrv and manual:
            addlog('自动同步跳过 ' + str(skipped_lrv) + ' 个 LRV 文件')
        added, _ = enqueue(names, source='auto')
        with lk:
            if not ST['auto_sync']:
                return 0
            ST['last_auto_sync'] = time.strftime('%H:%M:%S')
        if added:
            addlog('自动同步加入 ' + str(added) + ' 个新文件')
        elif manual:
            addlog('自动同步检查完成，没有新文件')
        return added
    finally:
        auto_sync_lk.release()

def auto_notice(message):
    global last_auto_notice
    now = time.time()
    if now - last_auto_notice > 300:
        addlog(message)
        last_auto_notice = now

def prepare_auto_sync_connection():
    if not privacy_accepted():
        return False
    refresh_wifi_backend(start_wpa=True)
    if wifi_on_target() and cam_on():
        return True
    with lk:
        target = ST['wifi_target']; pw = ST['wifi_password'] or DEF_PW; saved = ST['wifi_saved']
    if wifi.can_control() and target and pw is not None:
        return try_connect(target, pw) and wifi_on_target() and cam_on()
    if wifi.can_control() and not target:
        auto_notice('自动同步等待记住 Luna WiFi')
    elif not wifi.can_control():
        auto_notice('自动同步等待手动连接 Luna WiFi')
    elif not saved:
        auto_notice('自动同步需要先记住 Luna WiFi 密码')
    return False

def auto_sync_worker():
    while True:
        try:
            if not privacy_accepted():
                time.sleep(2)
                continue
            with lk:
                enabled = ST['auto_sync']
            if enabled:
                auto_sync_once()
        except Exception as e:
            log.warning('auto_sync:' + str(e)[:60])
        time.sleep(AUTO_INTERVAL)


def postpone_unavailable_download(key, source):
    with lk:
        was_cancelled = cancel.is_set()
        ST['active_key'] = None
        if was_cancelled or (source == 'auto' and not ST['auto_sync']):
            auto_downloads.discard(key)
        elif key not in ST['queue']:
            ST['queue'].insert(0, key)
        if was_cancelled:
            cancel.clear()
    return was_cancelled


def dl_worker():
    while True:
        key = None
        source = 'manual'
        with lk:
            if ST['queue']:
                key = ST['queue'].pop(0)
                source = 'auto' if key in auto_downloads else 'manual'
                cancel.clear()
                ST['active_key'] = key
        if not key:
            time.sleep(2); continue
        with lk:
            f = next((x for x in ST['files'] if file_key(x) == key or x['name'] == key), None)
        if not f:
            addlog(key + ' 不在列表')
            with lk:
                ST['active_key'] = None
                auto_downloads.discard(key)
            continue
        name = f['name']
        key = file_key(f)
        if not (wifi_on_target() and cam_on()):
            was_cancelled = postpone_unavailable_download(key, source)
            if was_cancelled:
                addlog(('自动同步已停止 ' if source == 'auto' else '已取消 ') + name)
            else:
                time.sleep(15)
            continue
        try:
            dest = local_dest_for(f)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
        except Exception as e:
            addlog('准备下载失败 ' + name + ':' + str(e)[:60])
            with lk:
                ST['active_key'] = None
                auto_downloads.discard(key)
                cancel.clear()
            continue
        with lk:
            ST['current'] = {'id': key, 'name': name, 'downloaded': 0,
                             'total': f.get('bytes'), 'speed': 0, 'source': source}
        addlog('开始下载 ' + name)
        try:
            CAMERA_CLIENT.connect()
            def prog(n, d, t, s):
                with lk:
                    ST['current'] = {'id': key, 'name': n, 'downloaded': d,
                                     'total': t, 'speed': s, 'source': source}
            expected_size = f.get('bytes') if f.get('bytes_exact') else None
            download_file(f['url'], dest, on_progress=prog, cancel=cancel,
                          expected_size=expected_size)
            _restore_capture_mtime(dest, name)
            with lk:
                ST['completed'] += 1
            addlog('完成 ' + name)
        except Exception as e:
            if str(e) == 'cancelled':
                addlog(('自动同步已停止 ' if source == 'auto' else '已取消 ') + name)
            else:
                addlog('失败 ' + name + ':' + str(e)[:60])
        finally:
            with lk:
                ST['current'] = None
                ST['active_key'] = None
                auto_downloads.discard(key)
                cancel.clear()


def transcode_worker(name):
    out = safe_path(ENC_DIR, name + '.mp4')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    local = local_path(name)
    src_file = local or safe_path(PREVIEW_SRC_DIR, name)
    os.makedirs(os.path.dirname(src_file), exist_ok=True)
    try:
        if not os.path.exists(src_file):
            url = file_url(name)
            if not url:
                with lk: ST['transcodes'][name] = {'status': 'failed', 'msg': '无URL(先扫描文件)'}
                return
            with lk: ST['transcodes'][name] = {'status': 'downloading'}
            CAMERA_CLIENT.connect()
            item = file_info(name)
            expected_size = item.get('bytes') if item and item.get('bytes_exact') else None
            download_file(url, src_file, expected_size=expected_size)
            _restore_capture_mtime(src_file, name)
        with lk: ST['transcodes'][name] = {'status': 'encoding'}
        r = run([
            'ffmpeg', '-y', '-i', src_file, '-c:v', 'libx264', '-preset', 'veryfast',
            '-crf', '26', '-c:a', 'aac', '-movflags', '+faststart', out,
        ], 1800)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            with lk: ST['transcodes'][name] = {'status': 'done'}
            addlog('转码完成 ' + name)
        else:
            with lk: ST['transcodes'][name] = {'status': 'failed', 'msg': (r.stderr or '')[-80:]}
    except Exception as e:
        with lk: ST['transcodes'][name] = {'status': 'failed', 'msg': str(e)[:80]}
        log.warning('transcode ' + name + ':' + str(e)[:60])

def file_info(name):
    with lk:
        f = next((x for x in ST['files'] if file_key(x) == name or x['name'] == name), None)
    return dict(f) if f else None


def file_url(name):
    f = file_info(name)
    return f['url'] if f else None


@app.route('/api/transcode/status/<path:name>')
def api_tc_status(name):
    with lk:
        st = dict(ST['transcodes'].get(name, {'status': 'pending'}))
    out = safe_path(ENC_DIR, name + '.mp4')
    if os.path.exists(out):
        st['status'] = 'done'
    return jsonify(st)

@app.route('/api/transcode/<path:name>', methods=['POST'])
def api_tc_start(name):
    out = safe_path(ENC_DIR, name + '.mp4')
    if os.path.exists(out):
        return jsonify({'status': 'done'})
    with lk:
        cur = ST['transcodes'].get(name, {}).get('status')
        if cur not in ('downloading', 'encoding'):
            ST['transcodes'][name] = {'status': 'pending'}
            threading.Thread(target=transcode_worker, args=(name,), daemon=True).start()
    return jsonify({'status': 'started'})

@app.route('/play/<path:name>')
def play(name):
    out = safe_path(ENC_DIR, name + '.mp4')
    if not os.path.exists(out):
        abort(404)
    return send_file(out, mimetype='video/mp4')

@app.route('/')
def idx():
    return render_template('index.html', has_transcriber=find_spec('faster_whisper') is not None,
                           base_ready=any(m['size'] == 'base' and m['ready'] for m in _whisper_models()))

@app.route('/privacy')
def privacy_page():
    return render_template('legal.html', document='privacy')

@app.route('/terms')
def terms_page():
    return render_template('legal.html', document='terms')

@app.route('/declined')
def declined_page():
    return render_template('declined.html')

@app.route('/api/privacy', methods=['GET', 'POST'])
def api_privacy():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        if data.get('accepted') is not True:
            return jsonify({'ok': False, 'error': 'explicit_consent_required'}), 400
        with lk:
            ST['privacy_version'] = PRIVACY_VERSION
        save_settings({'privacy_version': PRIVACY_VERSION})
        load_wifi_state()
        addlog('已同意隐私政策与用户协议')
        trigger_auto_sync_check('隐私授权完成，开始自动同步检查')
    return jsonify({'ok': True, 'accepted': privacy_accepted(),
                    'version': PRIVACY_VERSION, 'privacy_url': PRIVACY_POLICY_URL,
                    'terms_url': TERMS_URL, 'declined_url': DECLINED_URL})

@app.route('/api/privacy/withdraw', methods=['POST'])
def api_privacy_withdraw():
    """撤回隐私授权：清除同意记录、访问密码、会话与本应用保存的凭据/缓存，
    应用回到首次使用状态；素材目录中的用户文件不受影响。"""
    new_secret = secrets.token_hex(32)
    with lk:
        ST['privacy_version'] = ''
        ST['wifi_password'] = None
        ST['wifi_saved'] = False
        ST['wifi_target'] = CAM_SSID
        ST['auto_sync'] = False
        SETTINGS['privacy_version'] = ''
        SETTINGS['web_secret'] = new_secret
        SETTINGS.pop('web_password', None)
    def _purge(settings):
        settings.pop('web_password', None)
        settings.pop('auto_sync', None)
        settings.pop('auto_sync_lrv', None)
        settings['privacy_version'] = ''
        settings['web_secret'] = new_secret
    rewrite_settings(_purge)
    for path in (WIFI_FILE, PICKS_FILE, PROJECTS_FILE, SCORES_FILE, TAGS_FILE,
                 SHARES_FILE, DAILY_FILE, SEM_STATE_FILE):     # 分享页、每日精选记录、语义索引进度
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            log.warning('withdraw remove:' + str(e)[:50])
    # AI 整理生成的索引（相似图哈希、语义描述）同样是素材派生出来的数据；
    # 队列清空，免得后台线程接着把索引重建回来
    try:
        with sem_lk:
            SEM_STATE['queue'] = []
            SEM_STATE['failed'] = {}
            SEM_STATE['running'] = False
    except Exception:
        pass
    shutil.rmtree(CUT_TMP_DIR, ignore_errors=True)
    # 缩略图拼图（时间轴胶片）和 thumbs 一样是素材画面的缓存，一并清掉；旧版目录也顺手带走
    for cache_dir in (THUMB_DIR, ENC_DIR, PREVIEW_SRC_DIR, LIV_DIR, SPRITE_DIR, SIMILAR_DIR, SEM_DIR):
        try:
            shutil.rmtree(cache_dir, ignore_errors=True)
            os.makedirs(cache_dir, exist_ok=True)
        except OSError as e:
            log.warning('withdraw cache:' + str(e)[:50])
    shutil.rmtree(SPRITE_DIR_LEGACY, ignore_errors=True)
    with _sprite_lk:
        _sprite_status.clear()
        _sprite_q.clear()
        _sprite_fail.clear()
    # 剪辑工作台的数据（工程、字幕、预览代理、预览工程）同样是应用自己生成的，一并清掉
    try:
        _editor_reset()
    except Exception as e:
        log.warning('withdraw editor:' + str(e)[:50])
    addlog('用户已撤回隐私授权，应用数据已清除（素材目录未动）')
    response = jsonify({'ok': True, 'declined_url': DECLINED_URL})
    response.delete_cookie(AUTH_COOKIE, path='/')
    return response

AUTH_COOKIE = 'luna_session'
AUTH_SESSION_SECONDS = 30 * 24 * 3600
AUTH_PUBLIC_PATHS = {'/login', '/privacy', '/terms', '/declined', '/api/privacy',
                     '/api/auth-state', '/api/auth/login', '/api/auth/setup',
                     '/api/auth/logout'}

def config_auth_password():
    value = (os.environ.get('LUNA_AUTH_TOKEN') or config_value(CFG.get('web_auth_token')) or '').strip()
    return value or None

def hash_password(password, iterations=120000):
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    return 'pbkdf2$%d$%s$%s' % (iterations, salt.hex(), digest.hex())

def verify_password(password, record):
    try:
        scheme, iterations, salt_hex, digest_hex = str(record).split('$')
        if scheme != 'pbkdf2':
            return False
        digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'),
                                     bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False

def auth_password_set():
    return bool(config_auth_password() or SETTINGS.get('web_password'))

def check_web_password(password):
    configured = config_auth_password()
    if configured:
        return hmac.compare_digest(str(password), configured)
    record = SETTINGS.get('web_password')
    return bool(record) and verify_password(password, record)

def web_secret():
    secret = SETTINGS.get('web_secret')
    if secret:
        return str(secret)
    secret = os.urandom(32).hex()
    save_settings({'web_secret': secret})
    SETTINGS['web_secret'] = secret
    return secret

def session_signature(expires):
    return hmac.new(web_secret().encode(), ('%d' % expires).encode(), hashlib.sha256).hexdigest()

def session_cookie_value():
    expires = int(time.time()) + AUTH_SESSION_SECONDS
    return '%d.%s' % (expires, session_signature(expires))

def session_valid():
    value = request.cookies.get(AUTH_COOKIE, '')
    if '.' not in value:
        return False
    expires, _, signature = value.partition('.')
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return hmac.compare_digest(session_signature(int(expires)), signature)

def attach_session(response):
    response.set_cookie(AUTH_COOKIE, session_cookie_value(), max_age=AUTH_SESSION_SECONDS,
                        httponly=True, samesite='Lax', secure=TLS_ENABLED, path='/')
    return response

@app.route('/login')
def login_page():
    return render_template('login.html')

@app.route('/api/auth-state')
def api_auth_state():
    return jsonify({'password_set': auth_password_set(), 'authenticated': session_valid(),
                    'managed_by_config': bool(config_auth_password()),
                    'wifi_guidance': WIFI_GUIDANCE})

@app.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    if not auth_password_set():
        return jsonify({'ok': False, 'error': 'password_not_set'}), 400
    data = request.get_json(silent=True) or {}
    if not check_web_password(str(data.get('password') or '')):
        addlog('Web 登录失败：密码错误')
        return jsonify({'ok': False, 'error': 'invalid_password'}), 401
    addlog('Web 登录成功')
    return attach_session(jsonify({'ok': True}))

@app.route('/api/auth/setup', methods=['POST'])
def api_auth_setup():
    if config_auth_password():
        return jsonify({'ok': False, 'error': 'password_managed_by_config'}), 400
    if SETTINGS.get('web_password'):
        return jsonify({'ok': False, 'error': 'password_already_set'}), 400
    data = request.get_json(silent=True) or {}
    password = str(data.get('password') or '')
    if len(password) < 4 or password != str(data.get('confirm') or ''):
        return jsonify({'ok': False, 'error': 'invalid_password'}), 400
    record = hash_password(password)
    save_settings({'web_password': record})
    SETTINGS['web_password'] = record
    addlog('Web 访问密码已设置')
    return attach_session(jsonify({'ok': True}))

@app.route('/api/auth/logout', methods=['POST'])
def api_auth_logout():
    response = jsonify({'ok': True})
    response.delete_cookie(AUTH_COOKIE, path='/')
    return response

@app.before_request
def require_web_auth():
    if request.path in AUTH_PUBLIC_PATHS or request.path.startswith('/share/'):
        return None
    if request.path in AUTH_PUBLIC_PATHS or request.path.startswith('/static/'):
        return None
    if session_valid():
        return None
    if request.path == '/':
        return redirect('/login')
    return jsonify({'ok': False, 'error': 'authentication_required'}), 401

@app.before_request
def require_privacy_consent():
    public_paths = {'/', '/privacy', '/terms', '/declined', '/api/privacy', '/api/state'} | AUTH_PUBLIC_PATHS
    if request.path in public_paths or request.path.startswith('/static/') \
            or request.path.startswith('/share/'):
        return None
    if not privacy_accepted():
        return jsonify({'ok': False, 'error': 'privacy_consent_required'}), 451
    return None

@app.route('/api/state')
def api_state():
    accepted = privacy_accepted()
    if accepted:
        load_wifi_state()
        refresh_wifi_backend()
    with lk:
        return jsonify({'connected': ST['connected'] if accepted else False,
            'wifi_conn': ST['wifi_conn'] if accepted else False,
            'wifi_current': ST['wifi_current'] if accepted else '',
            'wifi_saved': ST['wifi_saved'] if accepted else False,
            'file_count': len(ST['files']) if accepted else 0,
            'queue_len': len(ST['queue']) if accepted else 0,
            'current': ST['current'] if accepted else None,
            'completed': ST['completed'] if accepted else 0,
            'log': ST['log'][-12:] if accepted else [],
            'camera_ssid': CAM_SSID if accepted else '',
            'wifi_iface': IFACE if accepted else None,
            'wifi_backend': WIFI_BACKEND, 'wifi_control': accepted and wifi.can_control(),
            'wifi_guidance': WIFI_GUIDANCE,
            'wifi_target': ST['wifi_target'] if accepted else '',
            'wifi_has_password': accepted and bool(ST['wifi_password'] or DEF_PW),
            'download_dir': DLDIR if accepted else '',
            'auto_sync': ST['auto_sync'], 'auto_interval': AUTO_INTERVAL,
            'auto_sync_lrv': ST['auto_sync_lrv'],
            'last_auto_sync': ST['last_auto_sync'],
            'privacy_accepted': accepted, 'privacy_version': PRIVACY_VERSION,
            'lib_rev': ST['lib_rev'] if accepted else 0})

@app.route('/api/auto-sync', methods=['POST'])
def api_auto_sync():
    data = request.json or {}
    with lk:
        if 'enabled' in data:
            enabled = bool_value(data.get('enabled'))
            ST['auto_sync'] = enabled
        else:
            enabled = ST['auto_sync']
        if 'include_lrv' in data:
            include_lrv = bool_value(data.get('include_lrv'), True)
            ST['auto_sync_lrv'] = include_lrv
        else:
            include_lrv = ST['auto_sync_lrv']
    if 'include_lrv' in data:
        save_settings({'auto_sync_lrv': include_lrv})
    if 'enabled' in data:
        save_settings({'auto_sync': enabled})
    stopped = (0, False)
    if 'enabled' in data and not enabled:
        stopped = stop_auto_sync_downloads()
        detail = []
        if stopped[0]:
            detail.append('移除队列 ' + str(stopped[0]) + ' 个')
        if stopped[1]:
            detail.append('正在停止当前自动下载')
        addlog('自动同步已关闭' + (': ' + '，'.join(detail) if detail else ''))
    elif 'enabled' in data:
        addlog('自动同步已开启')
        cam_fail_clear()                       # 不用等上一次失败留下的退避
    if 'include_lrv' in data:
        addlog('自动同步 LRV 已' + ('开启' if include_lrv else '关闭'))
    if 'enabled' in data and enabled:
        trigger_auto_sync_check('自动同步已开启，开始检查')
    return jsonify({'ok': True, 'auto_sync': enabled, 'auto_sync_lrv': include_lrv,
                    'removed': stopped[0], 'cancelled': stopped[1]})

@app.route('/api/wifi/scan')
def wifi_scan():
    if STORE_WIFI_LOCKED:
        return jsonify({'nets': [], 'current': '', 'camera_ssid': CAM_SSID,
                        'wifi_iface': IFACE, 'wifi_backend': WIFI_BACKEND,
                        'error': '商店版不提供应用内 Wi-Fi 管理，请在系统设置中连接相机'}), 403
    refresh_wifi_backend(start_wpa=True)
    if not wifi.can_control():
        return jsonify({'nets': [], 'current': '', 'camera_ssid': CAM_SSID,
                        'wifi_iface': IFACE, 'wifi_backend': WIFI_BACKEND,
                        'error': '当前为手动连接模式'}), 503
    if not IFACE:
        return jsonify({'nets': [], 'current': '', 'camera_ssid': CAM_SSID,
                        'wifi_iface': None, 'wifi_backend': WIFI_BACKEND,
                        'error': '未检测到无线网卡'}), 503
    stdout, _ = _triggered_scan()
    nets = []; seen = set()
    for line in stdout.splitlines():
        parts = line.split(':')
        if len(parts) < 2:
            continue
        ssid = parts[0]
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        secure = len(parts) > 2 and parts[2].strip().lower() not in ('', 'no', '--')
        nets.append({'ssid': ssid, 'signal': parts[1] if len(parts) > 1 else '',
                     'secure': 'yes' if secure else 'no',
                     'is_camera': is_camera_ssid(ssid)})
    with lk:
        ST['wifi_current'] = current_ssid()
    return jsonify({'nets': nets, 'current': ST['wifi_current'],
                    'camera_ssid': CAM_SSID, 'wifi_iface': IFACE,
                    'wifi_backend': WIFI_BACKEND})

@app.route('/api/wifi/connect', methods=['POST'])
def wifi_connect():
    if STORE_WIFI_LOCKED:
        return jsonify({'ok': False, 'msg': '商店版不提供应用内 Wi-Fi 管理，请在系统设置中连接相机'}), 403
    refresh_wifi_backend(start_wpa=True)
    if not wifi.can_control():
        return jsonify({'ok': False, 'msg': '当前为手动连接模式'}), 400
    data = request.json or {}
    ssid = data.get('ssid', '').strip(); pw = data.get('password', '')
    remember = data.get('remember', False)
    if not ssid:
        return jsonify({'ok': False, 'msg': '请输入 SSID'}), 400
    with lk:
        ST['wifi_target'] = ssid; ST['wifi_password'] = pw; ST['wifi_conn'] = True
    if remember:
        save_wifi(ssid, pw)
    def bg():
        try:
            if try_connect(ssid, pw) and is_camera_ssid(ssid):
                refresh()
                trigger_auto_sync_check('Luna WiFi 已连接，开始自动同步检查')
        finally:
            with lk:
                ST['wifi_conn'] = False
    threading.Thread(target=bg, daemon=True).start()
    return jsonify({'ok': True})

@app.route('/api/wifi/forget', methods=['POST'])
def wifi_forget():
    if STORE_WIFI_LOCKED:
        return jsonify({'ok': False, 'msg': '商店版不提供应用内 Wi-Fi 管理'}), 403
    try:
        if os.path.exists(WIFI_FILE):
            os.remove(WIFI_FILE)
        with lk:
            ST['wifi_saved'] = False; ST['wifi_target'] = CAM_SSID; ST['wifi_password'] = None
        addlog('已清除记住的WiFi')
    except Exception as e:
        log.warning('forget:' + str(e)[:50])
    return jsonify({'ok': True})

@app.route('/api/files')
def api_files():
    ok = refresh()
    with lk:
        files = list(ST['files']) if ok else []
    return jsonify({'connected': ok, 'items': files})

@app.route('/api/local-files')
def api_local_files():
    return jsonify({'items': local_items()})

def load_picks():
    try:
        with open(PICKS_FILE) as picks_file:
            data = json.load(picks_file)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_picks(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(PICKS_FILE, 'w') as picks_file:
            json.dump(data, picks_file, ensure_ascii=False)
        os.chmod(PICKS_FILE, 0o600)
    except Exception as e:
        log.warning('save_picks:' + str(e)[:60])

@app.route('/api/picks', methods=['GET'])
def api_picks_get():
    with picks_lk:
        return jsonify({'picks': load_picks()})

@app.route('/api/picks', methods=['POST'])
def api_picks_set():
    data = request.json or {}
    rel = str(data.get('path') or '')
    mark = str(data.get('mark') or '')
    if not rel:
        return jsonify({'ok': False, 'error': 'path_required'}), 400
    if mark not in ('keep', 'reject', ''):
        return jsonify({'ok': False, 'error': 'invalid_mark'}), 400
    with picks_lk:
        picks = load_picks()
        if mark:
            picks[rel] = {'mark': mark, 'ts': int(time.time())}
        else:
            picks.pop(rel, None)
        save_picks(picks)
    return jsonify({'ok': True, 'mark': mark})

@app.route('/api/picks/clear', methods=['POST'])
def api_picks_clear():
    with picks_lk:
        save_picks({})
    return jsonify({'ok': True})

def load_tags():
    try:
        with open(TAGS_FILE) as tags_file:
            data = json.load(tags_file)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_tags(data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(TAGS_FILE, 'w') as tags_file:
            json.dump(data, tags_file, ensure_ascii=False)
        os.chmod(TAGS_FILE, 0o600)
    except Exception as e:
        log.warning('save_tags:' + str(e)[:60])

def _clean_tag_name(raw):
    """Normalize one user-supplied tag; None when invalid."""
    name = str(raw or '').strip()
    if not name or len(name) > 24:
        return None
    if any(ord(ch) < 32 for ch in name) or any(ch in name for ch in '/\\#"\''):
        return None
    return name

def _tag_counts(tags):
    counts = {}
    for names in tags.values():
        for n in names:
            counts[n] = counts.get(n, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

@app.route('/api/tags')
def api_tags_list():
    with tags_lk:
        counts = _tag_counts(load_tags())
    return jsonify({'tags': [{'name': n, 'count': c} for n, c in counts]})

@app.route('/api/tags/assign', methods=['POST'])
def api_tags_assign():
    data = request.json or {}
    files = [str(x) for x in (data.get('files') or []) if str(x)]
    adds = []
    removes = []
    for raw in (data.get('add') or []):
        name = _clean_tag_name(raw)
        if not name:
            return jsonify({'ok': False, 'error': 'invalid_tag'}), 400
        if name not in adds:
            adds.append(name)
    for raw in (data.get('remove') or []):
        name = _clean_tag_name(raw)
        if not name:
            return jsonify({'ok': False, 'error': 'invalid_tag'}), 400
        if name not in removes:
            removes.append(name)
    overlap = set(adds) & set(removes)
    if overlap:
        return jsonify({'ok': False, 'error': 'conflict', 'tags': sorted(overlap)}), 400
    if not files or len(files) > 500:
        return jsonify({'ok': False, 'error': 'files_required'}), 400
    with tags_lk:
        tags = load_tags()
        loc = local_files()
        for rel in files:
            if rel not in loc:
                continue
            names = [n for n in tags.get(rel, []) if n not in removes]
            for n in adds:
                if n not in names:
                    names.append(n)
            if names:
                tags[rel] = names
            else:
                tags.pop(rel, None)
        save_tags(tags)
    return jsonify({'ok': True})

@app.route('/api/tags/delete', methods=['POST'])
def api_tags_delete():
    data = request.json or {}
    name = _clean_tag_name(data.get('name'))
    if not name:
        return jsonify({'ok': False, 'error': 'invalid_tag'}), 400
    with tags_lk:
        tags = load_tags()
        changed = False
        for rel in [k for k, v in tags.items() if name in v]:
            names = [n for n in tags[rel] if n != name]
            if names:
                tags[rel] = names
            else:
                tags.pop(rel)
            changed = True
        if changed:
            save_tags(tags)
    return jsonify({'ok': True})

@app.route('/api/picks/export', methods=['POST'])
def api_picks_export():
    """Copy keep-marked files into a subfolder of the download directory."""
    data = request.json or {}
    folder = str(data.get('folder') or '').strip()
    if not folder or len(folder) > 80 or any(ch in folder for ch in '/\\') or folder in ('.', '..'):
        return jsonify({'ok': False, 'error': 'invalid_folder'}), 400
    enhance = data.get('enhance')
    if isinstance(enhance, dict):
        pass  # opts dict forwarded as-is
    else:
        enhance = bool_value(enhance)
    watermark_text = data.get('watermark') if isinstance(data.get('watermark'), dict) else str(data.get('watermark') or '').strip()
    with picks_lk:
        picks = load_picks()
    keepers = [rel for rel, meta in picks.items()
               if isinstance(meta, dict) and meta.get('mark') == 'keep']
    dest_dir = safe_path(DLDIR, folder)
    os.makedirs(dest_dir, exist_ok=True)
    exported = missing = 0
    for rel in sorted(keepers):
        src = local_path(rel)
        if not src:
            missing += 1
            continue
        dst = safe_path(dest_dir, os.path.basename(src))
        if os.path.exists(dst):
            dst = safe_path(dest_dir, rel.replace('/', '_'))
        try:
            if _process_for_export(src, dst, enhance, watermark_text) == 'processed':
                exported += 1
            else:
                exported += 1
        except OSError as e:
            log.warning('picks export ' + rel + ':' + str(e)[:60])
            missing += 1
    addlog('导出入选 ' + str(exported) + ' 个文件到 ' + folder)
    return jsonify({'ok': True, 'exported': exported, 'missing': missing,
                    'folder': folder})

# ---------------- albums / projects / auto-select ----------------

def _load_json_file(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, (dict, list)) else {}
    except Exception:
        return {}

def _save_json_file(path, data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        # atomic replace: a concurrent reader must never see a truncated file
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception as e:
        log.warning('save ' + os.path.basename(path) + ':' + str(e)[:60])

def load_projects():
    data = _load_json_file(PROJECTS_FILE)
    return data if isinstance(data, dict) else {}

def save_projects(data):
    _save_json_file(PROJECTS_FILE, data)

AUTO = {'running': False, 'done': 0, 'total': 0, 'results': {}, 'recommended': [], 'blurry': []}
EDIT = {'running': False, 'phase': '', 'done': 0, 'total': 0, 'error': '', 'output': ''}
CCTASK = {'running': False, 'phase': '', 'done': 0, 'total': 0, 'error': '', 'output': '',
          'engine': ''}
concat_lk = threading.Lock()

def _concat_engine_binary():
    """Concat 无头引擎路径：设置显式指定 > 常见安装位置 > PATH。"""
    return detect_engine(str(SETTINGS.get('concat_engine_path') or '').strip() or None)
edit_job_lk = threading.Lock()
auto_lk = threading.Lock()

def _dhash(image, size=8):
    small = image.convert('L').resize((size + 1, size), Image.LANCZOS)
    pixels = list(small.getdata())
    bits = 0
    for row in range(size):
        for col in range(size):
            if pixels[row * (size + 1) + col] < pixels[row * (size + 1) + col + 1]:
                bits |= 1 << (row * size + col)
    return bits

def _dhash_distance(a, b):
    return bin(a ^ b).count('1')

def _find_blurry(entries):
    """Flag low-quality shots relative to the batch: an absolute score bar
    plus a per-batch adaptive sharpness bar (0.3x the best photo's edge
    energy), so one-off soft shots get caught without false-flagging whole
    albums shot in flat light."""
    if not entries:
        return []
    max_sharp = max(item['sharp'] for item in entries)
    sharp_bar = max(4.0, max_sharp * 0.3)
    return [item['path'] for item in entries
            if item['score'] < 40 or item['sharp'] < sharp_bar]

def _analyze_image(path):
    """Local technical quality score (0-100) plus metrics. Pure PIL."""
    img = Image.open(path)
    img = img.convert('RGB')
    img.thumbnail((640, 640), Image.BILINEAR)
    gray = img.convert('L')
    edges = gray.filter(ImageFilter.FIND_EDGES)
    edge_stat = ImageStat.Stat(edges)
    sharp = edge_stat.stddev[0]
    hist = gray.histogram()
    total = sum(hist) or 1
    dark = sum(hist[:8]) / total
    bright = sum(hist[248:]) / total
    mean_l = ImageStat.Stat(gray).mean[0]
    std_l = ImageStat.Stat(gray).stddev[0]
    hsv = img.convert('HSV')
    sat_mean = ImageStat.Stat(hsv.split()[1]).mean[0]
    expo_penalty = max(0.0, dark - 0.06) * 400 + max(0.0, bright - 0.06) * 400
    sharp_s = max(0.0, min(100.0, sharp * 2.2))
    mean_penalty = max(0.0, 90 - mean_l) * 0.6 + max(0.0, mean_l - 195) * 0.6
    expo_s = max(0.0, min(100.0, 100 - expo_penalty - mean_penalty))
    contrast_s = max(0.0, min(100.0, std_l * 1.8))
    sat_s = max(0.0, min(100.0, 100 - max(0.0, 25 - sat_mean) * 1.5 - max(0.0, sat_mean - 190) * 0.4))
    score = round(0.40 * sharp_s + 0.30 * expo_s + 0.20 * contrast_s + 0.10 * sat_s, 1)
    return {'score': score, 'sharp': round(sharp, 1), 'exposure': round(expo_s, 1),
            'contrast': round(contrast_s, 1), 'saturation': round(sat_mean, 1),
            'dhash': _dhash(img)}

def _cluster_hashes(entries, max_distance=6):
    """Greedy burst clustering: near-duplicate hashes share a cluster."""
    clusters = []
    for item in entries:
        placed = False
        for cluster in clusters:
            if _dhash_distance(item['dhash'], cluster['dhash']) <= max_distance:
                item['cluster'] = cluster['id']
                placed = True
                break
        if not placed:
            clusters.append({'id': len(clusters), 'dhash': item['dhash']})
            item['cluster'] = clusters[-1]['id']
    return clusters

def _autoselect_worker(paths):
    try:
        entries = []
        for idx, rel in enumerate(paths):
            src = local_path(rel)
            if not src or rel.upper().endswith('.DNG') or not rel.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.insp')):
                continue
            try:
                metrics = _analyze_image(src)
                metrics['path'] = rel
                entries.append(metrics)
            except Exception as e:
                log.warning('autoselect ' + rel + ':' + str(e)[:60])
            with auto_lk:
                AUTO['done'] = idx + 1
        _cluster_hashes(entries)
        best_of_cluster = {}
        for item in entries:
            cid = item['cluster']
            if cid not in best_of_cluster or item['score'] > best_of_cluster[cid]['score']:
                best_of_cluster[cid] = item
        results = {}
        for item in entries:
            results[item['path']] = {k: item[k] for k in
                                     ('score', 'sharp', 'exposure', 'contrast',
                                      'saturation', 'cluster')}
        # batch-normalize scores to 40-98 for better visual discrimination
        all_scores = [r['score'] for r in results.values()]
        if len(all_scores) > 1:
            lo, hi = min(all_scores), max(all_scores)
            if hi > lo:
                for r in results.values():
                    r['score'] = round(40 + (r['score'] - lo) / (hi - lo) * 58, 1)
        # recommendation bar: batch-adaptive (mean + 0.5σ of normalized scores,
        # floored at 60) so a uniformly decent batch still surfaces only the
        # strongest shots instead of rubber-stamping ~90% of it
        mean_s = sum(all_scores) / max(1, len(all_scores))
        std_s = (sum((s - mean_s) ** 2 for s in all_scores) / max(1, len(all_scores))) ** 0.5
        bar = max(60.0, mean_s + 0.5 * std_s)
        recommended = sorted({item['path'] for item in best_of_cluster.values()
                              if results[item['path']]['score'] >= bar})
        blurry = _find_blurry(entries)
        for item in entries:
            if item['path'] in results and results[item['path']]['score'] < 55:
                if item['path'] not in blurry:
                    blurry.append(item['path'])
        with auto_lk:
            AUTO['results'] = dict(sorted(results.items(),
                                          key=lambda kv: -kv[1]['score']))
            AUTO['recommended'] = recommended
            AUTO['running'] = False
        addlog('自动选片完成：分析 ' + str(len(results)) + ' 张，推荐 ' + str(len(recommended)) + ' 张')
    except Exception as e:
        log.warning('autoselect worker:' + str(e)[:80])
        with auto_lk:
            AUTO['running'] = False

@app.route('/api/autoselect/start', methods=['POST'])
def api_autoselect_start():
    data = request.json or {}
    paths = [str(x) for x in (data.get('paths') or []) if str(x)]
    if not paths:
        return jsonify({'ok': False, 'error': 'paths_required'}), 400
    with auto_lk:
        if AUTO['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        AUTO.update({'running': True, 'done': 0, 'total': len(paths),
                     'results': {}, 'recommended': [], 'blurry': []})
    threading.Thread(target=_autoselect_worker, args=(paths,), daemon=True).start()
    return jsonify({'ok': True, 'total': len(paths)})

@app.route('/api/autoselect/status')
def api_autoselect_status():
    with auto_lk:
        return jsonify({'running': AUTO['running'], 'done': AUTO['done'],
                        'total': AUTO['total'], 'results': AUTO['results'],
                        'recommended': AUTO['recommended'], 'blurry': AUTO['blurry']})

@app.route('/api/autoselect/apply', methods=['POST'])
def api_autoselect_apply():
    data = request.json or {}
    paths = [str(x) for x in (data.get('paths') or []) if str(x)]
    with picks_lk:
        picks = load_picks()
        now = int(time.time())
        for rel in paths:
            picks[rel] = {'mark': 'keep', 'ts': now}
        save_picks(picks)
    addlog('自动选片推荐已应用为入选 ' + str(len(paths)) + ' 个')
    return jsonify({'ok': True, 'applied': len(paths)})

@app.route('/api/projects', methods=['GET'])
def api_projects_get():
    with alb_lk:
        projects = load_projects()
    return jsonify({'projects': projects})

@app.route('/api/projects', methods=['POST'])
def api_projects_create():
    data = request.json or {}
    name = str(data.get('name') or '').strip()
    files = [str(x) for x in (data.get('files') or []) if str(x)]
    parent = str(data.get('parent') or '')
    if not name or len(name) > 60:
        return jsonify({'ok': False, 'error': 'invalid_name'}), 400
    with alb_lk:
        projects = load_projects()
        if parent and parent not in projects:
            return jsonify({'ok': False, 'error': 'invalid_parent'}), 400
        pid = 'p%d' % int(time.time() * 1000)
        # two projects created in the same millisecond must not collide
        while pid in projects:
            pid = 'p%d_%s' % (int(time.time() * 1000), secrets.token_hex(2))
        projects[pid] = {'name': name, 'files': sorted(set(files)),
                         'created': int(time.time()), 'parent': parent}
        save_projects(projects)
    addlog('新建项目「' + name + '」（' + str(len(files)) + ' 个文件）')
    return jsonify({'ok': True, 'id': pid, 'name': name})

@app.route('/api/projects/cover', methods=['POST'])
def api_projects_cover():
    data = request.json or {}
    pid = str(data.get('id') or '')
    cover = str(data.get('file') or '')
    if not pid:
        return jsonify({'ok': False, 'error': 'invalid_args'}), 400
    with alb_lk:
        projects = load_projects()
        if pid not in projects:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        if cover:
            projects[pid]['cover'] = cover
        else:
            projects[pid].pop('cover', None)
        save_projects(projects)
    return jsonify({'ok': True, 'cover': cover})

def _haversine_km(lat1, lon1, lat2, lon2):
    import math
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))

@app.route('/api/projects/auto-gps', methods=['POST'])
def api_projects_auto_gps():
    """Add every local photo whose EXIF GPS falls within radius_km of the
    given center into the project; remembers the rule for re-runs."""
    data = request.json or {}
    pid = str(data.get('id') or '')
    try:
        lat = float(data.get('lat'))
        lng = float(data.get('lng'))
        radius = float(data.get('radius_km') or 50)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'invalid_coords'}), 400
    if not -90 <= lat <= 90 or not -180 <= lng <= 180 or not 0.1 <= radius <= 1000:
        return jsonify({'ok': False, 'error': 'invalid_coords'}), 400
    with alb_lk:
        projects = load_projects()
        if pid not in projects:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        members = set(projects[pid]['files'])
        added = 0
        loc = local_files()
        scanned = 0
        for rel, info in sorted(loc.items()):
            name = os.path.basename(rel)
            if not name.lower().endswith(('.jpg', '.jpeg')):
                continue
            scanned += 1
            if scanned > 4000:
                break
            if rel in members:
                continue
            gps = _read_gps(info['path'])
            if not gps:
                continue
            if _haversine_km(lat, lng, gps['lat'], gps['lon']) <= radius:
                members.add(rel)
                added += 1
        projects[pid]['files'] = sorted(members)
        projects[pid]['gps_rule'] = {'lat': lat, 'lng': lng, 'radius_km': radius}
        save_projects(projects)
    addlog('项目按位置归入：加入 %d 个文件' % added)
    return jsonify({'ok': True, 'added': added, 'total': len(projects[pid]['files'])})

@app.route('/api/projects/delete', methods=['POST'])
def api_projects_delete():
    pid = str((request.json or {}).get('id') or '')
    with alb_lk:
        projects = load_projects()
        removed = projects.pop(pid, None)
        if removed is None:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        children = [k for k, v in projects.items() if str(v.get('parent') or '') == pid]
        if children:
            projects[pid] = removed
            return jsonify({'ok': False, 'error': 'has_children',
                            'children': len(children)}), 400
        save_projects(projects)
    return jsonify({'ok': True})

@app.route('/api/projects/rename', methods=['POST'])
def api_projects_rename():
    data = request.json or {}
    pid = str(data.get('id') or '')
    name = str(data.get('name') or '').strip()
    if not pid or not name or len(name) > 60:
        return jsonify({'ok': False, 'error': 'invalid_name'}), 400
    with alb_lk:
        projects = load_projects()
        if pid not in projects:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        projects[pid]['name'] = name
        save_projects(projects)
    return jsonify({'ok': True})

@app.route('/api/projects/add', methods=['POST'])
def api_projects_add():
    data = request.json or {}
    pid = str(data.get('id') or '')
    files = [str(x) for x in (data.get('files') or []) if str(x)]
    if not pid or not files:
        return jsonify({'ok': False, 'error': 'invalid_args'}), 400
    with alb_lk:
        projects = load_projects()
        if pid not in projects:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        projects[pid]['files'] = sorted(set(projects[pid]['files']) | set(files))
        save_projects(projects)
    return jsonify({'ok': True, 'count': len(projects[pid]['files'])})

@app.route('/api/projects/remove', methods=['POST'])
def api_projects_remove():
    data = request.json or {}
    pid = str(data.get('id') or '')
    files = [str(x) for x in (data.get('files') or []) if str(x)]
    if not pid or not files:
        return jsonify({'ok': False, 'error': 'invalid_args'}), 400
    with alb_lk:
        projects = load_projects()
        if pid not in projects:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        projects[pid]['files'] = sorted(set(projects[pid]['files']) - set(files))
        save_projects(projects)
    return jsonify({'ok': True, 'count': len(projects[pid]['files'])})

# ---------------- mini export / collage / share / xmp / stats / gps / daily best ----------------

def _auto_levels(img, clip=0.005):
    gray = img.convert('L')
    hist = gray.histogram()
    total = sum(hist) or 1
    lo, acc = 0, 0
    while lo < 255 and acc < total * clip:
        acc += hist[lo]
        lo += 1
    hi, acc = 255, 0
    while hi > 0 and acc < total * clip:
        acc += hist[hi]
        hi -= 1
    if hi - lo < 10:
        return img
    lut = [max(0, min(255, int((i - lo) * 255 / max(1, hi - lo)))) for i in range(256)]
    return img.point(lut * 3)

def _gray_world(img):
    stat = ImageStat.Stat(img)
    means = stat.mean
    avg = sum(means) / 3
    if avg <= 0:
        return img
    gains = [max(0.8, min(1.25, avg / m)) if m > 0 else 1.0 for m in means]
    channels = []
    for ch, gain in zip(img.split(), gains):
        channels.append(ch.point(lambda i, g=gain: min(255, int(i * g))))
    return Image.merge('RGB', channels)

def _detect_skew(img):
    """Estimate horizon skew in degrees by locating the dominant dark->bright
    transition per column on a downscaled grayscale copy and least-squares
    fitting a line through those transition rows. Returns degrees in [-8, 8]
    (positive = horizon rises to the right) or None when no coherent horizon
    is found (too few columns with a single dominant transition)."""
    small = img.convert('L').resize((200, max(2, int(200 * img.height / img.width))))
    w, h = small.size
    px = small.load()

    # global dark/bright threshold: midpoint of the 10th/90th percentiles
    hist = [0] * 256
    for y in range(h):
        for x in range(w):
            hist[px[x, y]] += 1
    total = sum(hist) or 1
    def pct(p):
        acc = 0
        for i, c in enumerate(hist):
            acc += c
            if acc >= total * p:
                return i
        return 255
    lo_v, hi_v = pct(0.1), pct(0.9)
    if hi_v - lo_v < 60:
        return None  # too flat to have a horizon
    mid = (lo_v + hi_v) // 2
    dark_to_bright = hi_v > lo_v

    ys = []
    for x in range(w):
        edge_y = None
        if dark_to_bright:
            run = 0
            for y in range(h):
                run = run + 1 if px[x, y] > mid else 0
                if run >= 2:
                    edge_y = y - 1
                    break
        else:
            run = 0
            for y in range(h):
                run = run + 1 if px[x, y] < mid else 0
                if run >= 2:
                    edge_y = y - 1
                    break
        if edge_y is not None:
            ys.append((x, edge_y))
    if len(ys) < w * 0.5:
        return None
    # least squares fit y = a*x + b
    n = len(ys)
    sx = sum(p[0] for p in ys)
    sy = sum(p[1] for p in ys)
    sxx = sum(p[0] * p[0] for p in ys)
    sxy = sum(p[0] * p[1] for p in ys)
    denom = n * sxx - sx * sx
    if not denom:
        return None
    a = (n * sxy - sx * sy) / denom
    # consistency: at least 60% of transition columns must sit near the line,
    # otherwise the scene's transitions are scattered (no real horizon)
    b = (sy - a * sx) / n
    near = sum(1 for p in ys if abs(p[1] - (a * p[0] + b)) < h * 0.06)
    if near < len(ys) * 0.6:
        return None
    skew = math.degrees(math.atan(a))
    if abs(skew) > 8:
        return None
    return skew


def _straighten(img, skew):
    """Rotate by -skew and crop away the widened borders."""
    if not skew or abs(skew) < 0.15:
        return img
    rotated = img.rotate(skew, resample=Image.BICUBIC, expand=False,
                         fillcolor=img.getpixel((2, 2)))
    w, h = rotated.size
    rad = math.radians(abs(skew))
    crop_x = int(h * math.sin(rad))
    crop_y = int(w * math.sin(rad))
    left, top = 0, 0
    right, bottom = w, h
    if crop_x * 2 < w * 0.25:
        left, right = crop_x, w - crop_x
    if crop_y * 2 < h * 0.25:
        top, bottom = crop_y, h - crop_y
    return rotated.crop((left, top, right, bottom))


def _denoise(img, strength=1):
    """Edge-preserving-ish denoise: median then mild sharpen to restore
    detail. strength 1 light / 2 strong (stronger adds a pre-blur pass)."""
    if strength >= 2:
        img = img.filter(ImageFilter.MedianFilter(5))
    else:
        img = img.filter(ImageFilter.MedianFilter(3))
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=40, threshold=3))


def _hdr_feel(img):
    """Pseudo-HDR shadow lift. A coarse 7x7 grid measures local luminance and
    derives a multiplicative gain (clamped 1.0-1.8, only dark tiles get
    lifted); the gain field is bilinearly resized to full size and applied as
    out = img + img*(gain-1) — true blacks stay black, midtone shadows lift,
    no seams, highlights untouched."""
    w, h = img.size
    gw, gh = 7, 7
    target = 118
    small = img.convert('L').resize((gw, gh))
    spx = small.load()
    mask = Image.new('L', (gw, gh))
    mpx = mask.load()
    for gy in range(gh):
        for gx in range(gw):
            mean = spx[gx, gy]
            gain = 1.0 if mean >= target else min(1.8, target / max(8.0, mean))
            mpx[gx, gy] = min(255, int((gain - 1.0) * 255))
    gmask = mask.resize((w, h), Image.BILINEAR)
    base = img.convert('RGB')
    boosted = ImageChops.multiply(base, Image.merge('RGB', (gmask, gmask, gmask)))
    return ImageChops.add(base, boosted)


def _vignette_fix(img, strength=0.35):
    """Radial gain compensation for lens vignette via a spatial white blend:
    corners get lifted toward white by strength*d^2, center untouched."""
    w, h = img.size
    cx, cy = w / 2.0, h / 2.0
    maxd = math.hypot(cx, cy) or 1.0
    small_w = max(2, w // 4)
    small_h = max(2, h // 4)
    mask = Image.new('L', (small_w, small_h))
    mpx = mask.load()
    for y in range(small_h):
        dy = y * h / small_h - cy
        for x in range(small_w):
            dx = x * w / small_w - cx
            d = math.hypot(dx, dy) / maxd
            mpx[x, y] = min(255, int(255 * strength * d * d))
    mask = mask.resize((w, h), Image.BILINEAR)
    white = Image.new('RGB', (w, h), (255, 255, 255))
    return Image.composite(white, img.convert('RGB'), mask)


def _temperature(img, warmth):
    """warmth in [-50..50]: negative cooler, positive warmer."""
    if not warmth:
        return img
    r_gain = 1.0 + warmth / 200.0
    b_gain = 1.0 - warmth / 200.0
    r, g, b = img.split()
    r = r.point(lambda i: min(255, int(i * r_gain)))
    b = b.point(lambda i: min(255, int(i * b_gain)))
    return Image.merge('RGB', (r, g, b))


_PRESETS = {
    'standard': {},
    'vivid':    {'saturation': 1.25, 'contrast': 1.12},
    'soft':     {'saturation': 0.92, 'contrast': 0.9, 'levels_clip': 0.008},
    'mono':     {'mono': True, 'contrast': 1.1},
}


def _enhance(img, opts=None):
    """One-tap quality fix pipeline. opts keys (all optional):
    preset(standard|vivid|soft|mono), warmth(-50..50), vignette(bool),
    denoise(0|1|2), hdr(bool), straighten(bool), levels_clip(float).
    Legacy _enhance(img) keeps working as standard."""
    opts = opts or {}
    preset = _PRESETS.get(str(opts.get('preset') or 'standard'), {})
    levels_clip = float(opts.get('levels_clip', preset.get('levels_clip', 0.005)))
    skew = _detect_skew(img) if opts.get('straighten') else None
    if skew:
        img = _straighten(img, skew)
    if opts.get('denoise'):
        img = _denoise(img, int(opts.get('denoise') or 1))
    img = _gray_world(img)
    img = _auto_levels(img, clip=levels_clip)
    if opts.get('hdr'):
        img = _hdr_feel(img)
    if opts.get('vignette'):
        img = _vignette_fix(img)
    img = _temperature(img, int(opts.get('warmth') or 0))
    saturation = float(opts.get('saturation', preset.get('saturation', 1.0)))
    if abs(saturation - 1.0) > 0.01:
        img = ImageEnhance.Color(img).enhance(saturation)
    contrast = float(opts.get('contrast', preset.get('contrast', 1.0)))
    if abs(contrast - 1.0) > 0.01:
        img = ImageEnhance.Contrast(img).enhance(contrast)
    if preset.get('mono') or opts.get('mono'):
        img = img.convert('L').convert('RGB')
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=3))

def _watermark_font(size):
    for cand in (
        '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        '/System/Library/Fonts/PingFang.ttc',
        '/System/Library/Fonts/STHeiti Light.ttc',
        'C:/Windows/Fonts/msyh.ttc',
    ):
        if os.path.exists(cand):
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()

def _watermark(img, text, opts=None):
    """Text watermark with position/opacity/size/shadow/tile options.
    opts keys: pos(br|bl|tr|tl|center), opacity(20-100), size(2-5),
    shadow(bool), tile(bool). Defaults match the legacy look."""
    opts = opts or {}
    pos_name = str(opts.get('pos') or 'br')
    opacity = max(15, min(100, int(opts.get('opacity') or 80)))
    size_k = max(2, min(5, int(opts.get('size') or 3)))
    shadow = opts.get('shadow', True)
    tile = bool(opts.get('tile'))

    scale_factor = {2: 64, 3: 36, 4: 24, 5: 16}[size_k]
    font = _watermark_font(max(18, img.width // scale_factor))
    stroke_w = max(1, img.width // 900) if shadow else 0

    # render text into its own RGBA layer, then composite with opacity
    layer = Image.new('RGBA', img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    margin = max(12, img.width // 40)
    alpha = int(255 * opacity / 100)
    color = (255, 255, 255, alpha)
    stroke_fill = (0, 0, 0, alpha) if shadow else None

    def draw_one(x, y):
        draw.text((x - bbox[0], y - bbox[1]), text, fill=color, font=font,
                  stroke_width=stroke_w, stroke_fill=stroke_fill)

    if tile:
        step_x = tw + max(60, img.width // 6)
        step_y = th + max(60, img.height // 6)
        tilt = opts.get('tilt', 24)
        big = Image.new('RGBA', (img.width * 2, img.height * 2), (0, 0, 0, 0))
        big_draw = ImageDraw.Draw(big)
        row = 0
        y = -th
        while y < big.height:
            x = -(step_x if row % 2 else 0)
            while x < big.width:
                big_draw.text((x - bbox[0], y - bbox[1]), text, fill=color,
                              font=font, stroke_width=stroke_w, stroke_fill=stroke_fill)
                x += step_x
            y += step_y
            row += 1
        big = big.rotate(tilt, resample=Image.BICUBIC, expand=False)
        cx, cy = big.width // 2 - img.width // 2, big.height // 2 - img.height // 2
        layer = big.crop((cx, cy, cx + img.width, cy + img.height))
    else:
        if pos_name == 'center':
            pos = ((img.width - tw) // 2, (img.height - th) // 2)
        else:
            px = img.width - tw - margin if 'r' in pos_name else margin
            py = img.height - th - margin if 'b' in pos_name else margin
            pos = (px, py)
        draw_one(pos[0], pos[1])

    img = img.convert('RGBA')
    img = Image.alpha_composite(img, layer)
    return img.convert('RGB')

def _parse_wm_opts(watermark_text):
    """Accepts 'text' or {'text':..,'opts':{...}}; returns (text, opts)."""
    if isinstance(watermark_text, dict):
        return str(watermark_text.get('text') or ''), (watermark_text.get('opts') or {})
    return str(watermark_text or ''), {}


def _process_for_export(src, dst, enhance, watermark_text):
    wm_text, wm_opts = _parse_wm_opts(watermark_text)
    if isinstance(enhance, dict):
        enhance_opts = enhance
        enhance_on = bool(enhance_opts) or bool_value(enhance.get('enabled', True))
    else:
        enhance_opts = {}
        enhance_on = bool(enhance)
    if enhance_on or wm_text:
        img = None
        if src.lower().endswith('.dng'):
            dec = _decode_bayer_dng(src, 3000)
            if dec is not None:
                img = dec
        if img is None:
            img = Image.open(src)
        if img.mode != 'RGB':
            img = img.convert('RGB')
        if enhance_on:
            img = _enhance(img, enhance_opts if isinstance(enhance_opts, dict) else {})
        if wm_text:
            img = _watermark(img, wm_text, wm_opts)
        img.save(dst, 'JPEG', quality=92)
        return 'processed'
    shutil.copy2(src, dst)
    return 'copied'

def _keep_paths():
    with picks_lk:
        picks = load_picks()
    return sorted(rel for rel, meta in picks.items()
                  if isinstance(meta, dict) and meta.get('mark') == 'keep')

def _mini_image(src, dst, long_edge, quality, enhance=False, watermark_text=''):
    img = Image.open(src)
    if img.mode != 'RGB':
        img = img.convert('RGB')
    w, h = img.size
    scale = long_edge / max(w, h)
    if scale < 1:
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    if enhance:
        img = _enhance(img)
    if watermark_text:
        img = _watermark(img, watermark_text)
    img.save(dst, 'JPEG', quality=quality)

@app.route('/api/export/mini', methods=['POST'])
def api_export_mini():
    """Export keep-marked photos in a WeChat-friendly size, zipped."""
    data = request.json or {}
    folder = str(data.get('folder') or '精选-朋友圈').strip()
    long_edge = int(data.get('size') or 2048)
    quality = int(data.get('quality') or 85)
    if not folder or len(folder) > 60 or any(ch in folder for ch in '/\\') or folder in ('.', '..'):
        return jsonify({'ok': False, 'error': 'invalid_folder'}), 400
    long_edge = max(480, min(4096, long_edge))
    quality = max(50, min(95, quality))
    enhance = bool_value(data.get('enhance'))
    watermark_text = str(data.get('watermark') or '').strip()
    keepers = _keep_paths()
    dest_dir = safe_path(DLDIR, folder)
    os.makedirs(dest_dir, exist_ok=True)
    exported = missing = 0
    for rel in keepers:
        src = local_path(rel)
        if not src or not rel.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.insp')):
            missing += 1
            continue
        dst = safe_path(dest_dir, os.path.basename(src))
        if os.path.exists(dst):
            dst = safe_path(dest_dir, rel.replace('/', '_'))
        try:
            _mini_image(src, dst, long_edge, quality, enhance, watermark_text)
            exported += 1
        except OSError as e:
            log.warning('mini export ' + rel + ':' + str(e)[:60])
            missing += 1
    zip_path = ''
    if exported and data.get('zip', True):
        zip_base = safe_path(DLDIR, folder)
        zip_path = shutil.make_archive(zip_base, 'zip', dest_dir)
        zip_path = os.path.basename(zip_path)
    addlog('朋友圈导出 ' + str(exported) + ' 张（长边 ' + str(long_edge) + 'px）')
    return jsonify({'ok': True, 'exported': exported, 'missing': missing,
                    'folder': folder, 'zip': zip_path})

@app.route('/api/picks/xmp', methods=['POST'])
def api_picks_xmp():
    """Write photography-standard XMP sidecars for keep/reject marks."""
    data = request.json or {}
    folder = str(data.get('folder') or 'xmp').strip()
    if not folder or len(folder) > 60 or any(ch in folder for ch in '/\\') or folder in ('.', '..'):
        return jsonify({'ok': False, 'error': 'invalid_folder'}), 400
    with picks_lk:
        picks = load_picks()
    dest_dir = safe_path(DLDIR, folder)
    os.makedirs(dest_dir, exist_ok=True)
    written = 0
    for rel, meta in sorted(picks.items()):
        if not isinstance(meta, dict) or meta.get('mark') not in ('keep', 'reject'):
            continue
        src = local_path(rel)
        if not src:
            continue
        rating = 5 if meta['mark'] == 'keep' else 1
        label = 'Keep' if meta['mark'] == 'keep' else 'Reject'
        base = os.path.basename(src)
        xmp = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
               ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
               '  <rdf:Description rdf:about=""\n'
               '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
               '    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"\n'
               '    xmp:Rating="%d"\n'
               '    xmp:Label="%s"\n'
               '    photoshop:Headline="Luna Sync pick"/>\n'
               ' </rdf:RDF>\n'
               '</x:xmpmeta>\n') % (rating, label)
        dst = safe_path(dest_dir, base + '.xmp')
        with open(dst, 'w') as xmp_file:
            xmp_file.write(xmp)
        written += 1
    addlog('导出 XMP 标记 ' + str(written) + ' 个')
    return jsonify({'ok': True, 'written': written, 'folder': folder})

@app.route('/api/picks/export/download', methods=['POST'])
def api_picks_export_download():
    """Kept photos as a browser-download zip; honors enhance/watermark."""
    data = request.json or {}
    paths = [str(x) for x in (data.get('paths') or []) if str(x)][:500]
    if not paths:
        return jsonify({'ok': False, 'error': 'paths_required'}), 400
    enhance = data.get('enhance')
    if not isinstance(enhance, dict):
        enhance = bool_value(enhance)
    wm = data.get('watermark') if isinstance(data.get('watermark'), dict) else str(data.get('watermark') or '')
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as z:
        for rel in paths:
            src_path = local_path(rel)
            if not src_path:
                continue
            base = os.path.basename(src_path)
            if enhance or wm:
                try:
                    img = None
                    if base.lower().endswith('.dng'):
                        dec = _decode_bayer_dng(src_path, 3000)
                        if dec is not None:
                            img = dec
                    if img is None:
                        img = Image.open(src_path)
                    if img.mode != 'RGB':
                        img = img.convert('RGB')
                    if enhance:
                        img = _enhance(img, enhance if isinstance(enhance, dict) else {})
                    if wm:
                        wm_text, wm_opts = _parse_wm_opts(wm)
                        img = _watermark(img, wm_text, wm_opts)
                    out = io.BytesIO()
                    out_name = base if base.lower().endswith(('.jpg', '.jpeg')) else base + '.jpg'
                    img.save(out, 'JPEG', quality=92)
                    z.writestr(out_name, out.getvalue())
                    count += 1
                    continue
                except Exception as e:
                    log.warning('export-dl ' + rel + ':' + str(e)[:60])
            z.write(src_path, base)
            count += 1
    if not count:
        return jsonify({'ok': False, 'error': 'no_files'}), 400
    buf.seek(0)
    addlog('浏览器下载导出 ' + str(count) + ' 个')
    return send_file(buf, mimetype='application/zip', as_attachment=True,
                     download_name='luna-export-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))

@app.route('/api/picks/xmp/download', methods=['POST'])
def api_picks_xmp_download():
    """XMP sidecars as a browser download (zip), not a server-side folder."""
    with picks_lk:
        picks = load_picks()
    buf = io.BytesIO()
    written = 0
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for rel, meta in sorted(picks.items()):
            if not isinstance(meta, dict) or meta.get('mark') not in ('keep', 'reject'):
                continue
            src_path = local_path(rel)
            if not src_path:
                continue
            rating = 5 if meta['mark'] == 'keep' else 1
            label = 'Keep' if meta['mark'] == 'keep' else 'Reject'
            base = os.path.basename(src_path)
            xmp = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
                   ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
                   '  <rdf:Description rdf:about=""\n'
                   '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
                   '    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"\n'
                   '    xmp:Rating="%d"\n'
                   '    xmp:Label="%s"\n'
                   '    photoshop:Headline="Luna Sync pick"/>\n'
                   ' </rdf:RDF>\n'
                   '</x:xmpmeta>\n') % (rating, label)
            z.writestr(base + '.xmp', xmp)
            written += 1
    if not written:
        return jsonify({'ok': False, 'error': 'no_marks'}), 400
    buf.seek(0)
    addlog('下载 XMP 标记 ' + str(written) + ' 个')
    return send_file(buf, mimetype='application/zip', as_attachment=True,
                     download_name='xmp-marks-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))

@app.route('/api/collage', methods=['POST'])
def api_collage():
    """Compose kept photos into a grid or strip image, fully local."""
    data = request.json or {}
    layout = str(data.get('layout') or '3x3')
    cols = 3 if layout == '3x3' else 2
    per_page = {'2x2': 4, '3x3': 9, 'strip': 6}.get(layout)
    if per_page is None:
        return jsonify({'ok': False, 'error': 'invalid_layout'}), 400
    paths = [str(x) for x in (data.get('paths') or []) if str(x)][:per_page]
    if len(paths) < 2:
        return jsonify({'ok': False, 'error': 'need_two'}), 400
    cell = 1200
    if layout == 'strip':
        cell_h = 900
        canvas = Image.new('RGB', (cell * len(paths), cell_h), (24, 30, 38))
    else:
        rows = -(-len(paths) // cols)
        canvas = Image.new('RGB', (cell * cols, cell * rows), (24, 30, 38))
    used = 0
    for idx, rel in enumerate(paths):
        src = local_path(rel)
        if not src:
            continue
        try:
            img = Image.open(src).convert('RGB')
        except Exception:
            continue
        cw = cell if layout != 'strip' else cell
        ch = cell if layout != 'strip' else cell_h
        ratio = max(cw / img.width, ch / img.height)
        img = img.resize((max(1, round(img.width * ratio)), max(1, round(img.height * ratio))),
                         Image.LANCZOS)
        left = (img.width - cw) // 2
        top = (img.height - ch) // 2
        canvas.paste(img.crop((left, top, left + cw, top + ch)),
                     ((idx % cols) * cell, (idx // cols) * (ch if layout != 'strip' else 0) if layout != 'strip' else 0))
        used += 1
    if used < 2:
        return jsonify({'ok': False, 'error': 'no_images'}), 400
    out_dir = safe_path(DLDIR, '拼图')
    os.makedirs(out_dir, exist_ok=True)
    out_name = '拼图-%s.jpg' % time.strftime('%Y%m%d-%H%M%S')
    out_path = safe_path(out_dir, out_name)
    canvas.save(out_path, 'JPEG', quality=90)
    addlog('生成拼图 ' + out_name + '（' + str(used) + ' 张，' + layout + '）')
    return jsonify({'ok': True, 'file': '拼图/' + out_name, 'used': used,
                    'layout': layout, 'width': canvas.width, 'height': canvas.height})

def _load_shares():
    data = _load_json_file(SHARES_FILE)
    return data if isinstance(data, dict) else {}

def _save_shares(data):
    _save_json_file(SHARES_FILE, data)

def _prune_shares():
    shares = _load_shares()
    now = time.time()
    changed = False
    for token in list(shares):
        expires = shares[token].get('expires', 0)
        if expires and expires < now:
            del shares[token]
            changed = True
    if changed:
        _save_shares(shares)
    return shares

@app.route('/api/share/create', methods=['POST'])
def api_share_create():
    data = request.json or {}
    paths = [str(x) for x in (data.get('paths') or []) if str(x)]
    paths = [x for x in paths if local_path(x)]
    if len(paths) < 1:
        return jsonify({'ok': False, 'error': 'paths_required'}), 400
    passcode = str(data.get('passcode') or '').strip()
    days = int(data.get('days') or 7)
    token = secrets.token_urlsafe(12)
    share = {'paths': paths,
             'created': int(time.time()),
             'expires': (int(time.time()) + days * 86400) if days > 0 else 0,
             'pass': hashlib.sha256(passcode.encode()).hexdigest() if passcode else ''}
    with alb_lk:
        shares = _prune_shares()
        shares[token] = share
        _save_shares(shares)
    addlog('创建精选分享页（' + str(len(paths)) + ' 张，口令 ' + ('开' if passcode else '关') + '）')
    return jsonify({'ok': True, 'token': token, 'count': len(paths)})

@app.route('/api/share/list')
def api_share_list():
    with alb_lk:
        shares = _prune_shares()
    return jsonify({'shares': [{'token': t, 'count': len(v.get('paths', [])),
                                'created': v.get('created', 0),
                                'expires': v.get('expires', 0),
                                'locked': bool(v.get('pass'))}
                               for t, v in shares.items()]})

@app.route('/api/share/revoke', methods=['POST'])
def api_share_revoke():
    token = str((request.json or {}).get('token') or '')
    with alb_lk:
        shares = _load_shares()
        if token not in shares:
            return jsonify({'ok': False, 'error': 'not_found'}), 404
        del shares[token]
        _save_shares(shares)
    return jsonify({'ok': True})

def _share_check(token, code):
    shares = _prune_shares()
    share = shares.get(token)
    if not share:
        return None, False
    need = share.get('pass') or ''
    if need and hashlib.sha256(str(code or '').encode()).hexdigest() != need:
        return share, False
    return share, True

@app.route('/share/<token>')
def share_page(token, code=''):
    share, ok = _share_check(token, request.args.get('code', ''))
    if not share:
        abort(404)
    if not ok:
        return render_template('share.html', token=token, locked=True,
                               count=0, items=[], code='')
    items = [{'idx': i, 'name': os.path.basename(p)}
             for i, p in enumerate(share.get('paths', []))]
    return render_template('share.html', token=token, locked=False,
                           count=len(items), items=items,
                           code=request.args.get('code', ''))

@app.route('/share/<token>/img/<int:idx>')
def share_img(token, idx):
    share, ok = _share_check(token, request.args.get('code', ''))
    if not share or not ok:
        abort(403 if share else 404)
    paths = share.get('paths', [])
    if idx < 0 or idx >= len(paths):
        abort(404)
    p = local_path(paths[idx])
    if not p:
        abort(404)
    return send_file(p, mimetype=mimetypes.guess_type(p)[0] or 'application/octet-stream',
                     conditional=True)

@app.route('/share/<token>/thumb/<int:idx>')
def share_thumb(token, idx):
    """Small cached preview for the share grid — the grid must not pull
    multi-megabyte originals through the gateway."""
    share, ok = _share_check(token, request.args.get('code', ''))
    if not share or not ok:
        abort(403 if share else 404)
    paths = share.get('paths', [])
    if idx < 0 or idx >= len(paths):
        abort(404)
    if not local_path(paths[idx]):
        abort(404)
    return thumb(paths[idx])

@app.route('/api/duplicates/scan', methods=['GET', 'POST'])
def api_duplicates_scan():
    """Group library files by SHA-256;每组保留最早一张。"""
    import hashlib as _h
    groups = {}
    seen = {}
    for rel in sorted(local_files()):
        p = local_path(rel)
        if not p or not os.path.isfile(p):
            continue
        h = _h.sha256()
        with open(p, 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                h.update(chunk)
        digest = h.hexdigest()
        if digest in seen:
            groups.setdefault(digest, {'keep': seen[digest], 'dupes': []})['dupes'].append(rel)
        else:
            seen[digest] = rel
    out = []
    for d, g in groups.items():
        if not g['dupes']:
            continue
        waste = 0
        for r in g['dupes']:
            rp = local_path(r)
            if rp and os.path.isfile(rp):
                waste += os.path.getsize(rp)
        out.append({'hash': d, 'keep': g['keep'], 'dupes': g['dupes'], 'waste': waste})
    out.sort(key=lambda x: -x['waste'])
    return jsonify({'groups': out, 'count': len(out),
                    'waste': sum(g['waste'] for g in out)})

@app.route('/api/duplicates/delete', methods=['POST'])
def api_duplicates_delete():
    """Move duplicate files to the trash folder (restorable)."""
    data = request.json or {}
    paths = [str(x) for x in (data.get('paths') or []) if str(x)][:500]
    if not paths:
        return jsonify({'ok': False, 'error': 'paths_required'}), 400
    moved = 0
    for rel in paths:
        p = local_path(rel)
        if not p or not os.path.isfile(p):
            continue
        unique = '%d_%s' % (int(time.time() * 1000000) % 1000000000, re.sub(r'[^A-Za-z0-9._-]', '_', rel))
        base = safe_path(TRASH_DIR, unique)
        os.makedirs(base, exist_ok=True)
        try:
            shutil.move(p, os.path.join(base, os.path.basename(p)))
            with open(os.path.join(base, '.trashed-at'), 'w') as stamp:
                stamp.write(rel)
            moved += 1
        except OSError:
            continue
    addlog('重复清理：移入回收站 %d 个' % moved)
    return jsonify({'ok': True, 'moved': moved})

@app.route('/api/storage/stats')
def api_storage_stats():
    months = {}
    total = 0
    for root, dirs, files in os.walk(DLDIR):
        dirs[:] = [d for d in dirs if d != '.trash']
        for f in files:
            fp = os.path.join(root, f)
            try:
                size = os.path.getsize(fp)
                mtime = os.path.getmtime(fp)
            except OSError:
                continue
            total += size
            month = time.strftime('%Y-%m', time.localtime(mtime))
            entry = months.setdefault(month, {'bytes': 0, 'count': 0})
            entry['bytes'] += size
            entry['count'] += 1
    def dir_size(path):
        size = 0
        for r, _, fs in os.walk(path):
            for f in fs:
                try:
                    size += os.path.getsize(os.path.join(r, f))
                except OSError:
                    pass
        return size
    caches = {name: dir_size(path) for name, path in (
        ('thumb', THUMB_DIR), ('encoded', ENC_DIR),
        ('liv', LIV_DIR), ('preview', PREVIEW_SRC_DIR))}
    caches['trash'] = dir_size(TRASH_DIR)
    months_list = [{'month': k, 'bytes': v['bytes'], 'count': v['count']}
                   for k, v in sorted(months.items(), reverse=True)]
    return jsonify({'total': total, 'months': months_list, 'caches': caches})

# ---------------- 视频悬停刮擦（12 帧雪碧图） ----------------
SPRITE_FRAMES = 12
# 目录带版本号：拼图规则变了就换目录，旧的按需重生成（旧目录由生成线程启动时清掉）
SPRITE_DIR = os.path.join(STATE_DIR, 'sprites-v2')
SPRITE_DIR_LEGACY = os.path.join(STATE_DIR, 'sprites')
os.makedirs(SPRITE_DIR, exist_ok=True)
_sprite_q = []
_sprite_lk = threading.Lock()
_sprite_status = {}
_sprite_fail = {}            # 最近一次生成失败的时刻（素材相对路径 → 时间戳）
# fps 滤镜要看过每一帧才能每格挑一帧，而 4K60 HEVC 软解只有每秒二三十帧：292 秒的相机素材整段解码要 10 分钟，
# 机器一忙就超过下面的超时（2026-12-01 真机日志）。超过 SPRITE_FULL_DECODE_MAX 秒的素材改成定位取关键帧
# 不超过这个时长的素材才整段解码（帧数有限）：短片的关键帧少，取出来 12 格只有一两幅画面
SPRITE_FULL_DECODE_MAX = 6.0
# 生成失败的素材过多久才重试：线程不再因为一个素材出错而退出，没有退避的话每次刷新页面都会再撞一次同一个坏文件
SPRITE_RETRY_SEC = 3600

def _video_duration(path):
    try:
        r = run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                 '-of', 'csv=p=0', path], 30)
        return float(r.stdout.strip())
    except Exception:
        return None

def _sprite_path(rel):
    return os.path.join(SPRITE_DIR, rel.replace('/', '_') + '.jpg')

def _sprite_times(dur):
    """每一格取区间中点，和 fps 滤镜的取法一致；最后一格不贴到片尾"""
    interval = max(0.02, dur / SPRITE_FRAMES * 0.98)
    return [min(max(0.0, dur - 0.05), interval * (k + 0.5)) for k in range(SPRITE_FRAMES)]

SPRITE_SEEK_LEAD = 1.0      # 取关键帧时定位点比目标时间提前多少秒


def _sprite_keyframe(src, t, out, deadline):
    """定位到 t 附近取一个关键帧。只解关键帧、不解中间的帧，所以耗时和素材多长、分辨率多高关系都不大。

    取到的是「定位点处或之后」的第一个关键帧。定位点比目标时间早 SPRITE_SEEK_LEAD 秒：相机素材的关键帧固定
    隔 2 秒一个，按目标时间直接定位会一律取到后面那一个——胶片条上每一格都比它所在的时间段晚 1~2 秒，
    时间轴上拖动时用来垫底的画面也跟着偏晚。提前 1 秒后取到的帧离目标时间不超过 1 秒，第一格就是片头的第一帧
    （2026-12-05 真机：垫图与同一时刻高清帧的平均差从 61/255 降下来）。
    t 落在最后一个关键帧之后时后面没有帧可取，往前挪一点再试；挪到片头还没有就放弃。"""
    zero_tried = False
    for back in (0.0, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0):
        tt = t - SPRITE_SEEK_LEAD - back
        left = deadline - time.time()
        if tt < 0:
            if zero_tried:
                break                       # 定位到片头也没取到：前面没有帧了
            tt, zero_tried = 0.0, True
        if left <= 0:
            return False
        try:
            r = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-ss', '%.3f' % tt,
                     '-skip_frame', 'nokey', '-i', src, '-frames:v', '1', '-update', '1',
                     '-vf', 'scale=160:-2:flags=bicubic', out], min(60, left))
        except Exception:
            return False
        if r.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 0:
            return True
        if os.path.isfile(out):
            os.remove(out)
    return False

def _sprite_by_seeks(src, dur, tmp):
    """长素材：12 个时间点各取一个关键帧，再拼成一条（4K 素材几秒钟，和素材多长无关）。
    取到的都是关键帧，相邻两格之间没有关键帧时会重复（相机素材关键帧间隔 2 秒）。没拼出来返回 False。"""
    with tempfile.TemporaryDirectory(prefix='sprite-', dir=STATE_DIR) as td:
        deadline = time.time() + 180
        got = []
        for k, t in enumerate(_sprite_times(dur)):
            out = os.path.join(td, '%02d.png' % k)
            if not _sprite_keyframe(src, t, out, deadline):
                return False
            got.append(out)
        r = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-i', os.path.join(td, '%02d.png'),
                 '-vf', 'tile=%dx1' % SPRITE_FRAMES, '-frames:v', '1', '-update', '1', tmp], 120)
        return r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0

def _sprite_generate(rel):
    st = _sprite_path(rel)
    if os.path.isfile(st) and os.path.getsize(st) > 0:
        return 'ready'
    src = local_path(rel)
    if not src or not os.path.isfile(src):
        return 'missing'
    dur = _video_duration(src)
    if not dur or dur < 1:
        return 'failed'
    tmp = st + '.tmp.jpg'
    try:
        if dur > SPRITE_FULL_DECODE_MAX and _sprite_by_seeks(src, dur, tmp):
            os.replace(tmp, st)
            return 'ready'
        # 短素材，或者定位取帧没取出来：整段解码，每格取区间中点那一帧。
        # 采样间隔留 2% 余量，保证采得满 12 帧（fps 滤镜按区间中点取帧）。以前间隔有 0.5 秒
        # 下限，6 秒以内的素材采不满，拼图右侧被黑格补位，时间轴胶片的右半边是黑的
        interval = max(0.02, dur / SPRITE_FRAMES * 0.98)
        vf = 'fps=1/%.5f,scale=160:-2:flags=bicubic,tile=%dx1' % (interval, SPRITE_FRAMES)
        r = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                 '-i', src, '-vf', vf, '-frames:v', '1', '-update', '1', tmp], 600)
        if r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, st)
            return 'ready'
        return 'failed'
    finally:
        if os.path.isfile(tmp):
            os.remove(tmp)

def _sprite_ready(rel):
    """拼图是不是现成可用。「已生成」只记在内存里，只在文件还在时算数：
    清缓存、撤回授权会把文件删掉，删了就得重新生成。"""
    return _sprite_status.get(rel) == 'ready' and os.path.isfile(_sprite_path(rel))


def _sprite_worker():
    # 上一版拼图（6 秒以内素材右侧是黑格）作废：清掉旧目录，用到时按新规则重生成
    shutil.rmtree(SPRITE_DIR_LEGACY, ignore_errors=True)
    while True:
        if not privacy_accepted():      # 已撤回授权：队列里剩的不再生成（撤回时目录已清空）
            with _sprite_lk:
                _sprite_q.clear()
            time.sleep(3)
            continue
        rel = None
        with _sprite_lk:
            if _sprite_q:
                rel = _sprite_q.pop(0)
        if rel is None:
            time.sleep(3)
            continue
        if _sprite_status.get(rel) == 'generating' or _sprite_ready(rel):
            continue
        _sprite_status[rel] = 'generating'
        try:
            _sprite_status[rel] = _sprite_generate(rel)
        except Exception as e:
            # 这一线程只有这一个：任何一条素材抛出异常（比如 ffmpeg 超时）都不能让它退出，
            # 否则之后所有缩略图条都生成不出来，直到重启（2026-12-01 真机上发生过一次）
            _sprite_status[rel] = 'failed'
            log.warning('sprite %s: %s' % (rel, str(e)[:120]))
        if _sprite_status[rel] != 'ready':
            with _sprite_lk:
                _sprite_fail[rel] = time.time()

threading.Thread(target=_sprite_worker, daemon=True).start()

def _sprite_enqueue(rel):
    if not rel.lower().endswith(('.mp4', '.mov', '.lrv')):
        return
    if os.path.isfile(_sprite_path(rel)):
        return
    with _sprite_lk:
        if rel in _sprite_q or _sprite_status.get(rel) == 'generating':
            return
        if time.time() - _sprite_fail.get(rel, 0) < SPRITE_RETRY_SEC:
            return
        _sprite_q.append(rel)
        _sprite_status[rel] = 'queued'

@app.route('/sprite/<path:name>')
def api_sprite(name):
    st = _sprite_path(name)
    if not os.path.isfile(st):
        _sprite_enqueue(name)
        return ('', 204)
    return send_file(st, mimetype='image/jpeg', conditional=True)

# ---------------- 相似素材（dhash + 颜色签名） ----------------
SIMILAR_DIR = os.path.join(STATE_DIR, 'similar')
os.makedirs(SIMILAR_DIR, exist_ok=True)
SIMILAR_CACHE = os.path.join(SIMILAR_DIR, 'hashes.json')
_similar_lk = threading.Lock()

def _img_dhash_and_color(path):
    """8x8 dhash + 4x4 mean-color signature for similarity gating."""
    with Image.open(path) as im:
        im = im.convert('RGB')
        im = im.transpose(Image.FLIP_TOP_BOTTOM) if False else im
        small = im.resize((9, 8))
        gray = small.convert('L')
        px = list(gray.getdata())
        rows = [px[i*9:(i+1)*9] for i in range(8)]
        bits = ''
        for row in rows:
            for x in range(8):
                bits += '1' if row[x] > row[x+1] else '0'
        dhash_hex = '%016x' % int(bits, 2)
        tiny = im.resize((4, 4))
        data = list(tiny.getdata())
        avg_c = tuple(sum(c[i] for c in data) // len(data) for i in range(3))
        return dhash_hex, avg_c

def _hamming(h1, h2):
    return bin(int(h1, 16) ^ int(h2, 16)).count('1')

def _color_dist(c1, c2):
    return sum(abs(a-b) for a, b in zip(c1, c2)) / 3

def _similar_index_all(force=False):
    """Lazily compute dhash+color for the whole library (cached to json)."""
    with _similar_lk:
        idx = {}
        if os.path.isfile(SIMILAR_CACHE) and not force:
            try:
                with open(SIMILAR_CACHE) as f:
                    idx = json.load(f)
            except Exception:
                idx = {}
        changed = False
        for rel in local_files():
            low = rel.lower()
            if rel in idx or not low.endswith(('.jpg', '.jpeg', '.png', '.webp')):
                continue
            src = local_path(rel)
            if not src:
                continue
            try:
                d, c = _img_dhash_and_color(src)
                idx[rel] = {'d': d, 'c': c}
                changed = True
            except Exception:
                continue
        if changed:
            with open(SIMILAR_CACHE, 'w') as f:
                json.dump(idx, f)
            os.chmod(SIMILAR_CACHE, 0o600)
        return idx

@app.route('/api/similar/<path:name>')
def api_similar(name):
    import time as _t
    t0 = _t.time()
    idx = _similar_index_all()
    target = idx.get(name)
    if not target:
        return jsonify({'error': 'no_hash_for_target'}), 404
    out = []
    for rel, d in idx.items():
        if rel == name:
            continue
        dh = _hamming(target['d'], d['d'])
        cd = _color_dist(target['c'], d['c'])
        if dh <= 12 or cd < 40:
            out.append({'path': rel, 'dhash_dist': dh, 'color_dist': round(cd, 1),
                        'score': round(max(0, 100 - (dh * 4 + cd * 0.5)), 1)})
    out.sort(key=lambda x: x['score'], reverse=True)
    out = out[:24]
    for o in out:
        o['thumb'] = '/thumb/' + o['path']
        o['name'] = os.path.basename(o['path'])
    return jsonify({'target': name, 'count': len(out), 'elapsed': round(_t.time()-t0, 2), 'similar': out})

# ---------------- END 相似素材 ----------------

# ---------------- END 视频悬停刮擦 ----------------

# ---------------- AI 语义搜索 ----------------
# 链路：缩略图 → 视觉模型生成中文描述(caption) → embedding 模型转向量 →
# 搜索时查询文本同样向量化，余弦相似度排序。这是可选功能，默认关闭：
# 服务地址必须由用户在「工具 ▸ AI 设置」里自己填（OpenAI 兼容接口），应用不带任何
# 预置地址——以前默认值是开发用的内网地址，发版不该带着。全部配置存 settings.json。

SEM_DEFAULTS = {
    'ai_semantic_enabled': False,
    'ai_vision_url': '',
    'ai_vision_model': 'qwen3-vl:2b',
    'ai_embedding_url': '',
    'ai_embedding_model': 'qwen3-embedding:0.6b',
}
SEM_FIELDS = (('ai_vision_url', '画面描述服务地址', True), ('ai_vision_model', '描述模型名', False),
              ('ai_embedding_url', '向量化服务地址', True), ('ai_embedding_model', '向量化模型名', False))
for _k, _v in SEM_DEFAULTS.items():
    SETTINGS.setdefault(_k, _v)

SEM_DIR = os.path.join(STATE_DIR, 'semantic')
for d in (SEM_DIR,):
    os.makedirs(d, exist_ok=True)

SEM_STATE_FILE = os.path.join(STATE_DIR, 'semantic_state.json')
SEM_STATE = {'queue': [], 'failed': {}, 'running': False}
sem_lk = threading.Lock()

def _load_sem_state():
    global SEM_STATE
    try:
        if os.path.exists(SEM_STATE_FILE):
            with open(SEM_STATE_FILE) as f:
                d = json.load(f)
            if isinstance(d, dict):
                SEM_STATE.update(d)
    except Exception as e:
        log.warning('load_sem_state:' + str(e)[:50])

def _save_sem_state():
    try:
        with open(SEM_STATE_FILE, 'w') as f:
            json.dump(SEM_STATE, f)
        os.chmod(SEM_STATE_FILE, 0o600)
    except Exception as e:
        log.warning('save_sem_state:' + str(e)[:50])

_load_sem_state()

def _sem_cfg():
    v_url = (SETTINGS.get('ai_vision_url') or '').strip()
    e_url = (SETTINGS.get('ai_embedding_url') or '').strip()
    # 开关开着但地址是空的（比如升级前靠着旧的默认值开的）：按未启用处理，别去请求空地址
    enabled = bool(SETTINGS.get('ai_semantic_enabled')) and bool(v_url and e_url)
    return (enabled, v_url, (SETTINGS.get('ai_vision_model') or '').strip(), e_url,
            (SETTINGS.get('ai_embedding_model') or '').strip())


def _sem_rel_paths():
    """All local image/video/raw rel paths eligible for captioning."""
    out = []
    for rel in local_files():
        low = rel.lower()
        if low.endswith(('.jpg', '.jpeg', '.png', '.webp', '.mp4', '.mov', '.insp')):
            out.append(rel)
    return sorted(out)

def _sem_caption_for(rel):
    src_path = local_path(rel) or safe_path(PREVIEW_SRC_DIR, rel)
    if not src_path or not os.path.isfile(src_path):
        thumb = os.path.join(THUMB_DIR, rel + '.jpg')
        if os.path.isfile(thumb):
            src_path = thumb
        else:
            return None
    low = rel.lower()
    if low.endswith(('.mp4', '.mov')):
        probe = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                     '-ss', '1', '-i', src_path, '-frames:v', '1',
                     '-update', '1', '-vf', 'scale=768:-2:flags=bicubic',
                     SEM_TMP_IMG], 60)
        if probe.returncode != 0 or not os.path.isfile(SEM_TMP_IMG):
            return None
        img_path = SEM_TMP_IMG
    else:
        img_path = src_path
    try:
        with Image.open(img_path) as im:
            im = im.convert('RGB')
            im.thumbnail((768, 768))
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=85)
    finally:
        if img_path == SEM_TMP_IMG and os.path.isfile(SEM_TMP_IMG):
            os.remove(SEM_TMP_IMG)
    b64 = base64.b64encode(buf.getvalue()).decode()
    enabled, v_url, v_model, e_url, e_model = _sem_cfg()
    # base64 载荷走临时文件（作为 curl 命令行参数会超 Linux 单参数 128KB 上限 → E2BIG 静默失败）
    payload = json.dumps({
        'model': v_model, 'temperature': 0, 'max_tokens': 120,
        'messages': [
            {'role': 'system', 'content': '用一句中文描述照片或视频画面的内容（场景/主体/动作/光线），不超过40字，直接给出描述。'},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': '描述这张图片'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b64}},
            ]},
        ]})
    req_path = os.path.join(SEM_DIR, 'sem_req.json')
    with open(req_path, 'w') as pf:
        pf.write(payload)
    j = run(['curl', '-s', '--max-time', '120', '-X', 'POST', v_url.rstrip('/') + '/v1/chat/completions',
             '-H', 'Content-Type: application/json',
             '-d', '@' + req_path], 150)
    try:
        os.remove(req_path)
    except OSError:
        pass
    try:
        data = json.loads(j.stdout)
        caption = data['choices'][0]['message']['content'].strip()
    except Exception:
        return None
    if not caption or len(caption) < 6:
        return None
    for chunk in (caption[i:i+3] for i in range(0, min(len(caption)-3, 60))):
        if caption.count(chunk) > len(caption) / 6:
            return None
    return caption

def _sem_embed(texts):
    enabled, v_url, v_model, e_url, e_model = _sem_cfg()
    r = run(['curl', '-s', '--max-time', '60', '-X', 'POST', e_url.rstrip('/') + '/v1/embeddings',
             '-H', 'Content-Type: application/json',
             '-d', json.dumps({'model': e_model, 'input': texts})], 90)
    data = json.loads(r.stdout)
    items = sorted(data['data'], key=lambda x: x['index'])
    return [d['embedding'] for d in items]

def _sem_load_index():
    idx_path = os.path.join(SEM_DIR, 'index.json')
    try:
        with open(idx_path) as f:
            return json.load(f)
    except Exception:
        return {}

def _sem_save_index(idx):
    idx_path = os.path.join(SEM_DIR, 'index.json')
    with open(idx_path, 'w') as f:
        json.dump(idx, f)
    os.chmod(idx_path, 0o600)

SEM_TMP_IMG = os.path.join(SEM_DIR, 'sem_tmp.jpg')
SEM_FAIL_PAUSE = 8

def _sem_worker():
    while True:
        if not privacy_accepted():      # 还没授权/已撤回：不做索引（撤回时队列已清空）
            time.sleep(5)
            continue
        item = None
        with sem_lk:
            if SEM_STATE['queue']:
                item = SEM_STATE['queue'].pop(0)
                _save_sem_state()
        if item is None:
            with sem_lk:
                if SEM_STATE['running'] or SEM_STATE['queue']:
                    SEM_STATE['running'] = False
                    _save_sem_state()
            time.sleep(5)
            continue
        rel = item['path']
        caption, emb = None, None
        # 读索引、写索引也包进来：磁盘满、索引文件损坏同样会抛异常，而这个线程退出后要重启才回来
        try:
            caption = _sem_caption_for(rel)
            if caption is None:
                raise RuntimeError('caption failed')
            emb = _sem_embed([caption])[0]
            idx = _sem_load_index()
            idx[rel] = {'caption': caption, 'embedding': emb}
            _sem_save_index(idx)
        except Exception as e:
            with sem_lk:
                fails = SEM_STATE['failed'].get(rel, 0) + 1
                SEM_STATE['failed'][rel] = fails
                if fails >= SEM_FAIL_PAUSE:
                    SEM_STATE['queue'] = []
                    _save_sem_state()
                else:
                    _save_sem_state()
            log.warning('sem %s (%d): %s' % (rel, fails, str(e)[:60]))
            time.sleep(2)
            continue
        with sem_lk:
            SEM_STATE['failed'].pop(rel, None)
            _save_sem_state()

threading.Thread(target=_sem_worker, daemon=True).start()

@app.route('/api/semantic/settings', methods=['GET', 'POST'])
def api_semantic_settings():
    if request.method == 'POST':
        data = request.json or {}
        allowed = {'ai_semantic_enabled', 'ai_vision_url', 'ai_vision_model',
                   'ai_embedding_url', 'ai_embedding_model'}
        update = {k: data[k] for k in allowed if k in data}
        for k in allowed - {'ai_semantic_enabled'}:
            if k in update:
                update[k] = str(update[k] or '').strip()
        # 要启用，就得两个服务都填全：启用后素材缩小图会发到这两个地址，不能靠默认值兜底
        if update.get('ai_semantic_enabled', SETTINGS.get('ai_semantic_enabled')):
            for key, label, is_url in SEM_FIELDS:
                value = update.get(key, SETTINGS.get(key)) or ''
                if not value:
                    return jsonify({'ok': False, 'error': '请填写' + label}), 400
                if is_url and not re.match(r'^https?://[^\s]+$', value):
                    return jsonify({'ok': False, 'error': label + '要以 http:// 或 https:// 开头'}), 400
        if update:
            save_settings(update)
            SETTINGS.update(update)
    with settings_lk2():
        enabled = bool(SETTINGS.get('ai_semantic_enabled'))
        return jsonify({'enabled': enabled,
                        'ai_vision_url': SETTINGS.get('ai_vision_url'),
                        'ai_vision_model': SETTINGS.get('ai_vision_model'),
                        'ai_embedding_url': SETTINGS.get('ai_embedding_url'),
                        'ai_embedding_model': SETTINGS.get('ai_embedding_model')})

def settings_lk2():
    class _N:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return _N()

@app.route('/api/semantic/status')
def api_semantic_status():
    enabled, v_url, v_model, e_url, e_model = _sem_cfg()
    with sem_lk:
        queued = len(SEM_STATE['queue'])
        failed = dict(SEM_STATE['failed'])
        running = SEM_STATE['running']
    idx = _sem_load_index()
    total = len(_sem_rel_paths())
    return jsonify({'enabled': enabled, 'indexed': len(idx), 'total': total,
                    'queued': queued, 'failed': len(failed), 'running': running,
                    'urls': {'vision': v_url, 'embedding': e_url}})

@app.route('/api/semantic/scan', methods=['POST'])
def api_semantic_scan():
    enabled, v_url, v_model, e_url, e_model = _sem_cfg()
    if not enabled or not v_url or not e_url:
        return jsonify({'ok': False, 'error': 'semantic_disabled'}), 400
    with sem_lk:
        if SEM_STATE['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        idx = _sem_load_index()
        missing = [rel for rel in _sem_rel_paths() if rel not in idx]
        if SEM_STATE['queue']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        SEM_STATE['queue'] = [{'path': rel} for rel in missing]
        SEM_STATE['running'] = True
        _save_sem_state()
    return jsonify({'ok': True, 'queued': len(missing), 'indexed': len(idx)})

@app.route('/api/semantic/reset-failed', methods=['POST'])
def api_semantic_reset_failed():
    with sem_lk:
        SEM_STATE['failed'] = {}
        idx = _sem_load_index()
        queued_paths = {q['path'] for q in SEM_STATE['queue']}
        missing = [rel for rel in _sem_rel_paths()
                   if rel not in idx and rel not in queued_paths]
        for rel in missing:
            SEM_STATE['queue'].append({'path': rel})
        if missing and not SEM_STATE['running']:
            SEM_STATE['running'] = True
        _save_sem_state()
    return jsonify({'ok': True, 'requeued': len(missing)})

def _cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if na and nb else 0.0

@app.route('/api/semantic/search')
def api_semantic_search():
    q = (request.args.get('q') or '').strip()
    limit = max(1, min(100, int(request.args.get('limit', 60))))
    if not q:
        return jsonify({'results': []})
    enabled, v_url, v_model, e_url, e_model = _sem_cfg()
    if not e_url:
        return jsonify({'error': 'semantic_disabled'}), 400
    try:
        q_emb = _sem_embed([q])[0]
    except Exception as e:
        return jsonify({'error': str(e)[:120]}), 502
    idx = _sem_load_index()
    scored = []
    for rel, d in idx.items():
        emb = d.get('embedding')
        if not emb:
            continue
        scored.append((_cos(q_emb, emb), rel, d.get('caption', '')))
    scored.sort(key=lambda x: -x[0])
    out = []
    for score, rel, caption in scored[:limit]:
        if rel not in local_files():
            continue
        out.append({'path': rel, 'name': os.path.basename(rel),
                    'caption': caption, 'score': round(score, 4),
                    'thumb': '/thumb/' + rel})
    return jsonify({'query': q, 'results': out})



# ---------------- END AI 语义搜索 ----------------

def _read_gps(path):
    """Best-effort GPS extraction; returns {} when unavailable.
    Handles both Image.Exif (get_ifd) and plain-dict _getexif return shapes;
    rationals arrive as tuples OR IFDRational depending on Pillow internals."""
    try:
        img = Image.open(path)
        raw = getattr(img, '_getexif', lambda: None)() or {}
        gps = raw.get_ifd(34853) if hasattr(raw, 'get_ifd') else raw.get(34853)
        if not gps:
            return {}

        def as_float(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        def to_deg(val, ref):
            # degrees/minutes/seconds; entries may be tuples, lists or IFDRational
            try:
                items = list(val) if isinstance(val, (tuple, list)) else None
                if items is None or len(items) != 3:
                    return None
                deg = as_float(items[0]) or 0.0
                deg += (as_float(items[1]) or 0.0) / 60.0
                deg += (as_float(items[2]) or 0.0) / 3600.0
                if deg == 0:
                    return None
                return -deg if str(ref).strip().upper() in ('S', 'W') else deg
            except Exception:
                return None

        lat = to_deg(gps.get(2), gps.get(1, 'N'))
        lon = to_deg(gps.get(4), gps.get(3, 'E'))
        if lat is None or lon is None:
            return {}
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return {}
        return {'lat': round(lat, 6), 'lon': round(lon, 6)}
    except Exception:
        return {}

@app.route('/api/gps/scan', methods=['POST'])
def api_gps_scan():
    paths = [str(x) for x in (request.json or {}).get('paths') or []]
    out = {}
    for rel in paths:
        src = local_path(rel)
        if not src:
            continue
        gps = _read_gps(src)
        if gps:
            out[rel] = gps
    return jsonify({'gps': out})

@app.route('/api/settings/daily-best', methods=['GET'])
def api_daily_best_get():
    return jsonify(_daily_settings())

@app.route('/api/settings/daily-best', methods=['POST'])
def api_daily_best_set():
    data = request.json or {}
    save_settings({'daily_best': bool_value(data.get('enabled')),
                   'daily_best_time': str(data.get('time') or '03:00')})
    addlog('每日精选 ' + ('开启，时间 ' + str(data.get('time')) if bool_value(data.get('enabled')) else '关闭'))
    return jsonify({'ok': True, **_daily_settings()})

@app.route('/api/camera/status')
def api_camera_status():
    reachable = cam_on()
    return jsonify({'reachable': reachable, 'storage': None,
                    'supported': False})

DAILY_FILE = os.path.join(STATE_DIR, 'dailybest.json')
DAILY_WORKER_STARTED = False

def _daily_settings():
    settings = load_settings()
    return {'enabled': bool_value(settings.get('daily_best'), False),
            'time': str(settings.get('daily_best_time') or '03:00')}

def _daily_best_run():
    date_key = time.strftime('%Y-%m-%d')
    paths = [rel for rel in local_files()
             if rel.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.insp'))]
    if not paths:
        return
    global AUTO
    with auto_lk:
        if AUTO['running']:
            return
        AUTO.update({'running': True, 'done': 0, 'total': len(paths),
                     'results': {}, 'recommended': [], 'blurry': []})
    _autoselect_worker(paths)
    with auto_lk:
        recommended = list(AUTO['recommended'])
    if not recommended:
        addlog('每日精选：今日无推荐')
        return
    dest_dir = safe_path(DLDIR, os.path.join('今日精选', date_key))
    os.makedirs(dest_dir, exist_ok=True)
    copied = 0
    for rel in recommended:
        src = local_path(rel)
        if not src:
            continue
        try:
            shutil.copy2(src, safe_path(dest_dir, os.path.basename(src)))
            copied += 1
        except OSError:
            pass
    addlog('每日精选 ' + date_key + '：已复制 ' + str(copied) + ' 张推荐到 今日精选/' + date_key)

def _daily_best_worker():
    while True:
        try:
            conf = _daily_settings()
            if conf['enabled'] and privacy_accepted():
                last = ''
                data = _load_json_file(DAILY_FILE)
                if isinstance(data, dict):
                    last = str(data.get('last', ''))
                today = time.strftime('%Y-%m-%d')
                now = time.strftime('%H:%M')
                if last != today and now >= conf['time']:
                    if wifi_on_target() and cam_on():
                        refresh()
                    _daily_best_run()
                    _save_json_file(DAILY_FILE, {'last': today})
        except Exception as e:
            log.warning('daily best:' + str(e)[:60])
        time.sleep(60)

# ---------------- auto-cut (auto edit montage) ----------------

CUT_TMP_DIR = os.path.join(STATE_DIR, 'autocut_tmp')
MUSIC_DIR_NAME = '音乐'
CUT_FADE = 0.5

def _video_core(name):
    """Strip camera prefix and extension: VID_20260703_112717_233.mp4 -> 20260703_112717_233"""
    base = os.path.basename(name)
    core = base.rsplit('.', 1)[0]
    if core[:4].upper() in ('VID_', 'IMG_', 'LRV_'):
        core = core[4:]
    return core

def _find_lrv(rel):
    core = _video_core(rel)
    if not core:
        return None
    for cand in local_files():
        if cand.lower().endswith('.lrv') and _video_core(cand) == core:
            return cand
    return None

# 画面分析整段解码的耗时预算（秒）。fps 滤镜要看过每一帧才能每秒挑一帧：4K60 HEVC 软解每秒只有二三十帧，
# 一条 292 秒的相机素材要解 10 分钟，最后超时、被整段跳过（2026-12-05 真机实测）。估算超过预算的视频
# 改成只解关键帧来采样（相机素材每 2 秒一个关键帧）
MOTION_DECODE_BUDGET_SEC = 20
MOTION_DECODE_MPX_PER_SEC = 250        # i5-1235U 软解 4K HEVC 的实测吞吐（百万像素 / 秒）


def _video_shape(path):
    """(每秒帧数, 宽, 高)；读不到返回 None。"""
    try:
        r = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                 'stream=avg_frame_rate,width,height', '-of', 'json', path], 30)
        # 按字段名取：csv 输出的列顺序不跟请求走
        st = (json.loads(r.stdout).get('streams') or [{}])[0]
        num, _, den = str(st.get('avg_frame_rate') or '').partition('/')
        fps = (float(num) / float(den)) if (den and float(den)) else (float(num or 0))
        return fps, int(st.get('width') or 0), int(st.get('height') or 0)
    except Exception:
        return None


def _motion_decode_seconds(src):
    """整段解码这条视频大概要几秒；估不出来按 0 算（不贵）。"""
    dur = _video_duration(src)
    shape = _video_shape(src)
    if not dur or not shape or not shape[0] or not shape[1]:
        return 0
    return dur * shape[0] * shape[1] * shape[2] / 1e6 / MOTION_DECODE_MPX_PER_SEC


def _motion_keyframes(src, frames_dir):
    """只解关键帧：读一遍文件就出图，不解中间的帧。返回取到的帧数（0 = 没取到）。"""
    pattern = os.path.join(frames_dir, 'f_%04d.jpg')
    for opt in (['-fps_mode', 'vfr'], ['-vsync', 'vfr']):      # 老版本的 ffmpeg 只认 -vsync
        try:
            r = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-skip_frame', 'nokey', '-i', src,
                     '-vf', 'scale=256:-2'] + opt + ['-q:v', '6', pattern], 900)
        except Exception:
            return 0
        n = sum(1 for f in os.listdir(frames_dir) if f.endswith('.jpg'))
        if r.returncode == 0 and n:
            return n
    return 0


def _motion_profile(src, tmp_dir, tag):
    """Per-second motion scores + scene-cut seconds for one video, from 256px-wide frames.

    通常是每秒一帧；整段解码太慢的视频（长片的 4K60 HEVC）改成只取关键帧，再把分数摊回每秒一格。"""
    frames_dir = os.path.join(tmp_dir, 'f' + tag)
    os.makedirs(frames_dir, exist_ok=True)
    step = 1                     # 相邻两张采样画面隔几秒
    if _motion_decode_seconds(src) > MOTION_DECODE_BUDGET_SEC:
        n, dur = _motion_keyframes(src, frames_dir), _video_duration(src)
        if n >= 4 and dur:
            step = max(1, int(round(dur / n)))
        else:
            for f in os.listdir(frames_dir):
                if f.endswith('.jpg'):
                    os.remove(os.path.join(frames_dir, f))
    if step == 1:
        run(['ffmpeg', '-y', '-i', src, '-vf', 'fps=1,scale=256:-2',
             '-q:v', '6', os.path.join(frames_dir, 'f_%04d.jpg')], 600)
    frames = sorted(f for f in os.listdir(frames_dir) if f.endswith('.jpg'))
    scores, cuts = [], []
    prev = None
    # 采样间隔越大，相邻两张画面差得越多（实测隔 2 秒比隔 1 秒高两三成）：切镜的阈值按间隔等比放大，
    # 判定结果才和每秒一帧时一致。不放大的话走动、摇镜都会被当成切镜
    cut_thr = 42 * (1.25 ** math.log2(step))
    for f in frames:
        img = Image.open(os.path.join(frames_dir, f)).convert('L')
        if prev is not None:
            diff = ImageStat.Stat(ImageChops.difference(img, prev)).mean[0]
            scores.append(diff)
            if diff > cut_thr:
                cuts.append(len(scores))
        prev = img
    # a scene cut's diff is the shot change itself, not motion: neutralize it
    for c in cuts:
        if 0 < c - 1 < len(scores):
            scores[c - 1] = 0.0
    if step > 1:
        scores = [v for v in scores for _ in range(step)]
        cuts = [c * step for c in cuts]
    shutil.rmtree(frames_dir, ignore_errors=True)
    return scores, cuts

def _pick_highlights(scores, cuts, window=4, max_segments=2):
    n = len(scores)
    if n == 0:
        return []
    if n <= window + 1:
        return [{'start': 0, 'dur': max(2.0, float(n))}]
    smooth = []
    for i in range(n):
        seg = scores[max(0, i - 1):i + 2]
        smooth.append(sum(seg) / len(seg))
    windows = []
    raw_windows = []
    for i in range(0, n - window + 1):
        raw_mean = sum(scores[i:i + window]) / window
        seg_score = sum(smooth[i:i + window]) / window
        if any(i + 1 <= c <= i + window - 1 for c in cuts):
            continue
        windows.append((seg_score, i))
        raw_windows.append((raw_mean, i))
    windows.sort(reverse=True)
    raw_best = max((r for r, _ in raw_windows), default=0)
    floor = raw_best * 0.3
    raw_by_pos = {i: r for r, i in raw_windows}
    picked = []
    for seg_score, i in windows:
        if raw_by_pos.get(i, 0) < floor:
            continue
        if all(i + window <= st or i >= st + du for st, du in picked):
            picked.append((float(i), float(window)))
            if len(picked) >= max_segments:
                break
    picked.sort()
    return [{'start': st, 'dur': min(du, float(n - st))} for st, du in picked]

def _video_highlight_segments(rel, tmp_dir, tag):
    """Analyze one video (LRV proxy preferred) -> highlight segments."""
    src = local_path(rel)
    if not src:
        return []
    lrv_rel = _find_lrv(rel)
    analysis_src = (local_path(lrv_rel) if lrv_rel else None) or src
    scores, cuts = _motion_profile(analysis_src, tmp_dir, str(abs(hash(rel)) % 100000))
    return [{'src': rel, 'start': seg['start'], 'dur': seg['dur']}
            for seg in _pick_highlights(scores, cuts)]

def _plan_montage(video_segs, photo_rels, target):
    """Interleave video highlights and photos chronologically, trim to target."""
    photos = list(photo_rels)[:12]
    plan = []
    used_photos = 0
    remaining = float(target)
    for seg in sorted(video_segs, key=lambda x: (x['start'], x['src'])):
        dur = min(seg['dur'], 5.0, max(2.0, remaining))
        if dur < 2.0:
            break
        plan.append({'kind': 'video', 'src': seg['src'],
                     'start': seg['start'], 'dur': dur})
        remaining -= dur
        if used_photos < len(photos) and remaining > 3.0:
            plan.append({'kind': 'photo', 'src': photos[used_photos], 'dur': 3.0})
            used_photos += 1
            remaining -= 3.0
        if remaining <= 2.0:
            break
    while used_photos < len(photos) and sum(p['dur'] for p in plan) + 3.0 <= target + 1.0:
        plan.append({'kind': 'photo', 'src': photos[used_photos], 'dur': 3.0})
        used_photos += 1
    return plan

def _has_audio(src):
    probe = run(['ffprobe', '-v', 'error', '-select_streams', 'a',
                 '-show_entries', 'stream=index', '-of', 'csv=p=0', src], 30)
    return probe.returncode == 0 and bool(probe.stdout.strip())

def _render_montage(plan, music_rel, out_path, progress_cb=None):
    """Assemble the montage: video highlights + Ken Burns photos joined by
    xfade transitions; optional music track replaces segment audio."""
    fade = CUT_FADE if len(plan) > 1 else 0
    cmd = ['ffmpeg', '-y']
    for idx, p in enumerate(plan):
        if p['kind'] == 'video':
            src = local_path(p['src'])
            cmd += ['-ss', '%.2f' % p['start'], '-t', '%.2f' % p['dur'], '-i', src]
        else:
            cmd += ['-loop', '1', '-t', '%.2f' % p['dur'], '-i', local_path(p['src'])]
    if music_rel:
        music_src = safe_path(DLDIR, music_rel)
        if os.path.isfile(music_src):
            cmd += ['-i', music_src]
        else:
            music_rel = ''
    # visual chain (always): every segment normalized, then xfade joins
    vparts = []
    for i, p in enumerate(plan):
        if p['kind'] == 'video':
            vparts.append('[%d:v]scale=1920:1080:force_original_aspect_ratio=increase,'
                          'crop=1920:1080,fps=30,format=yuv420p,setsar=1[v%d]' % (i, i))
        else:
            # zoompan is incompatible with xfade downstream; use a slow
            # crop pan instead (output size stays constant, xfade-safe).
            # cover-scale first: -2 style scaling leaves ultra-wide sources
            # (2:1 equirect) shorter than the crop target
            drift = 40 if i % 2 == 0 else -40
            vparts.append("[%d:v]scale=2200:1238:force_original_aspect_ratio=increase,"
                          "crop=2200:1238,"
                          "crop=1920:1080:x='(iw-ow)/2%+.0f*t':y='(ih-oh)/2',"
                          "fps=30,format=yuv420p,setsar=1[v%d]"
                          % (i, drift, i))
    graph = ';'.join(vparts)
    vprev = 'v0'
    if len(plan) > 1:
        offsets = []
        acc = 0.0
        for p in plan[:-1]:
            acc += p['dur'] - fade
            offsets.append(acc)
        for i in range(1, len(plan)):
            vout = 'vx%d' % i
            graph += ';[{}][{}]xfade=transition=fade:duration={:.2f}:offset={:.2f}[{}]'.format(
                vprev, 'v%d' % i, fade, offsets[i - 1], vout)
            vprev = vout
    graph += ';[%s]format=yuv420p[vout]' % vprev
    # audio: music track if provided, otherwise mix of segment audio/silence.
    # the graph must be finished BEFORE it is referenced in cmd below —
    # appending to the string after cmd captured it silently drops the chain
    maps = ['-map', '[vout]']
    out_opts = []
    if music_rel:
        total = sum(p['dur'] for p in plan) - fade * (len(plan) - 1)
        maps += ['-map', '%d:a' % len(plan)]
        out_opts += ['-t', '%.2f' % total]
    elif len(plan) == 1:
        if plan[0]['kind'] == 'video' and _has_audio(local_path(plan[0]['src'])):
            maps += ['-map', '0:a']
        else:
            cmd += ['-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo']
            maps += ['-map', '1:a']
    else:
        aparts = []
        for i, p in enumerate(plan):
            if p['kind'] == 'video' and _has_audio(local_path(p['src'])):
                aparts.append('[%d:a]aresample=44100,aformat=channel_layouts=stereo,'
                              'atrim=0:%.2f[a%d]' % (i, p['dur'], i))
            else:
                aparts.append('aevalsrc=0:c=stereo:s=44100:d=%.2f[a%d]'
                              % (p['dur'], i))
        graph += ';' + ';'.join(aparts)
        aprev = 'a0'
        for i in range(1, len(plan)):
            graph += ';[{}][{}]acrossfade=d={:.2f}[{}]'.format(
                aprev, 'a%d' % i, fade, 'ax%d' % i)
            aprev = 'ax%d' % i
        maps += ['-map', '[%s]' % aprev]
    cmd += ['-filter_complex', graph] + maps
    cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
            '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart',
            '-shortest'] + out_opts + ['-f', 'mp4', out_path]        # 输出可能是临时名（.luna.part），容器格式要写明
    result = run(cmd, 3600)
    if result.returncode != 0 or not os.path.exists(out_path):
        raise RuntimeError('ffmpeg montage failed: ' + (result.stderr or '')[-800:])

def _library_changed():
    """后台往素材库里写了成片（剪辑工作台导出、自动剪辑、视频拼接、启动时补搬上次没搬完的）。

    已经打开着的页面靠 /api/state 里的这个数字发现素材库变了，重新扫一遍。以前只有启动补搬会通知：
    剪辑工作台里导出完成、切到「本地已下载」，刚导出的成片并不在列表里，要等到下一次扫描才冒出来
    （2026-12-06 录介绍视频时从成片抽帧里看出来）。"""
    with lk:
        ST['lib_rev'] += 1


RENDER_PART = '.luna.part'      # 往素材库里写成片过程中的临时文件后缀（以 .part 结尾 = 素材库索引不看它）


def _library_render(out_path, render):
    """往素材库里写成片（自动剪辑、视频拼接）统一先写临时名，渲染成功才换成正式文件名。

    以前是直接往正式文件名里写：渲染到一半失败、或者应用被停掉（升级、重启），素材库里就留下一个播不了的
    半截成片，卡片还在、点开报错，也没人清理。"""
    part = out_path + RENDER_PART
    try:
        render(part)
        if not os.path.isfile(part) or os.path.getsize(part) == 0:
            raise RuntimeError('render_empty')
        os.replace(part, out_path)
    except BaseException:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
        raise


def _deliver_finished(src, final):
    """把已经写完的成片（src，在状态目录里）放进素材库的正式位置。

    状态目录和素材库通常不在同一个盘上，搬 = 复制再删。先复制成临时名、成了再改成正式名，源文件最后才删：
    复制到一半失败（空间不够）或应用被停掉，素材库里不会留下一个播不了的文件，源文件也还在。"""
    part = final + RENDER_PART
    if os.path.exists(part):
        os.remove(part)
    try:
        shutil.copy2(src, part)
        if os.path.getsize(part) != os.path.getsize(src):
            raise OSError('short copy')
        os.replace(part, final)
    except BaseException:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
        raise
    os.remove(src)


def _export_prefix(lang, auto=False):
    """成片默认文件名的前缀，跟界面语言走：英文界面下别给用户一个中文名的文件。
    文件夹名（剪辑 / 自动剪辑）不随语言变——那是磁盘上的固定目录。"""
    return ('Auto-Edit' if auto else 'Edit') if str(lang or '').lower() == 'en' else '剪辑'


def _autocut_worker(video_rels, photo_rels, target, music_rel, lang=''):
    tmp_dir = CUT_TMP_DIR
    try:
        os.makedirs(tmp_dir, exist_ok=True)
        with edit_job_lk:
            EDIT.update({'running': True, 'phase': 'analyze', 'done': 0,
                         'total': max(1, len(video_rels)), 'error': '', 'output': ''})
        segs = []
        for idx, rel in enumerate(video_rels):
            try:
                segs.extend(_video_highlight_segments(rel, tmp_dir, str(idx)))
            except Exception as e:
                log.warning('autocut analyze ' + rel + ':' + str(e)[:80])
            with edit_job_lk:
                EDIT['done'] = idx + 1
        if not segs and video_rels:
            with edit_job_lk:
                EDIT['running'] = False
                EDIT['error'] = 'no_highlights'
            return
        plan = _plan_montage(segs, photo_rels, target)
        if len(plan) < 1:
            with edit_job_lk:
                EDIT['running'] = False
                EDIT['error'] = 'plan_empty'
            return
        with edit_job_lk:
            EDIT['phase'] = 'build'
        out_dir = safe_path(DLDIR, '自动剪辑')
        os.makedirs(out_dir, exist_ok=True)
        out_path = safe_path(out_dir, '%s-%s.mp4' % (_export_prefix(lang, auto=True), time.strftime('%Y%m%d-%H%M%S')))
        _library_render(out_path, lambda part: _render_montage(plan, music_rel, part))
        _library_changed()
        with edit_job_lk:
            EDIT['running'] = False
            EDIT['output'] = '自动剪辑/' + os.path.basename(out_path)
        addlog('自动剪辑完成：' + os.path.basename(out_path) + '（' + str(len(plan)) + ' 段）')
    except Exception as e:
        log.warning('autocut:' + str(e)[:120])
        with edit_job_lk:
            EDIT['running'] = False
            EDIT['error'] = str(e)[:200]
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

def _concat_probe(path):
    """返回 (w, h, fps, duration)；失败时退化 (0, 0, 30.0, 0.0)"""
    try:
        r = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                 '-show_entries', 'stream=width,height,r_frame_rate:format=duration',
                 '-of', 'json', path], 60)
        data = json.loads(r.stdout or '{}')
        st = (data.get('streams') or [{}])[0]
        num, _, den = (st.get('r_frame_rate') or '30/1').partition('/')
        fps = float(num) / (float(den) if den else 1.0)
        dur = float(data.get('format', {}).get('duration') or 0.0)
        return (int(st.get('width') or 0), int(st.get('height') or 0),
                round(fps, 3) or 30.0, dur)
    except Exception:
        return (0, 0, 30.0, 0.0)

def _ffmpeg_trim_seg(src_path, start, end, dst_path):
    """精准预切一段（重编码保证帧精度）；end<=start 视为截到末尾"""
    # -to 是绝对输入时间，必须放在 -i 之前（输出侧会把 end 当输出时长基准）
    ss = ['-ss', '%.3f' % start] if start > 0 else []
    to = ['-to', '%.3f' % end] if end > start else []
    cmd = (['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error'] + ss + to +
           ['-i', src_path])
    cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
            '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', dst_path]
    rr = run(cmd, 7200)
    return rr.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0

def _concat_worker(video_rels, trims):
    """剪辑工作台任务：Concat 无头引擎渲染（排序/成片封装），
    掐头去尾由 ffmpeg 预切（0.2.8 导出器不认 clip_trim）；引擎不可用回落纯 ffmpeg。"""
    trim_map = {}
    for t in (trims or []):
        try:
            trim_map[str(t.get('path'))] = (max(0.0, float(t.get('start') or 0)),
                                            float(t.get('end') or 0))
        except (TypeError, ValueError):
            continue
    segs = []
    try:
        for rel in video_rels:
            # 只接受真实视频文件（.mp4/.mov）；LRV 代理与照片一律排除
            if not rel.lower().endswith(('.mp4', '.mov')) or rel.lower().endswith('.lrv'):
                continue
            p = local_path(rel)
            if p and os.path.isfile(p):
                w, h, fps, dur = _concat_probe(p)
                segs.append({'rel': rel, 'path': p, 'name': os.path.basename(rel),
                             'w': w, 'h': h, 'fps': fps, 'dur': dur})
        if not segs:
            raise RuntimeError('no_valid_videos')
        with concat_lk:
            CCTASK.update({'running': True, 'phase': 'build', 'done': 0,
                           'total': len(segs), 'error': '', 'output': '', 'engine': ''})
        work = os.path.join(STATE_DIR, 'concat_tmp')
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)

        # ---- 1) 预切：有 trim 的段用 ffmpeg 精准切出有效区间
        parts = []
        trimmed = False
        for idx, s in enumerate(segs):
            start, end = trim_map.get(s['rel'], (0, 0))
            if start > 0 or (end > start and (not s['dur'] or end < s['dur'])):
                seg_out = os.path.join(work, 'seg%03d.mp4' % idx)
                if _ffmpeg_trim_seg(s['path'], start, end, seg_out):
                    parts.append(seg_out)
                    trimmed = True
                else:
                    raise RuntimeError('seg_failed:' + s['name'])
            else:
                parts.append(s['path'])
            with concat_lk:
                CCTASK['done'] = idx + 1

        # ---- 2) 渲染：Concat 引擎优先（排序+封装+可选标题/字幕能力），ffmpeg 兜底
        engine_bin = _concat_engine_binary()
        if engine_bin and len(parts) >= 1:
            out_dir = safe_path(DLDIR, '拼接')
            os.makedirs(out_dir, exist_ok=True)
            out_path = safe_path(out_dir, '拼接-%s.mp4' % time.strftime('%Y%m%d-%H%M%S'))
            try:
                with concat_lk:
                    CCTASK['phase'] = 'concat-render'
                w0, h0, f0, _ = _concat_probe(parts[0])
                video = {'width': w0, 'height': h0, 'fps': f0} if w0 and h0 else None
                _library_render(out_path, lambda part: run_concat_job(engine_bin, work, parts, part, video=video))
                with concat_lk:
                    CCTASK.update({'running': False,
                                   'output': '拼接/' + os.path.basename(out_path),
                                   'engine': 'Concat'})
                _library_changed()
                addlog('视频拼接完成（Concat 引擎）：%s，%d 段' % (os.path.basename(out_path), len(segs)))
                return
            except Exception as e:
                log.warning('concat engine failed, fallback to ffmpeg: ' + str(e)[:160])
                if os.path.isfile(out_path):
                    os.remove(out_path)

        # ---- ffmpeg 兜底（与旧路径一致）
        lst_path = os.path.join(work, 'list.txt')
        with open(lst_path, 'w', encoding='utf-8') as f:
            for p in parts:
                f.write("file '%s'\n" % p.replace("'", "'\\''"))
        out_dir = safe_path(DLDIR, '拼接')
        os.makedirs(out_dir, exist_ok=True)
        out_path = safe_path(out_dir, '拼接-%s.mp4' % time.strftime('%Y%m%d-%H%M%S'))

        def mux(part):
            rr = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
                      '-f', 'concat', '-safe', '0', '-i', lst_path,
                      '-c', 'copy', '-movflags', '+faststart', '-f', 'mp4', part], 3600)
            if rr.returncode != 0:
                raise RuntimeError('mux_failed')
        _library_render(out_path, mux)
        with concat_lk:
            CCTASK.update({'running': False, 'output': '拼接/' + os.path.basename(out_path),
                           'engine': 'FFmpeg'})
        _library_changed()
        addlog('视频拼接完成（FFmpeg）：%s，%d 段' % (os.path.basename(out_path), len(segs)))
    except Exception as e:
        log.warning('concat:' + str(e)[:120])
        with concat_lk:
            CCTASK.update({'running': False, 'error': str(e)[:200]})
    finally:
        shutil.rmtree(os.path.join(STATE_DIR, 'concat_tmp'), ignore_errors=True)

@app.route('/api/concat/probe', methods=['POST'])
def api_concat_probe():
    rels = [str(x) for x in (request.json or {}).get('paths') or []][:60]
    out = []
    for rel in rels:
        p = local_path(rel)
        w, h, fps, dur = _concat_probe(p) if (p and os.path.isfile(p)) else (0, 0, 30.0, 0.0)
        out.append({'path': rel, 'duration': dur, 'width': w, 'height': h})
    return jsonify({'items': out})

@app.route('/api/concat/start', methods=['POST'])
def api_concat_start():
    data = request.json or {}
    videos = [str(x) for x in (data.get('videos') or []) if str(x)]
    trims = data.get('trims') or []
    if not videos:
        return jsonify({'ok': False, 'error': 'no_videos'}), 400
    with concat_lk:
        if CCTASK['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        CCTASK.update({'running': True, 'phase': 'build', 'done': 0,
                       'total': len(videos), 'error': '', 'output': ''})
    threading.Thread(target=_concat_worker,
                     args=(videos, trims), daemon=True).start()
    return jsonify({'ok': True, 'count': len(videos)})

@app.route('/api/concat/status')
def api_concat_status():
    with concat_lk:
        return jsonify(CCTASK)

@app.route('/api/concat/engine')
def api_concat_engine():
    b = _concat_engine_binary()
    return jsonify({'available': bool(b), 'path': b or ''})

# ---------------- 剪辑工作台（Concat 无头引擎常驻会话） ----------------
EDIT_SESSION = {'engine': None, 'project': '', 'lock': threading.RLock(),
                'last_used': 0.0, 'error': '', 'rev': 0}
EDITOR_ROOT = os.path.join(STATE_DIR, 'editor')
EDITOR_LAST_FILE = os.path.join(EDITOR_ROOT, 'last-project.json')
# 字体清单：按这台机器上引擎实际能用的字体来列、来检查；引擎内嵌的字体要抠出来存成文件才能画样张
font_catalog.configure(engine_binary=_concat_engine_binary() or '', cache_dir=EDITOR_ROOT, install=True)
EDIT_VIDEO_EXTS = ('.mp4', '.mov', '.m4v')
EDIT_IMAGE_EXTS = ('.jpg', '.jpeg', '.png')
EDIT_AUDIO_EXTS = ('.mp3', '.m4a', '.aac', '.wav', '.flac', '.ogg')
EDIT_MEDIA_EXTS = EDIT_VIDEO_EXTS + EDIT_IMAGE_EXTS + EDIT_AUDIO_EXTS


class EngineRefused(RuntimeError):
    """引擎明确拒绝了这条命令，消息就是它给窗口看的那句话。"""


def _eng(eng, name, args=None, timeout=120):
    """调一个 MCP 工具；引擎标了 isError 就抛 EngineRefused，绝不当作成功。"""
    args = args or {}
    if name in font_catalog.FONT_TOOLS:
        # 文字样式里的字体名换成这台机器上实际有的（引擎不认的名字不报错，直接拿它最先登记的字面来画）
        args = font_catalog.fix_args(name, args)
    r = eng.tool(name, args, timeout)
    text = (r.get('text') or '').strip()
    if r.get('isError') or (r.get('json') is None and text.startswith('invalid arguments')):
        raise EngineRefused(re.sub(r'\s*\(code:\s*\w+\)\s*$', '', text)[:200] or name)
    return r


def _edit_last_set(project):
    try:
        os.makedirs(os.path.dirname(EDITOR_LAST_FILE), exist_ok=True)
        with open(EDITOR_LAST_FILE, 'w') as f:
            json.dump({'project': project}, f)
    except Exception:
        pass


def _edit_last_get():
    try:
        with open(EDITOR_LAST_FILE, encoding='utf-8') as f:
            return (json.load(f) or {}).get('project') or ''
    except Exception:
        return ''


def _edit_spawn():
    b = _concat_engine_binary()
    if not b:
        raise RuntimeError('concat_engine_missing')
    log_path = os.path.join(EDITOR_ROOT, 'engine.log')
    try:
        os.makedirs(EDITOR_ROOT, exist_ok=True)
        if os.path.getsize(log_path) > (2 << 20):
            os.remove(log_path)
    except OSError:
        pass
    return ConcatEngine(b, EDITOR_ROOT + ':' + DLDIR, stderr_path=log_path)


def _edit_engine():
    """常驻引擎进程；进程没了就重启，并把当前项目从盘上重开。

    探活只看进程是否还在——以前每次请求都先发一遍 tools/list，白白多一个来回。
    """
    eng = EDIT_SESSION['engine']
    if eng is not None:
        if eng.alive():
            return eng, EDIT_SESSION['project']
        try:
            eng.close()
        except Exception:
            pass
        EDIT_SESSION['engine'] = None
    os.makedirs(os.path.join(EDITOR_ROOT, 'projects'), exist_ok=True)
    os.makedirs(os.path.join(EDITOR_ROOT, 'exports'), exist_ok=True)
    eng = _edit_spawn()
    EDIT_SESSION['engine'] = eng
    EDIT_SESSION['last_used'] = time.time()
    _cutout_link(eng)
    proj = EDIT_SESSION.get('project') or ''
    if proj and os.path.isdir(proj):
        eng.tool('project_open', {'path': proj}, 120)
        # 重新打开之后要查一遍文字用的字体在不在（见 _edit_view：等读到工程文档时顺手做，不多问引擎一次）
        EDIT_SESSION['font_fix'] = True
    return eng, EDIT_SESSION['project']


def _edit_doc(eng, proj):
    """引擎里的完整工程文档（project_get）。timeline_read 只是有损摘要：
    flip/blend/crop/稳定开关/关键帧数值/文字样式都不回传，面板要靠全量文档同步。"""
    return _eng(eng, 'project_get', {'path': proj}, 60).get('json') or {}


def _edit_tl(doc):
    p = doc.get('project') or {}
    tls = p.get('timelines') or []
    tid = p.get('activeTimelineId')
    for t in tls:
        if t.get('id') == tid:
            return t
    return tls[0] if tls else {}


def _edit_clips(doc):
    return list(_edit_tl(doc).get('clips') or [])


def _edit_font_shown(raw):
    """文字片段存的字体名，面板里该显示成哪个。两处不能照存的显示：
    · 选「默认」加的标题，引擎会把它默认字体的名字存进工程（0.2.9 起是 Hanken Grotesk）——显示成「默认」，
      不然下拉里成了「Hanken Grotesk（英文）」、中文标题还挂着一条「只有英文和数字」的黄字；
    · 引擎停用的名字（Helvetica Neue、Synonym）它画成内嵌的 Hanken Grotesk——就显示 Hanken Grotesk。
    清单没建起来时只认 ENGINE_DEFAULT——那是引擎自己的名字，不用清单也认得"""
    text = str(raw or '').strip().strip('"\'')
    if not text:
        return raw if raw in ('', None) else ''
    try:
        cat = font_catalog.get()
        if cat.is_default(raw):
            return ''
        if cat.is_retired(raw) and font_catalog.ENGINE_DEFAULT in cat.families:
            return font_catalog.ENGINE_DEFAULT
    except Exception:
        if text == font_catalog.ENGINE_DEFAULT:
            return ''
    return raw


def _edit_clip(doc, clip_id):
    for c in _edit_clips(doc):
        if c.get('id') == clip_id:
            return c
    return None


def _edit_media(doc, media_id):
    for m in (doc.get('project') or {}).get('media') or []:
        if m.get('id') == media_id:
            return m
    return None


def _edit_rel(path):
    """容器内绝对路径 → 素材库相对路径（给前端换缩略图用）；不在库里返回空串。"""
    try:
        p = os.path.realpath(path or '')
        root = os.path.realpath(DLDIR)
        if p.startswith(root + os.sep):
            return os.path.relpath(p, root)
    except Exception:
        pass
    return ''


_CLIP_KEYS = ('id', 'kind', 'name', 'start', 'duration', 'sourceStart', 'trackId', 'speed', 'volume',
              'muted', 'opacity', 'scale', 'offsetX', 'offsetY', 'rotation', 'fadeIn', 'fadeOut',
              'flipH', 'flipV', 'blend', 'crop', 'cutout', 'stabilize', 'transitionIn', 'videoEffects',
              'filters', 'keys', 'text', 'audioStream', 'preservePitch')


def _edit_view(eng, proj, created=None, doc=None, scan=False):
    """给前端的一份完整状态：片段带全部属性，外加 fps/画幅/轨道/撤销重做可用性。"""
    doc = doc if doc is not None else _edit_doc(eng, proj)
    if EDIT_SESSION.pop('font_fix', False):
        _edit_fonts_repair(eng, proj, doc)
    p = doc.get('project') or {}
    settings = doc.get('settings') or {}
    tl = _edit_tl(doc)
    clips, duration = [], 0.0
    for c in tl.get('clips') or []:
        v = {k: c[k] for k in _CLIP_KEYS if k in c}
        v['media'] = c.get('mediaId') or ''
        v['track'] = c.get('trackId') or ''
        if v.get('text') is None:
            v.pop('text', None)
        else:
            raw = (v['text'] or {}).get('fontFamily')
            if _edit_font_shown(raw) != raw:
                v['text'] = dict(v['text'], fontFamily=_edit_font_shown(raw))
        clips.append(v)
        duration = max(duration, float(c.get('start') or 0) + float(c.get('duration') or 0))
    media = []
    for m in p.get('media') or []:
        media.append({'id': m.get('id'), 'name': m.get('name'), 'kind': m.get('kind'),
                      'duration': m.get('duration'), 'hasAudio': bool(m.get('hasAudio')),
                      'width': m.get('width'), 'height': m.get('height'),
                      'rel': _edit_rel(m.get('path'))})
    den = float(settings.get('rateDen') or 1) or 1.0
    if scan:
        # 素材箱刚有新素材进来（或刚恢复工程）：缺代理的排进后台队列
        try:
            _proxy_scan(doc)
        except Exception as e:
            log.warning('proxy scan: ' + str(e)[:100])
    view = {'ok': True, 'project': proj, 'name': settings.get('name') or os.path.basename(proj),
            'clips': clips, 'media': media,
            # 工程文档里的轨道不带序号（只有 timeline_read 的摘要有）：按列表顺序补上，自下而上
            'tracks': [{'id': t.get('id'), 'index': i} for i, t in enumerate(tl.get('tracks') or [])],
            'timelineId': tl.get('id') or '', 'fps': float(settings.get('rateNum') or 30) / den,
            'width': settings.get('width'), 'height': settings.get('height'),
            'duration': round(duration, 4), 'canUndo': bool(doc.get('canUndo')),
            'canRedo': bool(doc.get('canRedo')), 'rev': EDIT_SESSION['rev'],
            'createdId': created, 'proxy': _proxy_status()}
    return view


def _edit_timeline_fps(doc):
    settings = (doc or {}).get('settings') or {}
    den = float(settings.get('rateDen') or 1) or 1.0
    try:
        num = float(settings.get('rateNum') or 30)
    except (TypeError, ValueError):
        num = 30.0
    return (num / den) if num > 0 else 30.0


def _edit_visible_duration(path, duration, fps, out_fps):
    """素材最后画得到画面的时间；容器时长比它长出半个输出帧以上就按它收。

    引擎只把素材的最后一帧画到「最后一帧时间点 + 1/时间线帧率」为止，再往后画的是黑帧；而开始时间落在
    「片段时长 − 半个输出帧」之后的输出帧根本不算进片段。所以容器时长比「最后一个画得出来的输出帧」长出
    不到半个输出帧时，一帧黑都没有；长出更多才有黑帧。有两种素材会长出更多，把交给引擎的时长收到最后一个
    画得出来的输出帧，黑帧就没了：
    · 帧率低于时间线帧率的素材（10/15fps 的录屏、延时……）：最后一帧自己的时长画不满，导出时每段末尾
      就是几帧黑画面（实测 5～60fps、三种时长共 15 个样本全部吻合）；
    · 音轨比画面长的素材：多出来的是没有画面的音轨。长出半个输出帧以上就是黑帧——排在最后是成片末尾的黑帧，
      夹在两段中间是切换处闪一帧黑（2026-12-26 ARM 实测：画面 7.5 秒、音轨 7.528 秒，接在后面的素材前多一帧全黑；
      同一次标定：30fps 素材音轨多 10.7 毫秒没有黑帧，多 32 毫秒起有）。这一种只有画面流自己写明了时长、从 0 秒
      开始、和帧数对得上、而且音轨只比画面长一点点（不到两个输出帧）才动：长得多的音轨是素材本来的样子，照原样交给用户。

    帧数拿不到（容器没写、或者帧数÷帧率和画面时长对不上，多半是可变帧率）就不动——宁可留着黑帧，
    也不能把看得见的画面裁掉。
    """
    try:
        total, media_fps, rate = float(duration or 0), float(fps or 0), float(out_fps or 0)
    except (TypeError, ValueError):
        return duration
    if total <= 0 or media_fps <= 0 or rate <= 0:
        return duration
    frames = _video_facts(path)[1]
    if frames <= 0:
        return duration
    extent = frames / media_fps                       # 按帧数算，画面到这里为止
    if abs(extent - total) > 0.5 / media_fps:
        # 容器比画面长出不止半帧：只有「音轨拖在后面」这一种可以收
        stream_dur, stream_frames, stream_start = _video_stream_facts(path)
        if (stream_dur <= 0 or stream_frames != frames or abs(stream_start) > 0.001
                or abs(extent - stream_dur) > 0.5 / media_fps
                or not 0 < total - stream_dur <= 2.0 / rate):
            return duration
    # 最后一个画得出来的输出帧：第 k 个输出帧的时间是 k / rate，k 达到 (帧数-1)×rate/帧率 + 0.99 之后全是黑帧
    shown = math.ceil((frames - 1) * rate / media_fps + 0.99) / rate
    if shown <= 0 or shown > total - 0.5 / rate:
        return duration        # 长出来不到半个输出帧：引擎不会多画一帧，没有黑帧
    return shown


def _edit_probe_media(eng, rel, out_fps=30.0):
    """素材交给引擎前先让它自己探一遍（media_probe），拿到的描述原样作为 NewMedia。"""
    ap = local_path(str(rel or ''))
    if not ap or not os.path.isfile(ap):
        raise EngineRefused('素材不存在：' + str(rel)[:80])
    ext = os.path.splitext(ap)[1].lower()
    if ext not in EDIT_MEDIA_EXTS:
        raise EngineRefused('不支持的素材格式：' + ext)
    mp = _eng(eng, 'media_probe', {'path': ap}, 120).get('json') or {}
    if ext not in EDIT_VIDEO_EXTS:
        kind = 'image' if ext in EDIT_IMAGE_EXTS else 'audio'
    else:
        kind = mp.get('kind') or 'video'
    full = {'path': ap, 'name': os.path.basename(ap), 'kind': kind,
            'hasAudio': bool(mp.get('audio') or mp.get('audioTracks')),
            'duration': mp.get('duration')}
    vid = mp.get('video') or {}
    for k in ('width', 'height', 'frameRateFraction'):
        if vid.get(k) is not None:
            full[k] = vid[k]
    if vid.get('codec'):
        full['videoCodec'] = vid['codec']
    if (mp.get('audio') or {}).get('codec'):
        full['audioCodec'] = mp['audio']['codec']
    if mp.get('audioTracks'):
        full['audioTracks'] = mp['audioTracks']
    if kind == 'video':
        try:
            num, _, den = str(vid.get('frameRateFraction') or vid.get('frameRate') or '').partition('/')
            media_fps = float(num) / (float(den) if den else 1.0)
        except (TypeError, ValueError, ZeroDivisionError):
            media_fps = 0.0
        full['duration'] = _edit_visible_duration(ap, full['duration'], media_fps, out_fps)
    return full


EDIT_EPS = 0.02
# 引擎判定两片相撞的阈值在 1e-6～1e-5 秒之间（实测）；比它小的重叠它当作没发生
EDIT_TOUCH_EPS = 1e-7


def _edit_is_main(doc, clip):
    """clip 是不是主画面轨上的视频。涟漪（删一段、后面整体前移）只对它生效：
    删一条字幕不该把底下的视频剪断。"""
    # 定格片段是静帧（image），但躺在主画面轨上，同样算主轨
    if clip.get('kind') not in ('video', 'image'):
        return False
    clips = _edit_clips(doc)
    order = [tid for _, tid in sorted((t.get('index', 0), t.get('id'))
                                      for t in (_edit_tl(doc).get('tracks') or []))] or ['T1']
    for tid in order:
        if any(c.get('kind') == 'video' and c.get('trackId') == tid for c in clips):
            return clip.get('trackId') == tid
    return False


def _edit_schedule_moves(cur, moves):
    """把一批移动拆成不会互相冲突的 moveClips 命令。

    引擎校验落点时看的是其它片段「移动前」的位置：落点压到谁身上，引擎就把这一片
    挪到挡路者的结尾（实测重叠 ≥10µs 即触发，更小的当作没发生，间隙原样保留）。
    所以这里模拟逐个落位——谁的落点被还没走的片段挡着，就先把它挪到时间轴末尾
    以外候场，等让出位置后再落到目标。

    cur: {clipId: [start, end, trackId]}，是这些移动开始执行时各片段的位置。
    派生出来的衔接位置一律用精确算术，不做舍入：舍掉哪怕 0.2ms 都会让下一片
    压进前一片，被引擎一路挤到整段之后。
    """
    dur = {cid: v[1] - v[0] for cid, v in cur.items()}
    todo = [dict(m) for m in moves if m.get('clipId') in cur]
    park = max([v[1] for v in cur.values()] + [m['start'] + dur[m['clipId']] for m in todo] + [0.0]) + 5.0
    # 先试往右走的（从最右边开始），再试往左走的（从最左边开始）：多数情况一轮就落完
    todo.sort(key=lambda m: (m['start'] < cur[m['clipId']][0],
                             -m['start'] if m['start'] >= cur[m['clipId']][0] else m['start']))

    def track_of(m):
        return m.get('trackId') or cur[m['clipId']][2]

    def overlap(m, oid):
        v = cur[oid]
        return min(m['start'] + dur[m['clipId']], v[1]) - max(m['start'], v[0])

    def hits(oid, start, length):
        v = cur[oid]
        return min(start + length, v[1]) - max(start, v[0]) > EDIT_TOUCH_EPS

    cmds, guard, parked = [], 0, set()
    while todo:
        guard += 1
        if guard > 600:
            raise EngineRefused('移动没能排开，请重试')
        going = set(m['clipId'] for m in todo)
        # 落点与已经不动的片段只差不到 20ms（多半是调用方带来的舍入误差）：贴上去——
        # 压进了前一片的尾巴就接在它后面，探进了后一片的头就收到它前面
        for m in todo:
            for oid, v in cur.items():
                if oid == m['clipId'] or v[2] != track_of(m) or oid in going:
                    continue
                if EDIT_TOUCH_EPS < overlap(m, oid) < EDIT_EPS:
                    m['start'] = v[1] if v[0] < m['start'] else max(0.0, v[0] - dur[m['clipId']])
        landed = []
        for m in todo:
            stuck = False
            for oid in cur:
                if oid == m['clipId'] or cur[oid][2] != track_of(m):
                    continue
                ov = overlap(m, oid)
                # 压到谁都不行，哪怕对方稍后也要动：引擎按它此刻的位置校验，会把这一片
                # 挤到挡路者的结尾（实测后面还紧贴着别的片段时会被一路挤到整段之后）
                if ov > EDIT_TOUCH_EPS:
                    stuck = True
                    break
            if not stuck:
                landed.append(m)
        if landed:
            for m in landed:
                cmds.append({'op': 'moveClips', 'moves': [
                    {'clipId': m['clipId'], 'start': m['start'], 'trackId': track_of(m)}]})
                cur[m['clipId']] = [m['start'], m['start'] + dur[m['clipId']], track_of(m)]
                parked.discard(m['clipId'])
                todo.remove(m)
            continue
        # 全被挡住了：挑一个还没去过候场区的先挪走，下一轮再落位。优先挪「挡着别人」
        # 最多的那个——比如把最后一段拖到最前时，挪走它自己，其余的就能依次落位
        pick, best = None, -1
        for x in todo:
            if x['clipId'] in parked:
                continue
            blocks = sum(1 for y in todo if y is not x
                         and hits(x['clipId'], y['start'], dur[y['clipId']]))
            if blocks > best:
                pick, best = x, blocks
        if pick is None:
            raise EngineRefused('落点被其它片段占着，请先把它移开')
        parked.add(pick['clipId'])
        cmds.append({'op': 'moveClips', 'moves': [
            {'clipId': pick['clipId'], 'start': park, 'trackId': track_of(pick)}]})
        cur[pick['clipId']] = [park, park + dur[pick['clipId']], track_of(pick)]
        park += dur[pick['clipId']] + 1.0
    return cmds


def _edit_apply_moves(eng, proj, moves):
    if not moves:
        return
    cur = {c['id']: [c['start'], c['start'] + c['duration'], c.get('trackId') or '']
           for c in _edit_clips(_edit_doc(eng, proj))}
    cmds = _edit_schedule_moves(cur, moves)
    if cmds:
        _eng(eng, 'edit_apply', {'path': proj, 'command': cmds[0] if len(cmds) == 1
                                 else {'op': 'batch', 'commands': cmds}}, 300)


def _edit_cut_plan(clips, span_start, span_end, remove_ids):
    """纯计算：把时间轴上 [span_start, span_end) 这一段拿掉之后，哪些片段删、哪些裁、哪些移到哪。

      - 整段在区间之后的：前移；
      - 整段落在区间里的（切点下方的字幕之类）：跟着一起删；
      - 从左边跨过切点起点的：裁掉尾巴；从右边跨过终点的：裁掉头再前移；
      - 横跨整个区间的（贯穿全程的配乐）不在这里处理——要先切两刀，见 _edit_cut_span。
    返回 (要删的 id 集合, trimClip 命令列表, 目标位置列表)。
    """
    ln = span_end - span_start
    removing, trims, moves = set(remove_ids), [], []
    for c in clips:
        cid = c['id']
        if cid in removing:
            continue
        cs, ce = c['start'], c['start'] + c['duration']
        if ce <= span_start + EDIT_EPS:
            continue
        if cs >= span_end - EDIT_EPS:
            moves.append({'clipId': cid, 'start': max(0.0, cs - ln), 'trackId': c.get('trackId')})
        elif cs >= span_start - EDIT_EPS and ce <= span_end + EDIT_EPS:
            removing.add(cid)
        elif cs < span_start - EDIT_EPS:
            trims.append({'op': 'trimClip', 'clipId': cid, 'edge': 'end',
                          'delta': -(ce - span_start), 'ripple': False})
        else:
            # 裁头后片段从区间终点开始，再整体前移 ln → 正好落在区间起点
            trims.append({'op': 'trimClip', 'clipId': cid, 'edge': 'start',
                          'delta': span_end - cs, 'ripple': False})
            moves.append({'clipId': cid, 'start': max(0.0, span_start), 'trackId': c.get('trackId')})
    return removing, trims, moves


def _edit_cut_span(eng, proj, span_start, span_end, remove_ids):
    """把时间轴上 [span_start, span_end) 这一段拿掉，后面的内容整体前移。"""
    for c in _edit_clips(_edit_doc(eng, proj)):
        cs, ce = c['start'], c['start'] + c['duration']
        if c['id'] in remove_ids or not (cs < span_start - EDIT_EPS and ce > span_end + EDIT_EPS):
            continue
        # 横跨整个区间的片段（贯穿全程的配乐）：切两刀，中段随区间删掉
        r = _eng(eng, 'edit_apply', {'path': proj, 'command': {
            'op': 'splitClips', 'clipIds': [c['id']], 'time': span_start}}, 120)
        tail = (r.get('json') or {}).get('createdId')
        if tail:
            _eng(eng, 'edit_apply', {'path': proj, 'command': {
                'op': 'splitClips', 'clipIds': [tail], 'time': span_end}}, 120)
    clips = _edit_clips(_edit_doc(eng, proj))
    removing, trims, moves = _edit_cut_plan(clips, span_start, span_end, remove_ids)
    # 删除、裁剪、移动放进同一个原子批次：撤销一步到位。
    # 移动的起点是「删完、裁完」之后的位置，所以先把 cur 模拟出来
    cur = {c['id']: [c['start'], c['start'] + c['duration'], c.get('trackId') or '']
           for c in clips if c['id'] not in removing}
    for t in trims:
        cur[t['clipId']][0 if t['edge'] == 'start' else 1] += t['delta']
    cmds = ([{'op': 'removeClips', 'clipIds': sorted(removing)}] if removing else []) + trims \
        + _edit_schedule_moves(cur, moves)
    if cmds:
        _eng(eng, 'edit_apply', {'path': proj, 'command': cmds[0] if len(cmds) == 1
                                 else {'op': 'batch', 'commands': cmds}}, 300)


def _edit_insert_span(eng, proj, at, length, skip):
    """在 at 处插入 length 秒空位：之后的片段整体后移；横跨 at 的片段切一刀，
    右半段跟着后移（片段放慢变长时用）。"""
    moves = []
    for c in _edit_clips(_edit_doc(eng, proj)):
        if c['id'] in skip:
            continue
        cs, ce = c['start'], c['start'] + c['duration']
        if cs >= at - EDIT_EPS:
            moves.append({'clipId': c['id'], 'start': cs + length, 'trackId': c.get('trackId')})
        elif ce > at + EDIT_EPS:
            r = _eng(eng, 'edit_apply', {'path': proj, 'command': {
                'op': 'splitClips', 'clipIds': [c['id']], 'time': at}}, 120)
            rest = (r.get('json') or {}).get('createdId')
            if rest:
                moves.append({'clipId': rest, 'start': at + length, 'trackId': c.get('trackId')})
    _edit_apply_moves(eng, proj, moves)


def _edit_ripple(eng, proj, command, doc):
    op = command.get('op')
    if op == 'smartMove':
        # 拖拽重排：一批移动，不带单个片段 id
        moves = command.get('moves')
        if not isinstance(moves, list) or not 1 <= len(moves) <= 300:
            raise EngineRefused('移动参数无效')
        _edit_apply_moves(eng, proj, moves)
        return
    clip = _edit_clip(doc, command.get('clipId'))
    if not clip:
        raise EngineRefused('片段已不存在，请刷新')
    if op == 'rippleSpeed':
        speed = float(command.get('speed') or 0)
        if not 0.0625 <= speed <= 16:
            raise EngineRefused('变速范围是 0.0625 到 16 倍')
        old_end = clip['start'] + clip['duration']
        _eng(eng, 'edit_apply', {'path': proj, 'command': {
            'op': 'setClipSpeed', 'clipId': clip['id'], 'speed': speed, 'ripple': False}}, 120)
        if _edit_is_main(doc, clip):
            now = _edit_clip(_edit_doc(eng, proj), clip['id'])
            new_end = now['start'] + now['duration']
            if new_end < old_end - 0.01:
                _edit_cut_span(eng, proj, new_end, old_end, set())
            elif new_end > old_end + 0.01:
                _edit_insert_span(eng, proj, old_end, new_end - old_end, {clip['id']})
        return
    if op == 'rippleRemove':
        if _edit_is_main(doc, clip):
            _edit_cut_span(eng, proj, clip['start'], clip['start'] + clip['duration'], {clip['id']})
        else:
            _eng(eng, 'edit_apply', {'path': proj, 'command': {
                'op': 'removeClips', 'clipIds': [clip['id']]}}, 120)
        return
    if clip.get('kind') not in ('video', 'image'):
        raise EngineRefused('只能拖动视频片段的边缘来裁剪')
    edge = command.get('edge')
    if edge not in ('start', 'end'):
        raise EngineRefused('裁剪方向无效')
    # 最多裁到只剩 0.1s
    delta = min(abs(float(command.get('delta') or 0)), max(0.0, clip['duration'] - 0.1))
    if delta <= 0.01:
        raise EngineRefused('裁剪量太小')
    end = clip['start'] + clip['duration']
    if not _edit_is_main(doc, clip):
        _eng(eng, 'edit_apply', {'path': proj, 'command': {
            'op': 'trimClip', 'clipId': clip['id'], 'edge': edge,
            'delta': delta if edge == 'start' else -delta, 'ripple': False}}, 120)
    elif edge == 'start':
        _edit_cut_span(eng, proj, clip['start'], clip['start'] + delta, set())
    else:
        _edit_cut_span(eng, proj, end - delta, end, set())


def _edit_freeze(eng, proj, command, doc):
    """定格：从源片抽出播放头那一帧存进工程，作为静帧素材交给 freezeFrame。
    引擎不带静帧文件的 freezeFrame 是静默空操作。"""
    clip = _edit_clip(doc, command.get('clipId'))
    if not clip or clip.get('kind') != 'video':
        raise EngineRefused('定格只适用于视频片段')
    t = float(command.get('time') or 0)
    if not clip['start'] + 0.05 < t < clip['start'] + clip['duration'] - 0.05:
        raise EngineRefused('播放头不在片段内部')
    dur = max(0.2, min(30.0, float(command.get('duration') or 2.0)))
    media = _edit_media(doc, clip.get('mediaId')) or {}
    src = media.get('path')
    if not src or not os.path.isfile(src):
        raise EngineRefused('素材文件不存在')
    speed = float(clip.get('speed') or 1) or 1.0
    src_t = max(0.0, float(clip.get('sourceStart') or 0) + (t - clip['start']) * speed)
    still_dir = os.path.join(proj, 'media')
    os.makedirs(still_dir, exist_ok=True)
    still = os.path.join(still_dir, 'freeze-%d.jpg' % int(time.time() * 1000))
    rr = run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-ss', '%.3f' % src_t,
              '-i', src, '-frames:v', '1', '-q:v', '2', still], 180)
    if rr.returncode != 0 or not os.path.isfile(still) or os.path.getsize(still) == 0:
        raise EngineRefused('定格抽帧失败')
    new = {'path': still, 'name': os.path.basename(still), 'kind': 'image',
           'hasAudio': False, 'duration': None}
    try:
        mp = (_eng(eng, 'media_probe', {'path': still}, 60).get('json') or {}).get('video') or {}
        for k in ('width', 'height'):
            if mp.get(k):
                new[k] = mp[k]
    except EngineRefused:
        pass
    return {'op': 'freezeFrame', 'clipId': clip['id'], 'time': t, 'duration': dur, 'still': new}


def _edit_import(eng, proj, command, doc):
    """剪映式导入：勾选的素材按顺序直接排到时间轴末尾（或指定位置）。
    batch 只回报最后一个 createdId，拿不到每条素材的 id，所以先逐条导入再统一排布。"""
    rels = []
    for rel in (command.get('paths') or [])[:60]:
        rel = str(rel)
        if rel not in rels:
            rels.append(rel)
    start = max(0.0, float(command.get('start') or 0))
    if not rels:
        raise EngineRefused('没有选择素材')
    by_path = {m.get('path'): m['id'] for m in (doc.get('project') or {}).get('media') or []}
    loc = local_files()
    for rel in rels:
        ap = loc.get(rel, {}).get('path')
        if not ap:
            continue
        if ap in by_path:
            continue
        item = _edit_probe_media(eng, rel, _edit_timeline_fps(doc))
        r = _eng(eng, 'edit_apply', {'path': proj, 'command': {'op': 'addMedia', 'item': item}}, 300)
        cid = (r.get('json') or {}).get('createdId')
        if not cid:
            raise EngineRefused('素材导入失败：' + item['name'])
        by_path[item['path']] = cid
    ids = [by_path[loc[r]['path']] for r in rels if r in loc and loc[r]['path'] in by_path]
    if not ids:
        raise EngineRefused('素材导入失败')
    _eng(eng, 'edit_apply', {'path': proj, 'command': {
        'op': 'addClipsInSequence', 'mediaIds': ids, 'start': start}}, 300)


EDIT_LOCAL_OPS = {'rippleRemove', 'rippleTrim', 'rippleSpeed', 'smartMove', 'freezeFrame', 'setTimelineBackground',
               'addMedia', 'importClips'}
EDIT_ALLOWED_OPS = {
    'addMedia', 'removeMedia', 'addClip', 'addClipAtFirstFree', 'addClipsInSequence',
    'addTextClip', 'addShapeClip', 'addLayerClip', 'addTransitionClip', 'addTrack', 'removeTrack',
    'moveClips', 'trimClip', 'splitClips', 'removeClips', 'updateClip', 'setClipSpeed',
    'setClipSpeedCurve', 'freezeFrame', 'mergeClips', 'setClipEnhanced', 'setTimelineVideo',
    'setTimelineBackground', 'setTimelineLinkage', 'setClipTransform', 'setClipKey',
    'clearClipKey', 'clearClipKeys', 'setEffectKey', 'clearEffectKey', 'clearEffectKeys',
    'setClipCutout', 'setClipStabilize', 'addCutoutStroke', 'detachAudio', 'reattachAudio',
    'setMediaColorRange', 'frameClip', 'styleTextRange', 'clearTextStyles', 'batch',
}
# 这些命令一定会造出新东西；引擎却没给 createdId，就说明它把它当成了空操作
EDIT_CREATING_OPS = {'addMedia', 'addClip', 'addClipAtFirstFree', 'addTextClip', 'freezeFrame',
                     'detachAudio', 'addLayerClip', 'addTransitionClip', 'addClipsInSequence'}


def _edit_command_allowed(command, depth=0):
    if not isinstance(command, dict):
        return False
    op = command.get('op')
    if op == 'batch':
        cmds = command.get('commands')
        if depth >= 1 or not isinstance(cmds, list) or not 1 <= len(cmds) <= 200:
            return False
        return all(_edit_command_allowed(c, depth + 1) for c in cmds)
    return op in EDIT_ALLOWED_OPS or op in EDIT_LOCAL_OPS


def _edit_fill_text(command, doc, texts):
    """updateClip 的 patch.text 引擎是整体替换，不是增量：只给改动的字段，文字内容会被换成默认的
    「Your text」，没给的样式（字号、描边…）全部回到默认。这里把片段现有的文字样式补齐，再覆盖要改的字段。"""
    cmd = dict(command)
    patch = cmd.get('patch')
    if not isinstance(patch, dict) or not isinstance(patch.get('text'), dict):
        return cmd
    cid = command.get('clipId')
    if cid not in texts:
        texts[cid] = {}
        for c in _edit_tl(doc).get('clips') or []:
            if c.get('id') == cid and isinstance(c.get('text'), dict):
                texts[cid] = c['text']
                break
    cmd['patch'] = dict(patch, text=dict(texts[cid], **patch['text']))
    texts[cid] = cmd['patch']['text']      # 同一个 batch 里再改这个片段时，接着这份往下补
    return cmd


def _edit_prepare(eng, proj, command, doc, texts=None):
    """把前端命令改写成最终发给引擎的命令列表；嵌套 batch 展平成一层。"""
    op = command.get('op')
    texts = {} if texts is None else texts
    if op == 'batch':
        out = []
        for sub in command.get('commands') or []:
            out.extend(_edit_prepare(eng, proj, sub, doc, texts))
        return out
    if op == 'addMedia':
        item = command.get('item')
        return [{'op': 'addMedia', 'item': _edit_probe_media(
            eng, item.get('path') if isinstance(item, dict) else item, _edit_timeline_fps(doc))}]
    if op == 'setTimelineBackground':
        bg = command.get('background')
        if not isinstance(bg, dict) or bg.get('kind') not in ('none', 'blur', 'color'):
            raise EngineRefused('背景参数无效')
        bg = dict(bg)
        if bg['kind'] == 'blur':
            bg.setdefault('amount', 0.5)
        if bg['kind'] == 'color' and not re.match(r'^#[0-9a-fA-F]{6}$', str(bg.get('color') or '')):
            raise EngineRefused('背景色格式无效')
        return [{'op': 'setTimelineBackground', 'timelineId': _edit_tl(doc).get('id'), 'background': bg}]
    if op == 'freezeFrame':
        return [_edit_freeze(eng, proj, command, doc)]
    if op == 'updateClip':
        return [_edit_fill_text(command, doc, texts)]
    return [dict(command)]


def _edit_exec(eng, proj, command, doc=None):
    """执行一条前端命令，返回引擎新造出的 id（没有则为 None）。"""
    doc = doc if doc is not None else _edit_doc(eng, proj)
    if command.get('op') == 'importClips':
        _edit_import(eng, proj, command, doc)
        return None
    if command.get('op') in ('rippleRemove', 'rippleTrim', 'rippleSpeed', 'smartMove'):
        _edit_ripple(eng, proj, command, doc)
        return None
    cmds = _edit_prepare(eng, proj, command, doc)
    final = cmds[0] if len(cmds) == 1 else {'op': 'batch', 'commands': cmds}
    r = _eng(eng, 'edit_apply', {'path': proj, 'command': final}, 300)
    created = (r.get('json') or {}).get('createdId')
    if final.get('op') in EDIT_CREATING_OPS and not created:
        raise EngineRefused('操作未生效')
    return created


def _edit_fonts_repair(eng, proj, doc=None):
    """工程里的文字片段存着一个这台机器上没有的字体名（楷体、微软雅黑、别的电脑上装的字体……）时，换成对应的可用字体。

    引擎遇到不认识的名字不报错，直接拿它最先登记的字面来画，老工程里的标题就这样一直是错的。只动对不上字体的那几处；
    返回 [{from: 原来的名字, to: 换成的字体}]，界面据此提示一句。出任何错都不影响打开工程。
    doc 是已经读到的工程文档（修过的片段会同步改进这份文档，调用方接着拿它生成界面状态），不给就自己读一份。
    """
    try:
        cat = font_catalog.get()
        if not cat.ready:
            return []
        doc = doc if doc is not None else _edit_doc(eng, proj)
        fixes = []
        for c in _edit_clips(doc):
            t = c.get('text')
            raw = str(t.get('fontFamily') or '').strip() if isinstance(t, dict) else ''
            if not raw:
                continue
            fam, status = cat.resolve(raw)
            if status in ('ok', 'default'):
                continue
            if not fam:
                target = cat.default_family()       # 什么都不像：交回引擎的默认字体
                if target is None:
                    continue
                fam = target.family
            # patch.text 是整体替换：带着这个片段原有的全部文字样式，只换字体名
            fixes.append(({'op': 'updateClip', 'clipId': c.get('id'), 'patch': {'text': dict(t, fontFamily=fam)}},
                          {'from': raw, 'to': cat.families[fam].label}))
            t['fontFamily'] = fam
        for i in range(0, len(fixes), 200):
            cmds = [f[0] for f in fixes[i: i + 200]]
            _eng(eng, 'edit_apply', {'path': proj, 'command': {
                'op': 'batch', 'commands': cmds} if len(cmds) > 1 else cmds[0]}, 300)
        if fixes:
            log.info('editor fonts: %d text clips remapped in %s' % (len(fixes), os.path.basename(proj)))
        return [f[1] for f in fixes]
    except Exception as e:
        log.warning('editor fonts repair: ' + str(e)[:160])
        return []


def _edit_save(eng, proj):
    _eng(eng, 'project_save', {'path': proj}, 120)
    _edit_last_set(proj)
    EDIT_SESSION['last_used'] = time.time()
    EDIT_SESSION['rev'] += 1


@app.route('/api/editor/open', methods=['POST'])
def api_editor_open():
    """把若干素材按顺序铺进一个新工程（旧入口，保留给外部调用方）。"""
    paths = [str(x) for x in (request.json or {}).get('paths') or []][:60]
    vids = [p for p in paths if p.lower().endswith(EDIT_VIDEO_EXTS) and local_path(p)]
    if not vids:
        return jsonify({'ok': False, 'error': 'no_videos'}), 400
    with EDIT_SESSION['lock']:
        try:
            if EDIT_SESSION['engine'] is not None:
                try:
                    if EDIT_SESSION['project']:
                        EDIT_SESSION['engine'].tool('project_close',
                                                    {'path': EDIT_SESSION['project'], 'save': True}, 60)
                    EDIT_SESSION['engine'].close()
                except Exception:
                    pass
            EDIT_SESSION['engine'] = None
            eng = _edit_spawn()
            EDIT_SESSION['engine'] = eng
            name = _edit_proj_name((request.json or {}).get('name')) or time.strftime('workbench-%Y%m%d-%H%M%S')
            proj = os.path.join(EDITOR_ROOT, 'projects', name)
            _eng(eng, 'project_create', {'location': os.path.join(EDITOR_ROOT, 'projects'),
                                         'name': name}, 60)
            EDIT_SESSION['project'] = proj
            _edit_exec(eng, proj, {'op': 'importClips', 'paths': vids, 'start': 0})
            _edit_save(eng, proj)
            return jsonify(_edit_view(eng, proj, scan=True))
        except (EngineRefused, RuntimeError) as e:
            log.warning('editor open: ' + str(e)[:160])
            return jsonify({'ok': False, 'error': str(e)[:160]}), 500


@app.route('/api/editor/state')
def api_editor_state():
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        eng, proj = _edit_engine()
        return jsonify(_edit_view(eng, proj))


@app.route('/api/editor/cmd', methods=['POST'])
def api_editor_cmd():
    command = request.json or {}
    if not _edit_command_allowed(command):
        return jsonify({'ok': False, 'error': 'op_not_allowed'}), 400
    if command.get('op') == 'importClips' and not isinstance(command.get('paths'), list):
        return jsonify({'ok': False, 'error': 'op_not_allowed'}), 400
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        try:
            eng, proj = _edit_engine()
            created = _edit_exec(eng, proj, command)
            _edit_save(eng, proj)
        except EngineRefused as e:
            return jsonify({'ok': False, 'error': '引擎拒绝：' + str(e)[:200]}), 400
        except RuntimeError as e:
            log.warning('editor cmd %s: %s' % (command.get('op'), str(e)[:160]))
            return jsonify({'ok': False, 'error': str(e)[:200]}), 500
        return jsonify(_edit_view(eng, proj, created,
                                  scan=command.get('op') in ('importClips', 'addMedia')))


def _edit_history(method):
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        try:
            eng, proj = _edit_engine()
            _eng(eng, method, {'path': proj}, 120)
            _edit_save(eng, proj)
        except (EngineRefused, RuntimeError) as e:
            return jsonify({'ok': False, 'error': str(e)[:200]}), 400
        return jsonify(_edit_view(eng, proj))


@app.route('/api/editor/undo', methods=['POST'])
def api_editor_undo():
    return _edit_history('edit_undo')


@app.route('/api/editor/redo', methods=['POST'])
def api_editor_redo():
    return _edit_history('edit_redo')


PREVIEW_GEN = {'n': 0, 'lk': threading.Lock()}

# ---- 预览：独立引擎 + 代理素材 ----
# 真实素材（4K HEVC、关键帧间隔 2 秒）每取一帧都要从关键帧解码到目标帧：x86 NAS 上实测
# 1～5 秒一帧，连续渲染还会把引擎内存吃到 3GB 以上；预览和编辑命令共用一个引擎时，
# 编辑还会被正在渲染的预览挡住。所以：
#   · 后台给素材转一份 720p、每 12 帧一个关键帧的代理（帧数、时间戳与原片逐帧一致）；
#   · 预览交给单独一个引擎进程，渲染的是「预览工程」——工程文档的副本，有代理的素材
#     指向代理，其余字段（宽高、时长、片段）原样。编辑和导出永远不经过这个进程；
#   · 代理没好之前，那份素材照旧用原片预览（慢，但能用）；导出始终用原片。
PREVIEW_PROJECT = os.path.join(EDITOR_ROOT, 'preview-project')
# loaded：预览引擎手里是否正开着一个工程。对已打开的工程再发 open 不会重新读盘，重开前必须先 close。
PREVIEW = {'engine': None, 'loaded': False, 'rev': -2, 'gen': -1, 'project': '', 'lock': threading.Lock()}
PROXY_DIR = os.path.join(EDITOR_ROOT, 'proxies')
PROXY_HEIGHT = 720
PROXY_GOP = 12
PROXY_MARK = 'luna-sync-proxy'      # 写进代理元数据，用来认领上次没跑完的转码进程
PROXY = {'lk': threading.Lock(), 'queue': [], 'active': None, 'busy': False, 'gen': 0}
_PROXY_VALID = {}
_PROXY_FAILED = set()


def _proxy_file(src):
    """代理文件名由「原片路径 + 大小 + 修改时间」算出来：原片一换，旧代理自然对不上。"""
    try:
        st = os.stat(src)
    except OSError:
        return None
    key = '%s|%d|%d' % (os.path.realpath(src), st.st_size, st.st_mtime_ns)
    return os.path.join(PROXY_DIR, hashlib.sha1(key.encode('utf-8')).hexdigest()[:24] + '.mp4')


def _video_facts(path):
    """(时长, 帧数)；容器没写帧数元数据时帧数为 0。"""
    r = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'stream=nb_frames,duration:format=duration', '-of', 'json', path], 60)
    try:
        data = json.loads(r.stdout or '{}')
    except ValueError:
        return 0.0, 0
    stream = (data.get('streams') or [{}])[0]
    try:
        duration = float(stream.get('duration') or (data.get('format') or {}).get('duration') or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        frames = int(stream.get('nb_frames') or 0)
    except (TypeError, ValueError):
        frames = 0
    return duration, frames


def _video_stream_facts(path):
    """(画面流自己写的时长, 帧数, 起始时间)；容器没写的项是 0。只给 _edit_visible_duration 分辨「音轨拖在画面后面」用。"""
    r = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'stream=duration,start_time,nb_frames', '-of', 'json', path], 60)
    try:
        stream = (json.loads(r.stdout or '{}').get('streams') or [{}])[0]
        return (float(stream.get('duration') or 0), int(stream.get('nb_frames') or 0),
                float(stream.get('start_time') or 0))
    except (TypeError, ValueError, IndexError):
        return 0.0, 0, 0.0


def _video_fps(path):
    r = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'stream=r_frame_rate', '-of', 'json', path], 60)
    try:
        num, den = json.loads(r.stdout or '{}')['streams'][0]['r_frame_rate'].split('/')
        return float(num) / float(den)
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        return 0.0


def _decoded_frames(path):
    """真正解码数出来的帧数。只对代理用：720p 解码很快，原片不动。"""
    r = run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
             'stream=nb_read_frames', '-of', 'json', path], 600)
    try:
        return int(json.loads(r.stdout or '{}')['streams'][0]['nb_read_frames'])
    except (ValueError, KeyError, IndexError, TypeError):
        return 0


PROXY_SAMPLE_SEC = 8.0        # 帧数对不上时，只解码代理开头这么长来量真实帧率（720p 约 0.1~0.3 秒）


def _proxy_sample_fps(path, seconds=PROXY_SAMPLE_SEC):
    """解码代理的开头几秒，量出它真实的帧率（每秒多少帧）；量不出来返回 0。

    只读开头 seconds 秒（整条不够长就整条读），所以耗时和素材多长无关。"""
    r = run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-read_intervals', '%%+%.2f' % seconds,      # ffprobe 的区间写法是「%+秒数」，百分号本身要写成 %%
             '-show_entries', 'stream=nb_read_frames:format=duration', '-of', 'json', path], 120)
    try:
        data = json.loads(r.stdout or '{}')
        n = int((data.get('streams') or [{}])[0].get('nb_read_frames') or 0)
        total = float((data.get('format') or {}).get('duration') or 0)
    except (ValueError, TypeError):
        return 0.0
    covered = min(seconds, total) if total > 0 else seconds
    return (n / covered) if n and covered > 0 else 0.0


def _proxy_consistent(src, proxy):
    """代理必须和原片一样长、一样多帧——时间轴上的每一帧都要对得上。

    这个函数会在「打开工程」的会话锁里同步执行（素材箱里每段素材各查一次，结果按代理缓存在内存里，
    每次启动后第一次打开含这段素材的工程时查），所以里面不能有耗时和解码量随素材长度涨的操作。"""
    src_dur, src_frames = _video_facts(src)
    dur, frames = _video_facts(proxy)
    if not src_dur or not dur or abs(src_dur - dur) > max(0.05, src_dur * 0.001):
        return False
    if not (src_frames and frames) or src_frames == frames:
        return True
    # 两边容器里记的帧数对不上，不一定是代理的问题：流拷贝剪出来的片子，元数据里的帧数
    # 常常不准（实测有写着 754、实际 634 的）。以前直接判失败，这类素材就永远用不上代理。
    # 差一两帧是最常见的（真机素材：原片记 19888、代理记 19889），直接算一致。
    # 差得多的，量代理的真实帧率，和原片的帧率对——只解码代理开头几秒。
    # （原先的做法是把代理整段解码一遍数帧：一条 5 分钟的素材要 25 秒，而这是在打开工程的会话锁里同步做的，
    #   升级或重启后第一次打开含两条这种素材的工程要卡 53 秒，期间所有剪辑操作都在排队——2026-12-05 真机实测。）
    if abs(src_frames - frames) <= max(2, src_frames // 1000):
        return True
    fps, measured = _video_fps(src), _proxy_sample_fps(proxy)
    return bool(fps and measured and abs(measured - fps) <= max(0.3, fps * 0.005))


def _proxy_usable(src):
    """这份素材的代理现在能不能用；能用就返回代理路径。"""
    dst = _proxy_file(src)
    if not dst or not os.path.isfile(dst):
        return None
    if dst not in _PROXY_VALID:
        try:
            _PROXY_VALID[dst] = os.path.getsize(dst) > 0 and _proxy_consistent(src, dst)
        except Exception as e:
            log.warning('proxy verify: ' + str(e)[:100])
            _PROXY_VALID[dst] = False
    return dst if _PROXY_VALID[dst] else None


def _proxy_needed(media):
    if media.get('kind') != 'video':
        return False
    src = media.get('path') or ''
    try:
        inside = os.path.realpath(src).startswith(os.path.realpath(DLDIR) + os.sep)
    except Exception:
        inside = False
    if not src or not inside or not os.path.isfile(src):
        return False        # 只给素材库里的视频做（定格静帧等本来就是小文件）
    # 720p 以内的 H.264 取帧本来就快，不值得再转一遍
    heavy = int(media.get('height') or 0) > PROXY_HEIGHT
    codec = str(media.get('videoCodec') or '').lower()
    return heavy or codec in ('hevc', 'h265', 'av1', 'vvc')


def _proxy_enqueue(src):
    dst = _proxy_file(src)
    if not dst or os.path.isfile(dst) or dst in _PROXY_FAILED:
        return
    with PROXY['lk']:
        waiting = [job[0] for job in PROXY['queue']]
        if PROXY['active']:
            waiting.append(PROXY['active']['src'])
        if src in waiting:
            return
        PROXY['queue'].append((src, dst))
        start = not PROXY['busy']
        PROXY['busy'] = True
    if start:
        threading.Thread(target=_proxy_worker, daemon=True).start()


def _proxy_status():
    with PROXY['lk']:
        return {'active': dict(PROXY['active']) if PROXY['active'] else None,
                'queued': len(PROXY['queue'])}


def _proxy_scan(doc):
    """素材箱里还缺代理的素材，排进后台队列。"""
    for m in (doc.get('project') or {}).get('media') or []:
        if _proxy_needed(m) and not _proxy_usable(m.get('path') or ''):
            _proxy_enqueue(m.get('path') or '')


def _proxy_make(src, dst):
    """把原片转成代理。耗时取决于解码原片（4K HEVC 约为片长的 3～4 倍），所以让出优先级、
    限制线程数，别和界面、剪辑引擎抢 CPU。"""
    os.makedirs(PROXY_DIR, exist_ok=True)
    # 临时文件要保留 .mp4 扩展名：ffmpeg 按扩展名认封装格式，叫 .part 会直接拒收
    tmp = '%s.%d.part.mp4' % (dst[:-4], os.getpid())
    threads = max(2, min(6, (os.cpu_count() or 4) - 2))
    env = dict(os.environ)
    for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'):
        env.pop(k, None)
    nice = ['nice', '-n', '10'] if shutil.which('nice') else []
    head = nice + ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-progress', 'pipe:1',
                   '-noautorotate', '-i', src]
    video = ['-vf', 'scale=trunc(iw*%d/ih/2)*2:%d' % (PROXY_HEIGHT, PROXY_HEIGHT),
             '-c:v', 'libx264', '-preset', 'superfast', '-crf', '28',
             '-g', str(PROXY_GOP), '-keyint_min', str(PROXY_GOP), '-sc_threshold', '0',
             '-pix_fmt', 'yuv420p', '-threads', str(threads),
             '-metadata', 'comment=' + PROXY_MARK, '-movflags', '+faststart']
    duration, _ = _video_facts(src)
    last_error = 'proxy_failed'
    proc = None
    # 音轨原样复制（时间轴对齐靠它）；个别编码进不了 MP4 时退一步不要音轨
    for audio in (['-map', '0:v:0', '-map', '0:a?', '-c:a', 'copy'], ['-map', '0:v:0', '-an']):
        try:
            os.remove(tmp)
        except OSError:
            pass
        proc = subprocess.Popen(head + audio + video + [tmp], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        try:
            for line in proc.stdout:        # -progress 每半秒吐一行 out_time=HH:MM:SS.ffffff
                if line.startswith('out_time='):
                    try:
                        hh, mm, ss = line[9:].strip().split(':')
                        done = int(hh) * 3600 + int(mm) * 60 + float(ss)
                    except ValueError:
                        continue
                    if duration > 0:
                        with PROXY['lk']:
                            if PROXY['active'] and PROXY['active']['src'] == src:
                                PROXY['active']['pct'] = int(min(99, done * 100 / duration))
        finally:
            err = proc.stderr.read()
            proc.wait()
        if proc.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            break
        last_error = (err.strip().splitlines() or ['proxy_failed'])[-1][:120]
    if proc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        _proxy_drop(tmp)
        raise RuntimeError(last_error)
    if not _proxy_consistent(src, tmp):
        _proxy_drop(tmp)
        raise RuntimeError('proxy_misaligned')
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)


def _proxy_drop(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _proxy_worker():
    while True:
        with PROXY['lk']:
            if not PROXY['queue']:
                PROXY['busy'] = False
                PROXY['active'] = None
                return
            src, dst = PROXY['queue'].pop(0)
            PROXY['active'] = {'src': src, 'name': os.path.basename(src), 'pct': 0}
        try:
            _proxy_make(src, dst)
            _PROXY_VALID[dst] = True
            _PROXY_FAILED.discard(dst)
            with PROXY['lk']:
                PROXY['gen'] += 1       # 预览工程要重新镜像一次才会用上它
            addlog('预览代理已生成：' + os.path.basename(src))
        except Exception as e:
            _PROXY_FAILED.add(dst)     # 本次运行内不再重试，免得每条命令都去撞同一个失败
            log.warning('proxy %s: %s' % (os.path.basename(src), str(e)[:140]))


def _proxy_init():
    """启动时收尾：清掉上次没写完的半截代理，认领上次没跑完的转码进程。"""
    try:
        os.makedirs(PROXY_DIR, exist_ok=True)
        for name in os.listdir(PROXY_DIR):
            if '.part' in name:
                _proxy_drop(os.path.join(PROXY_DIR, name))
    except OSError:
        pass
    try:
        # 模式里带个 [c]，免得 pkill 匹配到自己的命令行
        subprocess.run(['pkill', '-f', PROXY_MARK[:9] + '[c]' + PROXY_MARK[10:]],
                       capture_output=True, timeout=10)
    except Exception:
        pass


_proxy_init()


def _export_is_playable(path):
    """成片文件写完整了没有：读得出时长算完整。导出中途被打断的文件缺收尾信息，读不出时长。"""
    try:
        return float(_video_duration(path) or 0) > 0
    except (TypeError, ValueError):
        return False


def _same_content(a, b):
    """两个文件是不是逐字节相同（边读边比，不整份读进内存）。读不了的按不同处理：宁可多放一份，不能误删。"""
    try:
        with open(a, 'rb') as fa, open(b, 'rb') as fb:
            while True:
                ca, cb = fa.read(1 << 20), fb.read(1 << 20)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def _library_twin(path, out_dir):
    """素材库这个文件夹里是不是已经有一部和 path 逐字节相同的成片；有就返回它的路径。

    真机上就有这种情形（2026-12-05 实测）：一部 32 秒的成片导出完成后没搬进素材库，用户没看到成片、后来又导了三次，
    素材库里三部和它逐字节相同。把这份「丢失的」再补进去就是第四份重复的。"""
    try:
        size = os.path.getsize(path)
        names = os.listdir(out_dir)
    except OSError:
        return None
    for name in names:
        other = os.path.join(out_dir, name)
        try:
            if not os.path.isfile(other) or os.path.getsize(other) != size:
                continue
        except OSError:
            continue
        if _same_content(path, other):
            return other
    return None


def _exports_recover(names):
    """把上次没走完的导出收尾（启动后在后台跑）。

    导出中途应用被停掉（升级、重启），引擎写在 exports/ 的文件没人管。真机上留着 4 个共 2.1GB（2026-12-05 实测）：
    两个是引擎的隐藏临时文件（写了一半），另两个是完整能播的成片——其中一个 28 分钟——只是没来得及搬进素材库的「剪辑」。
    所以不能整个目录清掉：写了一半的删，完整的补搬进「剪辑」。
    """
    if not privacy_accepted():
        return
    removed = delivered = duplicates = 0
    for name in names:
        if not privacy_accepted():
            break               # 收尾到一半用户撤回了授权：剩下的不动
        path = os.path.join(EDITOR_ROOT, 'exports', name)
        try:
            if not os.path.isfile(path):
                continue
            # 只动引擎写出来的文件：隐藏的临时文件（.edit-xxx.concat-video.mp4）和成片（edit-xxx.mp4）。
            # 别的文件不知道是谁放的，留着
            if not (name.startswith('.') or name.startswith('edit-')):
                continue
            if not name.startswith('.') and _export_is_playable(path):
                out_dir = safe_path(DLDIR, '剪辑')
                os.makedirs(out_dir, exist_ok=True)
                # 文件名用成片写完的时刻：用户在素材库里按日期找得到它
                stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(os.path.getmtime(path)))
                final = safe_path(out_dir, '%s-%s.mp4' % (_export_prefix(''), stamp))
                twin = _library_twin(path, out_dir)
                if twin:
                    os.remove(path)                           # 素材库里已经有同一部（逐字节相同）：这份重复的清掉
                    duplicates += 1
                    addlog('之前没搬进「剪辑」的成片素材库里已经有了（' + os.path.basename(twin) + '，内容相同），没有重复放')
                    continue
                # 素材库里没有同一部（同名但内容不同的，是上次搬到一半被停掉留下的坏文件）——放好的进去
                _deliver_finished(path, final)
                delivered += 1
                addlog('上次导出完成但没搬进「剪辑」的成片已补上：' + os.path.basename(final))
                continue
            os.remove(path)
            removed += 1
        except OSError as e:
            log.warning('exports recover %s: %s' % (name, str(e)[:80]))
    if removed:
        addlog('已清理上次没导完的半截文件 %d 个' % removed)
    if delivered:
        _library_changed()


def _render_part_names():
    """素材库的成片文件夹里有没有上次渲染到一半留下的临时文件（*.luna.part）。"""
    found = []
    for folder in ('剪辑', '自动剪辑', '拼接'):
        try:
            d = safe_path(DLDIR, folder)
            found.extend(os.path.join(d, n) for n in os.listdir(d) if n.endswith(RENDER_PART))
        except OSError:
            continue
    return found


def _render_parts_cleanup(paths):
    """清掉素材库成片文件夹里上次渲染到一半留下的临时文件（*.luna.part）。

    只清传进来的这份清单（启动时列好的），不现列：收尾线程可能要跑十几秒（补搬一个 2GB 的成片），期间用户
    也许已经发起了新的渲染——那时新出现的临时文件是正在写的，删了会让这次渲染白做。"""
    n = 0
    for path in paths:
        try:
            os.remove(path)
            n += 1
        except OSError:
            pass
    if n:
        addlog('已清理上次没渲染完的成片临时文件 %d 个' % n)


def _startup_tidy(names, parts):
    """启动后的收尾（后台线程）：先收尾上次没走完的导出，再清掉素材库里渲染到一半的临时文件。"""
    if not privacy_accepted():
        return
    try:
        _exports_recover(names)
    except Exception as e:
        log.warning('exports recover: ' + str(e)[:80])
    _render_parts_cleanup(parts)


def _exports_init():
    """启动时看一眼有没有上次剩下的东西：exports/ 里的导出残留、素材库里的渲染临时文件。有就在后台收尾
    （搬一个 2GB 的成片要十几秒，不能卡住启动）。两份清单都在开始对外服务之前列：这时的文件不可能是本次运行产生的。"""
    d = os.path.join(EDITOR_ROOT, 'exports')
    try:
        os.makedirs(d, exist_ok=True)
        names = os.listdir(d)
    except OSError:
        names = []
    parts = _render_part_names() if privacy_accepted() else []
    if names or parts:
        threading.Thread(target=_startup_tidy, args=(names, parts), daemon=True).start()


_exports_init()


def _preview_mem_limit():
    """预览引擎的内存上限：启动它那一刻「还可用」的内存的 35%，600MB～1.5GB。

    按可用内存而不是总量算：NAS 上别的服务把内存吃光、系统已经在用交换分区的时候，
    再放任预览引擎涨到 2GB 只会大家一起卡。取值时机放在预览引擎刚启动时（上一个已经释放）。"""
    try:
        with open('/proc/meminfo') as f:
            info = dict((ln.split(':', 1)[0], int(ln.split()[1])) for ln in f if ':' in ln)
        avail = int(info.get('MemAvailable') or info.get('MemTotal') or 0) * 1024
    except (OSError, ValueError, IndexError):
        return 2 << 30
    if not avail:
        return 2 << 30
    return max(600 << 20, min(int(avail * 0.35), 1536 << 20))


def _engine_rss(pid):
    try:
        with open('/proc/%d/status' % pid) as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


# 用原片渲染时引擎每帧都会涨内存，而上限要到下一次请求前才检查——一帧之内涨多少管不住
# （NAS 上实测一帧最多涨七八百 MB）。所以留出一帧的余量：超过上限的 55% 就重开；
# 走原片时另加一道，连续渲染这么多帧也重开
PREVIEW_RSS_FRACTION = 0.55
PREVIEW_ORIGINAL_RENDERS = 5


def _preview_engine():
    """预览专用引擎进程。渲染原片（代理还没好的那段时间）会把内存越吃越大：
    内存涨到上限的余量线、或连续渲染若干帧原片，就重开。"""
    eng = PREVIEW['engine']
    if eng is not None:
        fed_up = PREVIEW.get('originals') and PREVIEW.get('renders', 0) >= PREVIEW_ORIGINAL_RENDERS
        limit = PREVIEW.get('mem_limit') or _preview_mem_limit()
        if eng.alive() and not fed_up and _engine_rss(eng.p.pid) < limit * PREVIEW_RSS_FRACTION:
            return eng
        try:
            eng.close()
        except Exception:
            pass
        PREVIEW.update({'engine': None, 'loaded': False, 'rev': -2, 'gen': -1})
    b = _concat_engine_binary()
    if not b:
        raise RuntimeError('concat_engine_missing')
    # 优先级排在编辑引擎（0）和代理转码（10）之后：解码原片时它会把 CPU 吃满，不降的话
    # 编辑命令会被拖慢、代理也转得慢。高清帧慢一点有低清垫图顶着，这两件事没有替代
    eng = ConcatEngine(b, EDITOR_ROOT + ':' + DLDIR, nice=12,
                       stderr_path=os.path.join(EDITOR_ROOT, 'engine-preview.log'))
    PREVIEW['engine'] = eng
    PREVIEW['mem_limit'] = _preview_mem_limit()
    PREVIEW['renders'] = 0
    return eng


def _preview_sync(eng, proj, rev):
    """让预览工程跟上编辑工程：编辑过、或代理生成情况变了，就重新镜像一份并让预览引擎
    重开它（对已打开的工程再发 open 不会重新读盘，实测必须先 close）。"""
    with PROXY['lk']:
        gen = PROXY['gen']
    if PREVIEW['loaded'] and PREVIEW['rev'] == rev and PREVIEW['gen'] == gen and PREVIEW['project'] == proj:
        return
    with EDIT_SESSION['lock']:
        try:
            with open(os.path.join(proj, 'concat.json'), encoding='utf-8') as f:
                doc = json.load(f)
        except (OSError, ValueError):
            raise RuntimeError('project_read_failed')
    originals = False
    for m in doc.get('media') or []:
        if m.get('kind') != 'video':
            continue
        proxy = _proxy_usable(m.get('path') or '')
        if proxy:
            m['path'] = proxy
        elif _proxy_needed(m):
            originals = True          # 还有没转好代理的 4K 素材：这一帧可能要走原片
    os.makedirs(PREVIEW_PROJECT, exist_ok=True)
    tmp = os.path.join(PREVIEW_PROJECT, 'concat.json.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(PREVIEW_PROJECT, 'concat.json'))
    if PREVIEW['loaded']:
        try:
            eng.tool('project_close', {'path': PREVIEW_PROJECT, 'save': False}, 60)
        except RuntimeError:
            pass
    eng.tool('project_open', {'path': PREVIEW_PROJECT}, 120)
    PREVIEW.update({'rev': rev, 'gen': gen, 'project': proj, 'loaded': True, 'originals': originals})


@app.route('/api/editor/preview')
def api_editor_preview():
    t = max(0.0, float(request.args.get('time', 0) or 0))
    with PREVIEW_GEN['lk']:
        PREVIEW_GEN['n'] += 1
        mine = PREVIEW_GEN['n']
    out = os.path.join(EDITOR_ROOT, 'preview.png')
    try:
        with PREVIEW['lock']:
            with PREVIEW_GEN['lk']:
                stale = PREVIEW_GEN['n'] != mine
            if stale:
                # 排在后面的时候又来了更新的预览请求：这一帧没人要了，直接让位
                return '', 204
            with EDIT_SESSION['lock']:
                if EDIT_SESSION['engine'] is None:
                    abort(404)
                proj, rev = EDIT_SESSION['project'], EDIT_SESSION['rev']
            eng = _preview_engine()
            _preview_sync(eng, proj, rev)
            args = {'path': PREVIEW_PROJECT, 'time': t, 'width': 1280, 'output': out}
            r = eng.tool('preview_frame', args, 120)
            if not r.get('isError'):
                PREVIEW['renders'] = PREVIEW.get('renders', 0) + 1
            if r.get('isError'):
                # 预览工程引用的文件可能已经不在了（比如刚清掉代理）：重新镜像一次再试。
                # 引擎报错时不会写新图，不处理的话接口会拿上一帧的旧图冒充成功。
                PREVIEW['rev'] = -2
                _preview_sync(eng, proj, rev)
                r = eng.tool('preview_frame', args, 120)
                if r.get('isError'):
                    # 还是不行：这个预览进程状态已经不对了，重开一个，下一帧从头来
                    try:
                        eng.close()
                    except Exception:
                        pass
                    PREVIEW.update({'engine': None, 'loaded': False, 'rev': -2})
                    raise RuntimeError((r.get('text') or 'preview_failed')[:120])
            if not os.path.isfile(out):
                abort(404)
            jpg = os.path.join(EDITOR_ROOT, 'preview.jpg')
            try:
                from PIL import Image
                with Image.open(out) as im:
                    im.convert('RGB').save(jpg, 'JPEG', quality=85)
                resp = send_file(jpg, mimetype='image/jpeg', max_age=0)
            except Exception:
                resp = send_file(out, mimetype='image/png', max_age=0)
    except RuntimeError as e:
        return jsonify({'ok': False, 'error': str(e)[:120]}), 503
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/editor/proxy/status')
def api_editor_proxy_status():
    return jsonify(dict(_proxy_status(), ok=True))


def _editor_reset():
    """关掉剪辑相关的引擎进程、清掉剪辑工作台的全部数据（工程、代理、预览工程、临时文件）。"""
    for session in (EDIT_SESSION, PREVIEW):
        with session['lock']:
            try:
                if session['engine'] is not None:
                    session['engine'].close()
            except Exception:
                pass
            session['engine'] = None
    EDIT_SESSION['project'] = ''
    PREVIEW.update({'rev': -2, 'gen': -1, 'project': '', 'loaded': False})
    # 后台的代理转码：排队的不做了，正在转的那个杀掉。不处理的话，清完之后它还会把
    # 剩下的素材接着转成低分辨率副本写回来
    with PROXY['lk']:
        PROXY['queue'] = []
        PROXY['active'] = None
        PROXY['gen'] += 1
    _PROXY_VALID.clear()
    _PROXY_FAILED.clear()
    try:
        subprocess.run(['pkill', '-f', PROXY_MARK[:9] + '[c]' + PROXY_MARK[10:]],
                       capture_output=True, timeout=10)
    except Exception:
        pass
    shutil.rmtree(EDITOR_ROOT, ignore_errors=True)


# ---- 抠像模型 ----
# 人像抠像靠 RobustVideoMatting 的 rvm-mobilenetv3（GPL-3.0）。应用镜像里预置了一份
# （/opt/cutout-models/），第一次用到时拷进状态目录（升级容器不丢），再把引擎的数据
# 目录指过去；镜像里没有时才让 NAS 自己从上游 Release 下载（校验 sha256）。
# 模型不在位时引擎照样把导出跑完，但成片是全黑的——所以导出前必须校验。
CUTOUT_MODEL = {'file': 'rvm-mobilenetv3.onnx',
                'url': 'https://github.com/PeterL1n/RobustVideoMatting/releases/download/'
                       'v1.0.0/rvm_mobilenetv3_fp32.onnx',
                'sha256': '88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828',
                'size': 14975696, 'license': 'GPL-3.0',
                'home': 'https://github.com/PeterL1n/RobustVideoMatting'}
CUTOUT_BUNDLED = '/opt/cutout-models/rvm-mobilenetv3.onnx'     # 商店版与官方 Docker 镜像预置
CUTOUT_TASK = {'state': 'idle', 'received': 0, 'total': 0, 'error': ''}
cutout_lk = threading.Lock()
_CUTOUT_VERIFIED = {'key': None}


def _cutout_model_file():
    return os.path.join(STATE_DIR, 'cutout-models', CUTOUT_MODEL['file'])


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _cutout_model_ready():
    """状态目录里的模型在不在、对不对（sha256 只在文件变化后算一次）。"""
    p = _cutout_model_file()
    try:
        if not os.path.isfile(p) or os.path.getsize(p) != CUTOUT_MODEL['size']:
            return False
        key = (p, os.path.getmtime(p))
    except OSError:
        return False
    if _CUTOUT_VERIFIED['key'] == key:
        return True
    if _sha256_file(p) != CUTOUT_MODEL['sha256']:
        log.warning('cutout model checksum mismatch, discarding')
        _proxy_drop(p)
        return False
    _CUTOUT_VERIFIED['key'] = key
    return True


def _cutout_seed():
    """镜像里预置了模型就直接放进状态目录。国内 NAS 直连 GitHub 多半拉不动（实测下到
    62% 就卡死），只靠首次使用时下载，这个功能对大多数用户等于没有。"""
    dst = _cutout_model_file()
    if not os.path.isfile(CUTOUT_BUNDLED) or _cutout_model_ready():
        return
    with cutout_lk:
        if CUTOUT_TASK['state'] == 'downloading' or _cutout_model_ready():
            return
        _copy_bundled_cutout(dst)


def _copy_bundled_cutout(dst):
    try:
        if os.path.getsize(CUTOUT_BUNDLED) != CUTOUT_MODEL['size'] or \
                _sha256_file(CUTOUT_BUNDLED) != CUTOUT_MODEL['sha256']:
            return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(CUTOUT_BUNDLED, dst + '.part')
        os.replace(dst + '.part', dst)
        log.info('cutout model seeded from image')
    except Exception as e:
        log.warning('cutout seed: ' + str(e)[:100])


def _cutout_link(eng):
    """让引擎能找到模型：引擎在 <数据目录>/cutout-models/ 下找，而数据目录在容器
    可写层里（应用升级即丢），所以模型本体放状态目录，这里把引擎那一侧接过去。"""
    # 也支持直接打开已有抠像工程，此时浏览器可能尚未请求模型状态。
    _cutout_seed()
    ready = _cutout_model_ready()
    try:
        data_dir = ((_eng(eng, 'concat_version', {}, 30).get('json') or {}).get('dirs') or {}).get('data') or ''
        if not data_dir:
            return ready
        eng_dir = os.path.join(data_dir, 'cutout-models')
        mine = os.path.join(STATE_DIR, 'cutout-models')
        if os.path.isfile(os.path.join(eng_dir, CUTOUT_MODEL['file'])):
            return True
        if not ready:
            return False
        if os.path.islink(eng_dir):
            if os.path.realpath(eng_dir) == os.path.realpath(mine):
                return True
            os.unlink(eng_dir)
        elif os.path.isdir(eng_dir):
            if os.listdir(eng_dir):
                # 那边已经有别的模型（比如 Concat 图形版下载过）：不动它，拷一份过去
                shutil.copy2(_cutout_model_file(), os.path.join(eng_dir, CUTOUT_MODEL['file']))
                return True
            os.rmdir(eng_dir)
        # 无桌面环境的新容器里，concat_version 返回的目录还未创建。
        os.makedirs(data_dir, exist_ok=True)
        os.symlink(mine, eng_dir)
        return True
    except Exception as e:
        log.warning('cutout link: ' + str(e)[:120])
        return False


def _cutout_download_worker():
    try:
        size = CUTOUT_MODEL['size']
        with cutout_lk:
            CUTOUT_TASK.update({'state': 'downloading', 'received': 0, 'total': size, 'error': ''})
        os.makedirs(os.path.join(STATE_DIR, 'cutout-models'), exist_ok=True)
        dst = _cutout_model_file()
        tmp = dst + '.part'
        attempts = 0
        while True:
            have = os.path.getsize(tmp) if os.path.isfile(tmp) else 0
            if have >= size:
                break
            attempts += 1
            if attempts > 12:
                raise RuntimeError('download_incomplete')
            headers = {'User-Agent': 'luna-sync/1.2'}
            if have:
                headers['Range'] = 'bytes=%d-' % have      # 上次断在哪，就从哪接着来
            req = urllib.request.Request(CUTOUT_MODEL['url'], headers=headers)
            try:
                # 每次请求都从零打开文件句柄时才用 'wb'；续传时追加
                with urllib.request.urlopen(req, timeout=30) as resp, \
                        open(tmp, 'ab' if have and resp.status == 206 else 'wb') as f:
                    if have and resp.status != 206:
                        have = 0                          # 服务器不认续传：从头来
                    with cutout_lk:
                        CUTOUT_TASK['received'] = have
                    last = time.time()
                    while True:
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        if time.time() - last > 0.25:
                            last = time.time()
                            with cutout_lk:
                                CUTOUT_TASK['received'] = have
            except Exception as e:
                if os.path.isfile(tmp) and os.path.getsize(tmp) >= size:
                    break
                log.warning('cutout model download (attempt %d): %s' % (attempts, str(e)[:100]))
                time.sleep(min(2 * attempts, 10))
        os.replace(tmp, dst)
        if not _cutout_model_ready():
            raise RuntimeError('checksum_mismatch')
        with cutout_lk:
            CUTOUT_TASK.update({'state': 'ready', 'received': size})
        addlog('AI 抠像模型已就绪（rvm-mobilenetv3，RobustVideoMatting / GPL-3.0）')
    except Exception as e:
        _proxy_drop(_cutout_model_file() + '.part')
        log.warning('cutout model download: ' + str(e)[:160])
        with cutout_lk:
            CUTOUT_TASK.update({'state': 'error', 'error': str(e)[:200]})


def _cutout_state():
    _cutout_seed()
    with cutout_lk:
        task = dict(CUTOUT_TASK)
    if _cutout_model_ready():
        task['state'] = 'ready'
    elif task['state'] == 'ready':
        task['state'] = 'idle'
    task['license'] = CUTOUT_MODEL['license']
    task['home'] = CUTOUT_MODEL['home']
    task['size'] = CUTOUT_MODEL['size']
    return task


WHISPER_BUNDLED = '/opt/whisper-models'


def _whisper_local_model(size):
    """优先用用户放入的完整模型。旧容器复制中断时直接读镜像，避免混用两份文件。"""
    for root in (os.path.join(STATE_DIR, 'whisper-models'), WHISPER_BUNDLED):
        path = os.path.join(root, 'faster-whisper-' + size)
        def present(name):
            f = os.path.join(path, name)
            return os.path.isfile(f) and os.path.getsize(f) > 0
        try:
            if (all(present(f) for f in ('model.bin', 'config.json', 'tokenizer.json'))
                    and (present('vocabulary.txt') or present('vocabulary.json'))):
                return path
        except OSError:
            continue
    return None


def _whisper_models():
    return [{'size': s, 'ready': bool(_whisper_local_model(s))} for s in ('base', 'tiny', 'small')]


@app.route('/api/editor/models')
def api_editor_models():
    return jsonify({'ok': True, 'whisper': _whisper_models(), 'cutout': _cutout_state()})


@app.route('/api/editor/cutout/status')
def api_editor_cutout_status():
    return jsonify(_cutout_state())


@app.route('/api/editor/cutout/prepare', methods=['POST'])
def api_editor_cutout_prepare():
    _cutout_seed()
    if not _cutout_model_ready():
        with cutout_lk:
            busy = CUTOUT_TASK['state'] == 'downloading'
            if not busy:
                CUTOUT_TASK.update({'state': 'downloading', 'received': 0,
                                    'total': CUTOUT_MODEL['size'], 'error': ''})
        if not busy:
            threading.Thread(target=_cutout_download_worker, daemon=True).start()
    return jsonify(_cutout_state())


# 边缘羽化，按画面宽度的比例（引擎默认 0.01：4K 素材就是 38px，导出 1080p 时轮廓外一圈近 20px 的光晕）。
# 实测 0.002 光晕基本消失，发丝边缘仍然柔和
CUTOUT_FEATHER = 0.002


@app.route('/api/editor/cutout', methods=['POST'])
def api_editor_cutout():
    """给选中片段开/关人像抠像。模型不在位时拒绝——否则导出会是黑片。"""
    data = request.json or {}
    clip_id = str(data.get('clipId') or '')
    turn_on = bool(data.get('on'))
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        try:
            eng, proj = _edit_engine()
            doc = _edit_doc(eng, proj)
            clip = _edit_clip(doc, clip_id)
            if not clip or clip.get('kind') != 'video':
                return jsonify({'ok': False, 'error': '请先选中一个视频片段'}), 400
            if turn_on and not _cutout_link(eng):
                return jsonify({'ok': False, 'error': 'cutout_model_missing'}), 409
            _eng(eng, 'edit_apply', {'path': proj, 'command': {
                'op': 'setClipCutout', 'clipId': clip_id,
                'cutout': {'mode': 'auto', 'subject': 'person', 'feather': CUTOUT_FEATHER} if turn_on else None}}, 120)
            _edit_save(eng, proj)
        except (EngineRefused, RuntimeError) as e:
            return jsonify({'ok': False, 'error': str(e)[:200]}), 400
        return jsonify(_edit_view(eng, proj))


# ---- 导出 ----
EXTASK = {'running': False, 'phase': '', 'stage': '', 'pct': 0, 'error': '', 'output': '',
          'engine_error': '', 'job': ''}
extask_lk = threading.Lock()
EXPORT_STALL_SEC = 1800


def _engine_error_tail():
    """导出失败时把引擎 stderr 的末尾带出来（Vulkan/编码器报错只写在那里）。"""
    try:
        with open(os.path.join(EDITOR_ROOT, 'engine.log'), 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4000))
            lines = f.read().decode('utf-8', 'replace').strip().splitlines()
        return '\n'.join(lines[-4:])[:600]
    except Exception:
        return ''


def _export_worker(eng, proj, args, out, lang=''):
    # export_start → 轮询真实进度 → 成片落到 剪辑/。不设固定轮数上限：慢机器上
    # 长片动辄几十分钟，按进度停滞半小时才判卡死。
    finished = False
    try:
        with extask_lk:
            EXTASK.update({'running': True, 'phase': '渲染中', 'stage': 'starting', 'pct': 0,
                           'error': '', 'output': '', 'engine_error': '', 'job': ''})
        r = _eng(eng, 'export_start', args, 60)
        job = (r.get('json') or {}).get('job')
        if not job:
            raise RuntimeError((r.get('text') or 'export_failed')[:160])
        with extask_lk:
            EXTASK['job'] = job
        last_frac, last_move, st = -1.0, time.time(), {}
        while True:
            st = eng.tool('export_status', {'job': job}, 60).get('json') or {}
            frac = float(st.get('fraction') or 0)
            if frac < last_frac - 0.05:
                # 渲染完之后的收尾阶段，引擎的 fraction 会从 0 重新计：这是换了阶段，不是卡死
                last_frac, last_move = frac, time.time()
            with extask_lk:
                # 进度只增不减：收尾阶段 fraction 归 0，界面不能从 98% 掉回 0%
                EXTASK['pct'] = max(EXTASK['pct'], int(min(99, frac * 100)))
                if st.get('stage'):
                    EXTASK['stage'] = str(st['stage'])[:24]
            if st.get('state') in ('done', 'failed', 'cancelled'):
                break
            if frac > last_frac + 1e-9:
                last_frac, last_move = frac, time.time()
            elif time.time() - last_move > EXPORT_STALL_SEC:
                try:
                    eng.tool('export_cancel', {'job': job}, 30)
                except Exception:
                    pass
                raise RuntimeError('export_stalled')
            time.sleep(1)
        state = str(st.get('state') or '')
        if state != 'done':
            raise RuntimeError('export_' + (state or 'failed'))
        if not os.path.isfile(out) or os.path.getsize(out) == 0:
            raise RuntimeError('export_empty')
        finished = True
        out_dir = safe_path(DLDIR, '剪辑')
        os.makedirs(out_dir, exist_ok=True)
        final = safe_path(out_dir, '%s-%s.mp4' % (_export_prefix(lang), time.strftime('%Y%m%d-%H%M%S')))
        _deliver_finished(out, final)
        _library_changed()
        addlog('剪辑工作台导出：' + os.path.basename(final))
        with extask_lk:
            EXTASK.update({'running': False, 'phase': 'done', 'stage': 'done', 'pct': 100,
                           'output': '剪辑/' + os.path.basename(final)})
    except Exception as e:
        log.warning('editor export: ' + str(e)[:160])
        try:
            # 没写完的（或者根本没开始）删掉。成片已经写完、只是没放进素材库（比如空间不够）的留着：
            # 以前是连它一起删掉，几十分钟的渲染白费；现在下次启动会自动补放进「剪辑」
            if os.path.isfile(out) and not finished:
                os.remove(out)
        except OSError:
            pass
        with extask_lk:
            EXTASK.update({'running': False, 'phase': 'error',
                           # 成片已经渲染完、只是没放进素材库（多半是空间不够）：这是个单独的错误码，界面要告诉用户
                           # 成片还在、重启后会自动补放。别的错误照旧把原因给出来
                           'error': 'export_deliver_failed' if finished else str(e)[:200],
                           'engine_error': (str(e)[:200] + ' | ' + _engine_error_tail())[-400:] if finished else _engine_error_tail()})


@app.route('/api/editor/export', methods=['POST'])
def api_editor_export():
    opts = request.json or {}
    codec = str(opts.get('codec') or 'h264').lower()
    if codec not in ('h264', 'hevc', 'av1'):
        return jsonify({'ok': False, 'error': 'invalid_codec'}), 400
    lang = str(opts.get('lang') or '')[:8]        # 成片文件名的前缀跟界面语言走

    def fail(err, status=400):
        with extask_lk:
            EXTASK.update({'running': False, 'phase': 'error', 'stage': '',
                           'error': err, 'engine_error': ''})
        return jsonify({'ok': False, 'error': err}), status

    # 先占住导出位：检查和置位必须是同一步，否则两个并发请求都能开渲染
    with extask_lk:
        if EXTASK['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        EXTASK.update({'running': True, 'phase': '排队中', 'stage': 'queued', 'pct': 0,
                       'error': '', 'output': '', 'engine_error': '', 'job': ''})
    try:
        with EDIT_SESSION['lock']:
            if EDIT_SESSION['engine'] is None:
                return fail('no_session')
            try:
                eng, proj = _edit_engine()
                doc = _edit_doc(eng, proj)
            except (EngineRefused, RuntimeError) as e:
                return fail(str(e)[:200], 500)
            clips = _edit_clips(doc)
            if not clips:
                return fail('时间轴是空的，先添加片段')
            if any(c.get('cutout') for c in clips) and not _cutout_link(eng):
                return fail('cutout_model_missing', 409)
            settings = doc.get('settings') or {}
            args = {'path': proj, 'codec': codec,
                    'output': os.path.join(EDITOR_ROOT, 'exports', 'edit-%s.mp4'
                                           % time.strftime('%Y%m%d-%H%M%S'))}
            # 引擎的 width/height 是输出画幅：只给 height 会得到 1920×720 这种两侧带
            # 黑边的帧，选 4K 更会变成 1920×2160 的竖长帧。宽度必须按时间轴比例一起给。
            height = int(opts.get('height') or 0)
            if height:
                height = max(240, min(4320, height))
                tw = float(settings.get('width') or 1920)
                th = float(settings.get('height') or 1080)
                args['height'] = height
                args['width'] = max(2, int(round(height * tw / th / 2.0)) * 2)
            if opts.get('crf') not in (None, ''):
                args['crf'] = max(10, min(36, int(opts.get('crf'))))
    except Exception:
        with extask_lk:
            EXTASK['running'] = False
        raise
    threading.Thread(target=_export_worker, args=(eng, proj, args, args['output'], lang), daemon=True).start()
    return jsonify({'ok': True, 'started': True})


@app.route('/api/editor/export/status')
def api_editor_export_status():
    with extask_lk:
        return jsonify(dict(EXTASK))


@app.route('/api/editor/export/cancel', methods=['POST'])
def api_editor_export_cancel():
    with extask_lk:
        job, running = EXTASK['job'], EXTASK['running']
    if not running:
        return jsonify({'ok': True})
    if job:
        with EDIT_SESSION['lock']:
            try:
                EDIT_SESSION['engine'].tool('export_cancel', {'job': job}, 30)
            except Exception:
                pass
    return jsonify({'ok': True})


@app.route('/api/editor/effects')
def api_editor_effects():
    """Concat 特效目录（128 项：filter/effect/transition/audio），本地缓存。"""
    catalog = os.path.join(os.path.dirname(__file__), 'concat_effects_catalog.json')
    try:
        with open(catalog, encoding='utf-8') as f:
            return jsonify({'ok': True, 'effects': json.load(f)})
    except Exception:
        with EDIT_SESSION['lock']:
            eng, proj = _edit_engine()
            return jsonify({'ok': True, 'effects': _eng(eng, 'effects_list', {}, 120).get('json') or []})


@app.route('/api/editor/fonts')
def api_editor_fonts():
    """这台机器上剪辑引擎实际能用的字体：界面里的字体下拉按它来列。"""
    try:
        cat = font_catalog.get()
        return jsonify(dict({'ok': True, 'ready': cat.ready}, **cat.api_list()))
    except Exception as e:
        log.warning('fonts: ' + str(e)[:160])
        return jsonify({'ok': False, 'error': str(e)[:120]}), 500


def _font_style_args():
    """字体接口共用的两个参数：字重（整数）和是不是斜体。缺的字由哪个字体来画和这两个有关"""
    try:
        weight = int(float(request.args.get('weight', '400')[:6]))
    except ValueError:
        weight = 400
    return weight, str(request.args.get('italic', '')).lower() in ('1', 'true', 'yes')


@app.route('/api/editor/fonts/check')
def api_editor_fonts_check():
    """这个字体名实际对应哪个字体、这段文字里有哪些字它画不了（会由哪个字体来画）。"""
    try:
        cat = font_catalog.get()
        weight, italic = _font_style_args()
        out = cat.check(request.args.get('family', '')[:200], (request.args.get('text') or '')[:4000], weight, italic)
        return jsonify(dict({'ok': True, 'ready': cat.ready}, **out))
    except Exception as e:
        log.warning('fonts check: ' + str(e)[:160])
        return jsonify({'ok': False, 'error': str(e)[:120]}), 500


@app.route('/api/editor/fonts/sample')
def api_editor_fonts_sample():
    """样张：所选字体把这段文字画出来的样子（透明底 PNG，2 倍大小）。文字里字体没有的字照引擎的规矩退到兜底字体。"""
    raw = request.args.get('family', '')[:200]
    text = (request.args.get('text') or '')[:200]
    try:
        weight, italic = _font_style_args()
        png = font_catalog.get().render_sample(raw, weight, text, px=80, italic=italic)
    except Exception as e:
        log.warning('fonts sample: ' + str(e)[:160])
        png = None
    if png is None:
        return jsonify({'ok': False, 'error': 'no_glyph'}), 404
    resp = Response(png, mimetype='image/png')
    resp.headers['Cache-Control'] = 'private, max-age=86400'
    return resp


@app.route('/api/editor/captions', methods=['POST'])
def api_editor_captions():
    """手工放一组字幕（时间轴上的 start/end 秒 + text）。"""
    caps = (request.json or {}).get('captions') or []
    clean = []
    for c in caps[:2000]:
        try:
            s, e = max(0.0, float(c.get('start'))), max(0.0, float(c.get('end')))
            text = str(c.get('text') or '').strip()
        except (TypeError, ValueError, AttributeError):
            continue
        if text and e > s:
            clean.append({'start': round(s, 3), 'end': round(e, 3), 'text': text[:200]})
    if not clean:
        return jsonify({'ok': False, 'error': 'captions_required'}), 400
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        try:
            eng, proj = _edit_engine()
            # 空时间轴上放的字幕会占掉最底层轨道，之后再加视频会被引擎静默丢弃
            if not any(c.get('kind') == 'video' for c in _edit_clips(_edit_doc(eng, proj))):
                return jsonify({'ok': False, 'error': '先添加视频片段，再放字幕'}), 400
            _eng(eng, 'captions_add', {'path': proj, 'captions': clean, 'style': CAPTION_STYLE}, 300)
            _edit_save(eng, proj)
        except (EngineRefused, RuntimeError) as e:
            return jsonify({'ok': False, 'error': str(e)[:200]}), 400
        return jsonify(_edit_view(eng, proj))


# ---- AI 字幕 ----
# 字幕样式：引擎默认的 0.04 帧高在手机上看太小，中文加深色底条才够清楚
CAPTION_STYLE = {'fontSize': 0.056, 'fontWeight': 600, 'color': '#ffffff', 'shadow': True,
                 'background': '#000000b3', 'backgroundPaddingX': 0.012, 'backgroundPaddingY': 0.009}
CAPTION_MAX_CHARS = 18
CAPTION_MAX_SEC = 5.0
TRTASK = {'running': False, 'phase': '', 'error': '', 'count': 0, 'clipId': ''}
trtask_lk = threading.Lock()


def _caption_text(text):
    """转写结果里的中文常带多余空格（「今天 天气 真不错」），去掉字与字之间的空白；
    句尾的逗号句号也不带上屏。"""
    text = re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])', '', str(text or '').strip())
    text = text.rstrip('，,。；;、：: \u3000')
    # 英文句尾的句点同样不上屏；问号感叹号要留着
    return text[:-1].rstrip() if text.endswith('.') else text


def _caption_chunks(start, end, text, words=None):
    """一段转写 → 若干条字幕。有词级时间戳就按标点/长度断在词的边界上；
    没有就按标点断句、再按字数比例摊时间。"""
    ws = [w for w in (words or []) if getattr(w, 'word', None)]
    if ws:
        groups, cur = [], []
        for w in ws:
            cur.append(w)
            said = _caption_text(''.join(x.word for x in cur))
            ends_clause = w.word.rstrip()[-1:] in '，。！？；,.!?;:：、'
            if ends_clause or len(said) >= CAPTION_MAX_CHARS or (cur[-1].end - cur[0].start) >= CAPTION_MAX_SEC:
                groups.append(cur)
                cur = []
        if cur:
            groups.append(cur)
        # 末尾太短的半句并回上一条
        if len(groups) > 1 and len(_caption_text(''.join(x.word for x in groups[-1]))) < 4:
            groups[-2].extend(groups.pop())
        out = []
        for g in groups:
            said = _caption_text(''.join(x.word for x in g))
            if said:
                out.append({'start': g[0].start, 'end': max(g[0].start + 0.2, g[-1].end), 'text': said})
        return out
    text = _caption_text(text)
    if not text:
        return []
    parts = [q for q in (_caption_text(p) for p in re.split(r'(?<=[，。！？；,.!?;:：、])', text)) if q]
    if not parts:
        parts = [text]
    merged = []
    for p in parts:
        if merged and len(merged[-1]) + len(p) <= 6:
            merged[-1] += p
        else:
            merged.append(p)
    # 整句没有标点的长文本按字数均分，免得一条字幕占满半屏
    sized = []
    for p in merged:
        while len(p) > CAPTION_MAX_CHARS:
            step = -(-len(p) // -(-len(p) // CAPTION_MAX_CHARS))
            sized.append(p[:step])
            p = p[step:]
        sized.append(p)
    merged = sized
    total = sum(len(p) for p in merged) or 1
    out, t = [], start
    for p in merged:
        d = (end - start) * len(p) / float(total)
        out.append({'start': t, 'end': min(end, t + d), 'text': p})
        t += d
    return out


def _transcribe_worker(src_path, window_start, window_dur, model_size, language, proj, clip):
    """提取片段对应的源音频 → faster-whisper 转写 → 直接把字幕排到时间轴上。"""
    try:
        with trtask_lk:
            TRTASK.update({'running': True, 'phase': 'extract', 'error': '', 'count': 0})
        work = os.path.join(EDITOR_ROOT, 'transcribe')
        os.makedirs(work, exist_ok=True)
        wav = os.path.join(work, 'tr_%d.wav' % int(time.time() * 1000))
        cmd = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error']
        if window_start > 0:
            cmd += ['-ss', '%.3f' % window_start]
        if window_dur and window_dur > 0:
            cmd += ['-t', '%.3f' % window_dur]
        cmd += ['-i', src_path, '-vn', '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', wav]
        rr = run(cmd, 900)
        if rr.returncode != 0 or not os.path.isfile(wav):
            raise RuntimeError('片段里没有可识别的音轨')
        with trtask_lk:
            TRTASK['phase'] = 'transcribe'
        from faster_whisper import WhisperModel
        local_model = _whisper_local_model(model_size)
        if local_model:
            model = WhisperModel(local_model, device='cpu', compute_type='int8')
        else:
            model_dir = os.path.join(STATE_DIR, 'whisper-models')
            os.makedirs(model_dir, exist_ok=True)
            try:
                model = WhisperModel(model_size, device='cpu', compute_type='int8',
                                     download_root=model_dir)
            except Exception as download_err:
                log.warning('whisper model download: ' + str(download_err)[:200])
                raise RuntimeError('语音模型（%s）首次使用需联网下载，下载失败：请检查 NAS 的外网访问' % model_size)
        # transcribe 返回的是惰性生成器：遍历时才解码音频，所以 wav 要留到循环结束
        # Whisper 对中文常吐繁体字：开头给一句简体提示，后面就跟着用简体
        prompt = None
        if language in (None, '', 'zh'):
            prompt = '以下是普通话的简体中文对白。'
        segments, _ = model.transcribe(wav, language=language, vad_filter=True,
                                       vad_parameters={'min_silence_duration_ms': 500},
                                       word_timestamps=True, initial_prompt=prompt)
        speed = float(clip.get('speed') or 1) or 1.0
        tl_start = float(clip.get('start') or 0)
        tl_end = tl_start + float(clip.get('duration') or 0)
        caps = []
        try:
            for seg in segments:
                for c in _caption_chunks(seg.start, seg.end, seg.text, getattr(seg, 'words', None)):
                    # 段内时间是相对音频窗口的；时间轴时长 = 源时长 ÷ 变速
                    s = tl_start + c['start'] / speed
                    e = tl_start + c['end'] / speed
                    if e > tl_start + 0.05:
                        caps.append({'start': round(max(tl_start, s), 3), 'end': round(min(tl_end, e), 3),
                                     'text': c['text']})
        finally:
            try:
                os.remove(wav)
            except OSError:
                pass
        with EDIT_SESSION['lock']:
            if EDIT_SESSION['project'] != proj or EDIT_SESSION['engine'] is None:
                raise RuntimeError('项目已切换，字幕未写入')
            eng, _ = _edit_engine()
            # 转写要花时间：这期间片段可能被删掉，或被涟漪挪了位置
            now = _edit_clip(_edit_doc(eng, proj), clip.get('id'))
            if not now or now.get('kind') != 'video':
                raise RuntimeError('片段已被删除，字幕未写入')
            shift = float(now.get('start') or 0) - tl_start
            if abs(shift) > 0.001:
                for c in caps:
                    c['start'], c['end'] = round(c['start'] + shift, 3), round(c['end'] + shift, 3)
            if caps:
                _eng(eng, 'captions_add', {'path': proj, 'captions': caps, 'style': CAPTION_STYLE}, 300)
                _edit_save(eng, proj)
        with trtask_lk:
            TRTASK.update({'running': False, 'phase': 'done', 'count': len(caps)})
        addlog('AI 字幕：%s，%d 条' % (os.path.basename(src_path), len(caps)))
    except Exception as e:
        log.warning('transcribe: ' + str(e)[:160])
        with trtask_lk:
            TRTASK.update({'running': False, 'error': str(e)[:200]})


@app.route('/api/editor/transcribe/start', methods=['POST'])
def api_editor_transcribe_start():
    data = request.json or {}
    clip_id = str(data.get('clipId') or '')
    model_size = str(data.get('model') or 'base')
    if model_size not in ('tiny', 'base', 'small'):
        model_size = 'base'
    language = str(data.get('language') or '').strip() or None
    with trtask_lk:
        if TRTASK['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is None:
            return jsonify({'ok': False, 'error': 'no_session'}), 400
        try:
            eng, proj = _edit_engine()
            doc = _edit_doc(eng, proj)
            clip = _edit_clip(doc, clip_id)
        except (EngineRefused, RuntimeError) as e:
            return jsonify({'ok': False, 'error': str(e)[:200]}), 500
        if not clip:
            return jsonify({'ok': False, 'error': '片段已不存在，请刷新'}), 404
        media = _edit_media(doc, clip.get('mediaId')) or {}
        src = media.get('path')
        if not src or not os.path.isfile(src):
            return jsonify({'ok': False, 'error': '素材文件不存在'}), 404
        if not media.get('hasAudio'):
            return jsonify({'ok': False, 'error': '这个片段没有声音'}), 400
        speed = float(clip.get('speed') or 1) or 1.0
        # -ss/-t 作用在源片时间上：时间轴时长 × 变速 才是源片里对应的长度
        window_start = max(0.0, float(clip.get('sourceStart') or 0))
        window_dur = float(clip.get('duration') or 0) * speed
        if window_dur < 0.3:
            return jsonify({'ok': False, 'error': '片段太短'}), 400
        proj0, clip0 = proj, dict(clip)
    with trtask_lk:
        if TRTASK['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
        TRTASK.update({'running': True, 'phase': 'queued', 'error': '', 'count': 0, 'clipId': clip_id})
    threading.Thread(target=_transcribe_worker,
                     args=(src, window_start, window_dur, model_size, language, proj0, clip0),
                     daemon=True).start()
    return jsonify({'ok': True})


@app.route('/api/editor/transcribe/status')
def api_editor_transcribe_status():
    with trtask_lk:
        return jsonify(dict(TRTASK))


def _edit_projects_list():
    root = os.path.join(EDITOR_ROOT, 'projects')
    items = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            doc = os.path.join(root, name, 'concat.json')
            if os.path.isdir(os.path.join(root, name)) and os.path.isfile(doc):
                items.append({'name': name, 'mtime': int(os.path.getmtime(doc))})
    items.sort(key=lambda x: -x['mtime'])
    return items


def _edit_proj_name(raw):
    name = re.sub(r'[^\w\-\u4e00-\u9fa5]', '', str(raw or ''))[:60]
    return name or ''


def _edit_switch(eng, action, name):
    """关当前项目（保存）→ new 创建 / open 打开目标项目。"""
    if EDIT_SESSION.get('project'):
        try:
            eng.tool('project_close', {'path': EDIT_SESSION['project'], 'save': True}, 120)
        except Exception:
            pass
    proj = os.path.join(EDITOR_ROOT, 'projects', name)
    if action == 'new':
        if os.path.isfile(os.path.join(proj, 'concat.json')):
            _eng(eng, 'project_open', {'path': proj}, 120)
        else:
            _eng(eng, 'project_create', {'location': os.path.join(EDITOR_ROOT, 'projects'),
                                         'name': name}, 120)
    else:
        _eng(eng, 'project_open', {'path': proj}, 120)
    EDIT_SESSION['project'] = proj
    EDIT_SESSION['rev'] += 1
    _edit_last_set(proj)
    return proj


@app.route('/api/editor/session', methods=['GET', 'POST'])
def api_editor_session():
    if request.method == 'GET':
        with EDIT_SESSION['lock']:
            has = EDIT_SESSION['engine'] is not None and EDIT_SESSION['project']
            out = {'ok': True, 'has_session': bool(has),
                   'projects': _edit_projects_list(),
                   'project': EDIT_SESSION['project']}
            try:
                if has:
                    eng, proj = _edit_engine()
                    out.update(_edit_view(eng, proj, scan=True))
                elif _edit_last_get() and os.path.isfile(os.path.join(
                        _edit_last_get(), 'concat.json')):
                    # 服务重启后自动恢复上次编辑的项目（每条命令后都已落盘）
                    b = _concat_engine_binary()
                    if b:
                        eng = _edit_spawn()
                        try:
                            eng.tool('project_open', {'path': _edit_last_get()}, 120)
                        except Exception:
                            eng.close()
                            raise
                        EDIT_SESSION['engine'] = eng
                        EDIT_SESSION['project'] = _edit_last_get()
                        doc = _edit_doc(eng, EDIT_SESSION['project'])
                        out['font_fixes'] = _edit_fonts_repair(eng, EDIT_SESSION['project'], doc)
                        out.update(_edit_view(eng, EDIT_SESSION['project'], doc=doc, scan=True))
                        # 恢复出来的也是有效会话：前端靠 has_session 决定是接着用还是新建项目
                        out['has_session'] = True
                        out['recovered'] = True
            except Exception as e:
                log.warning('editor session: ' + str(e)[:160])
                out['state_error'] = str(e)[:120]
            return jsonify(out)
    d = request.json or {}
    action = d.get('action')
    name = _edit_proj_name(d.get('name'))
    if action not in ('new', 'open', 'delete'):
        return jsonify({'ok': False, 'error': 'action_invalid'}), 400
    with extask_lk:
        exporting = EXTASK['running']
    if exporting and action != 'delete':
        return jsonify({'ok': False, 'error': 'export_running'}), 409
    if action == 'delete':
        with EDIT_SESSION['lock']:
            proj = safe_path(os.path.join(EDITOR_ROOT, 'projects'), name)
            if not os.path.isfile(os.path.join(proj, 'concat.json')):
                return jsonify({'ok': False, 'error': 'project_not_found'}), 404
            if EDIT_SESSION['project'] == proj:
                try:
                    if EDIT_SESSION['engine'] is not None:
                        EDIT_SESSION['engine'].close()
                except Exception:
                    pass
                EDIT_SESSION.update({'engine': None, 'project': ''})
                if _edit_last_get() == proj:
                    _edit_last_set('')
            shutil.rmtree(proj, ignore_errors=True)
            return jsonify({'ok': True, 'projects': _edit_projects_list()})
    waited_from = time.time()
    with EDIT_SESSION['lock']:
        if time.time() - waited_from > 1.0:
            # 排在别的编辑请求后面（预览、命令、上一次还没完的切换）：留一条日志，免得界面卡住时无从判断
            log.warning('editor session %s: waited %.1fs for the session lock' % (action, time.time() - waited_from))
        try:
            if EDIT_SESSION['engine'] is None:
                EDIT_SESSION['engine'] = _edit_spawn()
            if action == 'open':
                proj = os.path.join(EDITOR_ROOT, 'projects', name)
                if not os.path.isfile(os.path.join(proj, 'concat.json')):
                    return jsonify({'ok': False, 'error': 'project_not_found'}), 404
            _edit_switch(EDIT_SESSION['engine'], action, name)
            fixes = _edit_fonts_repair(EDIT_SESSION['engine'], EDIT_SESSION['project'])
            _edit_save(EDIT_SESSION['engine'], EDIT_SESSION['project'])
        except EngineRefused as e:
            return jsonify({'ok': False, 'error': '引擎拒绝：' + str(e)[:200]}), 400
        except RuntimeError as e:
            log.warning('editor session %s: %s' % (action, str(e)[:160]))
            return jsonify({'ok': False, 'error': str(e)[:160]}), 500
        out = _edit_view(EDIT_SESSION['engine'], EDIT_SESSION['project'], scan=True)
        out['projects'] = _edit_projects_list()
        out['font_fixes'] = fixes
        return jsonify(out)


@app.route('/api/editor/close', methods=['POST'])
def api_editor_close():
    with EDIT_SESSION['lock']:
        if EDIT_SESSION['engine'] is not None:
            try:
                if EDIT_SESSION['project']:
                    EDIT_SESSION['engine'].tool('project_close',
                                                {'path': EDIT_SESSION['project'], 'save': True}, 120)
                EDIT_SESSION['engine'].close()
            except Exception:
                pass
        EDIT_SESSION.update({'engine': None, 'project': ''})
    return jsonify({'ok': True})


@app.route('/api/music/list')
def api_music_list():
    music_dir = safe_path(DLDIR, MUSIC_DIR_NAME)
    items = []
    if os.path.isdir(music_dir):
        for f in sorted(os.listdir(music_dir)):
            if f.lower().endswith(('.mp3', '.m4a', '.aac', '.wav')):
                items.append(f)
    return jsonify({'music': items})

@app.route('/api/autocut/start', methods=['POST'])
def api_autocut_start():
    data = request.json or {}
    videos = [str(x) for x in (data.get('videos') or []) if str(x)]
    photos = [str(x) for x in (data.get('photos') or []) if str(x)]
    target = int(data.get('duration') or 30)
    target = max(15, min(60, target))
    music = str(data.get('music') or '')
    if music:
        music = MUSIC_DIR_NAME + '/' + music
    lang = str(data.get('lang') or '')[:8]
    if not videos and not photos:
        return jsonify({'ok': False, 'error': 'no_media'}), 400
    with edit_job_lk:
        if EDIT['running']:
            return jsonify({'ok': False, 'error': 'already_running'}), 409
    threading.Thread(target=_autocut_worker,
                     args=(videos, photos, target, music, lang), daemon=True).start()
    return jsonify({'ok': True, 'videos': len(videos), 'target': target})

@app.route('/api/autocut/status')
def api_autocut_status():
    with edit_job_lk:
        return jsonify(EDIT)

@app.route('/api/download', methods=['POST'])
def api_dl():
    ns = (request.json or {}).get('files', [])
    added, skipped = enqueue(ns)
    addlog('队列 +' + str(added))
    msg = ''
    if not added:
        reasons = {s['reason'] for s in skipped}
        with lk:
            connected = ST['connected']
        if 'already_local' in reasons and len(reasons) == 1:
            msg = '所选文件已在本地'
        elif not connected:
            msg = '相机未连接，无法下载新素材'
        elif 'not_available' in reasons:
            msg = '所选文件不在当前相机列表'
        elif 'already_queued' in reasons:
            msg = '所选文件已在队列中'
    return jsonify({'queued': added, 'skipped': skipped, 'msg': msg})

@app.route('/api/cancel', methods=['POST'])
def api_can():
    with lk:
        current = ST['current']
        active = bool(ST['active_key'] or current)
        removed = len(ST['queue'])
        ST['queue'] = []
        auto_downloads.clear()
        if active:
            cancel.set()
        auto_sync = ST['auto_sync']
    if active or removed:
        detail = []
        if active:
            detail.append('正在停止当前下载')
        if removed:
            detail.append('移除队列 ' + str(removed) + ' 个')
        addlog('取消下载: ' + '，'.join(detail))
    return jsonify({'ok': True, 'cancelled': active, 'removed': removed,
                    'auto_sync': auto_sync})

def _purge_trash_item(unique):
    base = safe_path(TRASH_DIR, unique)
    if not os.path.isdir(base):
        return False
    shutil.rmtree(base, ignore_errors=True)
    return True

def _trash_purge_expired():
    try:
        cutoff = time.time() - TRASH_KEEP_DAYS * 86400
        for unique in os.listdir(TRASH_DIR):
            base = safe_path(TRASH_DIR, unique)
            stamp = os.path.join(base, '.trashed-at')
            if os.path.exists(stamp) and os.path.getmtime(stamp) < cutoff:
                shutil.rmtree(base, ignore_errors=True)
                addlog('回收站清理 ' + unique[:40])
    except Exception as e:
        log.warning('trash purge:' + str(e)[:60])

def _drop_side_files(name):
    for extra in (
        safe_path(ENC_DIR, name + '.mp4'),
        safe_path(THUMB_DIR, name + '.jpg'),
        safe_path(THUMB_DIR, name + '.preview.jpg'),
        safe_path(PREVIEW_SRC_DIR, name),
    ):
        if os.path.exists(extra):
            os.remove(extra)
        if os.path.exists(extra + '.part'):
            os.remove(extra + '.part')
    liv_cache = safe_path(LIV_DIR, name + '.d')
    if os.path.isdir(liv_cache):
        shutil.rmtree(liv_cache, ignore_errors=True)
    with picks_lk:
        picks = load_picks()
        if picks.pop(name, None) is not None:
            save_picks(picks)

@app.route('/api/file/<path:name>', methods=['DELETE'])
def api_del(name):
    p = local_path(name) or safe_path(DLDIR, name)
    # move the original into the trash folder (restorable for N days)
    if os.path.exists(p):
        unique = '%d_%s' % (int(time.time() * 1000), re.sub(r'[^A-Za-z0-9._-]', '_', name))
        base = safe_path(TRASH_DIR, unique)
        os.makedirs(base, exist_ok=True)
        try:
            shutil.move(p, os.path.join(base, os.path.basename(p)))
            with open(os.path.join(base, '.trashed-at'), 'w') as stamp:
                stamp.write(name)
        except OSError:
            pass
    if os.path.exists(p + '.part'):
        os.remove(p + '.part')
    _drop_side_files(name)
    addlog('已移入回收站 ' + name)
    return jsonify({'ok': True, 'trashed': True})

@app.route('/api/trash', methods=['GET'])
def api_trash_list():
    _trash_purge_expired()
    items = []
    for unique in sorted(os.listdir(TRASH_DIR), reverse=True):
        base = safe_path(TRASH_DIR, unique)
        if not os.path.isdir(base):
            continue
        try:
            with open(os.path.join(base, '.trashed-at')) as stamp:
                orig_name = stamp.read().strip()
        except Exception:
            orig_name = unique
        files = [f for f in os.listdir(base) if not f.startswith('.')]
        size = sum(os.path.getsize(os.path.join(base, f)) for f in files)
        items.append({'unique': unique, 'name': orig_name,
                      'when': int(os.path.getmtime(base)) * 1000, 'size': size})
    return jsonify({'items': items, 'keepDays': TRASH_KEEP_DAYS})

@app.route('/api/trash/restore', methods=['POST'])
def api_trash_restore():
    unique = str((request.json or {}).get('unique') or '')
    base = safe_path(TRASH_DIR, unique)
    if not os.path.isdir(base):
        return jsonify({'ok': False, 'error': 'not_found'}), 404
    try:
        with open(os.path.join(base, '.trashed-at')) as stamp:
            orig = stamp.read().strip()
    except Exception:
        orig = ''
    restored = []
    for f in os.listdir(base):
        if f.startswith('.'):
            continue
        src = os.path.join(base, f)
        # .trashed-at records the original download-relative path, so the
        # file goes back exactly where it was deleted from
        rel = orig or f
        dst = safe_path(DLDIR, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(src, dst)
        restored.append(rel)
    shutil.rmtree(base, ignore_errors=True)
    addlog('从回收站恢复 ' + str(len(restored)) + ' 个文件')
    return jsonify({'ok': True, 'restored': restored})

@app.route('/api/trash/purge', methods=['POST'])
def api_trash_purge():
    unique = str((request.json or {}).get('unique') or '')
    if unique == 'all':
        count = 0
        for u in os.listdir(TRASH_DIR):
            if _purge_trash_item(u):
                count += 1
        return jsonify({'ok': True, 'purged': count})
    if not _purge_trash_item(unique):
        return jsonify({'ok': False, 'error': 'not_found'}), 404
    return jsonify({'ok': True, 'purged': 1})

def _read_exif(path):
    """Best-effort EXIF summary via PIL; returns {} when unavailable."""
    try:
        img = Image.open(path)
        raw = getattr(img, '_getexif', lambda: None)()
        if not raw:
            return {}
        tag_map = {271: 'make', 272: 'model', 42036: 'lens',
                   33437: 'fnumber', 34855: 'iso', 37386: 'focal',
                   33434: 'exposure', 36867: 'taken'}
        out = {}
        for tag, key in tag_map.items():
            if tag not in raw:
                continue
            val = raw[tag]
            if key == 'fnumber' and isinstance(val, tuple):
                val = round(val[0] / max(1, val[1]), 1)
            elif key == 'focal' and isinstance(val, tuple):
                val = round(val[0] / max(1, val[1]))
            elif key == 'exposure' and isinstance(val, tuple) and val[1]:
                expo = val[0] / val[1]
                val = ('1/%d' % round(1 / expo)) if expo and expo < 1 else round(expo, 2)
            out[key] = val
        return out
    except Exception:
        return {}

@app.route('/api/exif/<path:name>')
def api_exif(name):
    p = local_path(name)
    if not p:
        item = file_info(name)
        if not item:
            abort(404)
        return jsonify({})
    return jsonify(_read_exif(p))

def _wipe_dir(d):
    n = t = 0
    if not os.path.isdir(d):
        return (0, 0)
    for root, dirs, files in os.walk(d, topdown=False):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                t += os.path.getsize(fp)
                os.remove(fp)
                n += 1
            except Exception as e:
                log.warning('wipe ' + fn + ':' + str(e)[:60])
        for dn in dirs:
            try:
                os.rmdir(os.path.join(root, dn))
            except OSError:
                pass
    return (n, t)

@app.route('/api/cache/clear', methods=['POST'])
def api_cache_clear():
    data = request.json or {}
    scope = (data.get('scope') or 'all').lower()
    files = space = 0
    if scope in ('all', 'thumb'):
        n, t = _wipe_dir(THUMB_DIR); files += n; space += t
    if scope in ('all', 'encoded'):
        n, t = _wipe_dir(ENC_DIR); files += n; space += t
        with lk:
            ST['transcodes'] = {}
    if scope in ('all', 'preview'):
        n, t = _wipe_dir(PREVIEW_SRC_DIR); files += n; space += t
        n, t = _wipe_dir(PROXY_DIR); files += n; space += t     # 预览代理也是缓存，缺了会重新生成
        _PROXY_VALID.clear()
        with PROXY['lk']:
            PROXY['gen'] += 1         # 预览工程得重新镜像，回去用原片
    if scope in ('all', 'liv'):
        n, t = _wipe_dir(LIV_DIR); files += n; space += t
    msg = '清理缓存 ' + str(files) + ' 个文件 / ' + _human(space)
    addlog(msg)
    return jsonify({'ok': True, 'files': files, 'bytes': space, 'msg': msg})

def _human(b):
    for u in ('B', 'KB', 'MB', 'GB'):
        if b < 1024:
            return ('%.0f' % b if u == 'B' else '%.1f' % b) + ' ' + u
        b /= 1024
    return '%.1f TB' % b


_generating = set()
_gen_lk = threading.Lock()

def extract_thumb(src, output, stream=False):
    """Grab a frame for the thumbnail; retry without the seek on failure.

    只解关键帧：定位到第 1 秒之后取到的是「第 1 秒处或之后」的第一个关键帧，解一帧就出图。
    解到第 1 秒那一帧要单线程解几十帧（4K60 素材实测 3 秒，只解关键帧 0.3 秒），而缩略图是在
    预览锁里一条一条排着生成的：素材一多，第一次浏览时卡片要空上好几分钟。"""
    input_opts = ['-threads', '1', '-skip_frame', 'nokey']
    if stream:
        input_opts += ['-user_agent', 'LunaDL/0.1']
    for lead in (['-ss', '1'], []):
        cmd = ['ffmpeg', '-y'] + lead + input_opts + [
            '-i', src, '-frames:v', '1', '-vf', 'scale=320:-2', '-q:v', '4', output]
        result = run(cmd, 90 if stream else 30)
        if result.returncode == 0 and os.path.exists(output) and os.path.getsize(output) > 0:
            return
        if os.path.exists(output):
            try:
                os.remove(output)
            except OSError:
                pass


def is_live_name(name):
    base = os.path.basename(name).upper()
    return base.startswith('LIV_') or name.lower().endswith('.liv')


def _find_motion_split(path):
    """Return the byte offset where an appended MP4 starts, or -1.

    Insta360 live-photo stills are plain JPEGs with the MP4 clip appended
    right after the JPEG EOI marker; the clip begins with a 4-byte box
    length followed by 'ftyp'.
    """
    chunk = 4 * 1024 * 1024
    prev = b''
    base = 0
    with open(path, 'rb') as f:
        while True:
            data = f.read(chunk)
            if not data:
                return -1
            scan = prev + data
            start_abs = base - len(prev)
            idx = scan.find(b'ftyp')
            while idx != -1:
                box_start = start_abs + idx - 4
                if box_start >= 4:
                    box_len = int.from_bytes(scan[idx - 4:idx], 'big')
                    brand = scan[idx + 4:idx + 8]
                    if 8 <= box_len <= 64 and len(brand) == 4 and brand.isascii() \
                            and all(chr(b).isalnum() for b in brand):
                        return box_start
                idx = scan.find(b'ftyp', idx + 1)
            base += len(data)
            prev = data[-8:]


def _container_kind(path):
    try:
        with open(path, 'rb') as probe:
            head = probe.read(12)
    except OSError:
        return ''
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08'):
        return 'zip'
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[4:8] == b'ftyp':
        return 'mp4'
    return ''


def liv_parts(name):
    """Extract the still photo and video clip bundled inside a Live Photo file.

    Insta360 .liv containers are ZIP archives holding a JPEG and an MP4; some
    exports are plain JPEG or MP4. Results are cached under LIV_DIR keyed by
    the file id and refreshed when the source file size changes.
    """
    with preview_lk:
        out_dir = safe_path(LIV_DIR, name + '.d')
        photo = os.path.join(out_dir, 'photo.jpg')
        video = os.path.join(out_dir, 'video.mp4')
        meta = os.path.join(out_dir, 'meta.json')
        source = local_path(name)
        if not source:
            item = file_info(name)
            if not item:
                return None
            source = safe_path(PREVIEW_SRC_DIR, name)
            try:
                os.makedirs(os.path.dirname(source), exist_ok=True)
                if not os.path.exists(source):
                    CAMERA_CLIENT.connect()
                    expected = item.get('bytes') if item.get('bytes_exact') else None
                    download_file(item['url'], source, expected_size=expected)
            except Exception as e:
                log.warning('liv(source) ' + name + ':' + str(e)[:60])
                return None
        try:
            size = os.path.getsize(source)
            if os.path.exists(meta) and os.path.exists(photo):
                try:
                    with open(meta) as meta_file:
                        recorded = json.load(meta_file)
                    if recorded.get('size') == size:
                        return {'photo': photo,
                                'video': video if os.path.exists(video) else None}
                except Exception:
                    pass
            kind = _container_kind(source)
            os.makedirs(out_dir, exist_ok=True)
            if kind == 'zip':
                photo_member = video_member = None
                with zipfile.ZipFile(source) as archive:
                    for member in archive.namelist():
                        low = member.lower()
                        if photo_member is None and low.endswith(('.jpg', '.jpeg')):
                            photo_member = member
                        if video_member is None and low.endswith(('.mp4', '.mov')):
                            video_member = member
                    if photo_member:
                        with archive.open(photo_member) as src, open(photo, 'wb') as dst:
                            shutil.copyfileobj(src, dst)
                    if video_member:
                        with archive.open(video_member) as src, open(video, 'wb') as dst:
                            shutil.copyfileobj(src, dst)
            elif kind == 'jpeg':
                split_at = _find_motion_split(source)
                if split_at != -1:
                    with open(source, 'rb') as src, open(photo, 'wb') as dst:
                        remaining = split_at
                        while remaining > 0:
                            block = src.read(min(1024 * 1024, remaining))
                            if not block:
                                break
                            dst.write(block)
                            remaining -= len(block)
                    with open(source, 'rb') as src, open(video, 'wb') as dst:
                        src.seek(split_at)
                        shutil.copyfileobj(src, dst)
                else:
                    shutil.copyfile(source, photo)
            elif kind == 'mp4':
                shutil.copyfile(source, video)
            if not os.path.exists(photo) and os.path.exists(video):
                frame = photo + '.frame.jpg'
                result = run(['ffmpeg', '-v', 'error', '-y', '-i', video,
                              '-frames:v', '1', '-q:v', '3', frame], 60)
                if result.returncode == 0 and os.path.exists(frame) and os.path.getsize(frame) > 0:
                    os.replace(frame, photo)
                else:
                    try:
                        os.remove(frame)
                    except OSError:
                        pass
            if not os.path.exists(photo) and not os.path.exists(video):
                return None
            with open(meta, 'w') as meta_file:
                json.dump({'size': size, 'kind': kind}, meta_file)
            return {'photo': photo if os.path.exists(photo) else None,
                    'video': video if os.path.exists(video) else None}
        except Exception as e:
            log.warning('liv ' + name + ':' + str(e)[:60])
            return None


def _tiff_tag_map(data):
    ifd_off = struct.unpack('<I', data[4:8])[0]
    n = struct.unpack('<H', data[ifd_off:ifd_off + 2])[0]
    tags = {}
    p = ifd_off + 2
    for _ in range(n):
        tag, typ, cnt = struct.unpack('<HHI', data[p:p + 8])
        size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1,
                8: 2, 9: 4, 10: 8, 11: 4, 12: 8}.get(typ, 1) * cnt
        if size <= 4:
            raw = data[p + 8:p + 12]
        else:
            off = struct.unpack('<I', data[p + 8:p + 12])[0]
            raw = data[off:off + size]
        tags[tag] = raw
        p += 12
    return tags


def _decode_bayer_dng(path, target_w):
    """Decode an uncompressed 16-bit Bayer DNG (Insta360 RAW) with pure PIL:
    half-size RGGB demosaic, per-channel 99.5-percentile normalize, gamma.
    ffmpeg's dng path crushes the linear 16-bit data to near-black, so this
    replaces it for previews. Returns None for unsupported layouts (caller
    falls back to ffmpeg)."""
    try:
        with open(path, 'rb') as f:
            data = f.read()
        if data[:2] != b'II' or data[2:4] != b'*\x00':
            return None
        tags = _tiff_tag_map(data)
        if 256 not in tags or 257 not in tags or 273 not in tags:
            return None
        width = struct.unpack('<I', tags[256][:4])[0]
        height = struct.unpack('<I', tags[257][:4])[0]
        bits = struct.unpack('<H', tags[258][:2])[0]
        compression = struct.unpack('<H', tags[259][:2])[0] if 259 in tags else 1
        strip_off = struct.unpack('<I', tags[273][:4])[0]
        if compression != 1 or bits != 16 or width < 2 or height < 2:
            return None
        w2, h2 = width // 2, height // 2
        rowbytes = width * 2
        end = min(len(data), strip_off + rowbytes * height)
        body = data[strip_off:end]
        mv = memoryview(body)

        def planes_for(rp, cp):
            lo_parts, hi_parts = [], []
            for y in range(rp, h2 * 2, 2):
                base = y * rowbytes + cp * 2
                lo_parts.append(bytes(mv[base:base + w2 * 4:4]))
                hi_parts.append(bytes(mv[base + 1:base + w2 * 4:4]))
            return (Image.frombytes('L', (w2, h2), b''.join(lo_parts)),
                    Image.frombytes('L', (w2, h2), b''.join(hi_parts)))

        v10s = []
        for rp in (0, 1):
            for cp in (0, 1):
                lo, hi = planes_for(rp, cp)
                a = hi.point(lambda i: min(255, i << 2))
                b = lo.point(lambda i: i >> 6)
                v10s.append(ImageChops.add(a, b))
        outs = []
        for v10 in v10s:
            hist = v10.histogram()
            total = sum(hist) or 1
            acc, hi = 0, 255
            for i, c in enumerate(hist):
                acc += c
                if acc >= total * 0.995:
                    hi = max(1, i)
                    break
            scale = 255.0 / hi
            lut = [min(255, int((i * scale / 255.0) ** 0.4545 * 255)) for i in range(256)]
            outs.append(v10.point(lut))
        r, g1, g2, b = outs
        g = Image.blend(g1, g2, 0.5)
        out = Image.merge('RGB', (r, g, b))
        return out.resize((target_w, max(1, int(target_w * h2 / w2))), Image.LANCZOS)
    except Exception as e:
        log.warning('bayer decode:' + str(e)[:60])
        return None


def dng_preview(name, output, width):
    with preview_lk:
        if os.path.exists(output) and os.path.getsize(output) > 0:
            return output
        source = local_path(name)
        if not source:
            source = safe_path(PREVIEW_SRC_DIR, name)
            os.makedirs(os.path.dirname(source), exist_ok=True)
            if not os.path.exists(source):
                item = file_info(name)
                if not item:
                    return None
                CAMERA_CLIENT.connect()
                expected_size = item.get('bytes') if item.get('bytes_exact') else None
                download_file(item['url'], source, expected_size=expected_size)
        os.makedirs(os.path.dirname(output), exist_ok=True)
        temporary = output + '.part.jpg'
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
            decoded = _decode_bayer_dng(source, width)
            if decoded is not None:
                decoded.save(temporary, 'JPEG', quality=90)
                os.replace(temporary, output)
                return output
            result = run([
                'ffmpeg', '-v', 'error', '-y', '-i', source, '-frames:v', '1',
                '-vf', 'scale=%d:-2:force_original_aspect_ratio=decrease' % width,
                '-q:v', '3', temporary,
            ], 120)
            if result.returncode == 0 and os.path.exists(temporary) and os.path.getsize(temporary) > 0:
                try:
                    bright = _auto_levels(Image.open(temporary).convert('RGB'))
                    bright.save(temporary, 'JPEG', quality=90)
                except Exception:
                    pass
                os.replace(temporary, output)
                return output
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
    return None


@app.route('/thumb/<path:name>')
def thumb(name):
    tp = safe_path(THUMB_DIR, name + '.jpg')
    if os.path.exists(tp):
        return send_file(tp, mimetype='image/jpeg')
    os.makedirs(os.path.dirname(tp), exist_ok=True)
    low = name.lower()
    if low.endswith('.dng'):
        try:
            preview = dng_preview(name, tp, 220)
            return send_file(preview, mimetype='image/jpeg') if preview else ('', 204)
        except HTTPException:
            raise
        except Exception as e:
            log.warning('thumb(dng) ' + name + ':' + str(e)[:60])
            return ('', 204)
    if low.endswith(('.mp4', '.lrv', '.mov', '.m4v')):
        if os.path.exists(tp) and os.path.getsize(tp) > 0:
            return send_file(tp, mimetype='image/jpeg')
        # one extraction per file; duplicate requests get the placeholder
        # instead of queueing another ffmpeg (NAS CPUs choke otherwise)
        with _gen_lk:
            if name in _generating:
                return ('', 204)
            _generating.add(name)
        try:
            with preview_lk:
                if os.path.exists(tp) and os.path.getsize(tp) > 0:
                    return send_file(tp, mimetype='image/jpeg')
                p = local_path(name)
                url = None if p else file_url(name)
                if not p and not url:
                    return ('', 204)
                try:
                    extract_thumb(p or url, tp, stream=not p)
                    if os.path.exists(tp) and os.path.getsize(tp) > 0:
                        return send_file(tp, mimetype='image/jpeg')
                except Exception as e:
                    log.warning('thumb(video) ' + name + ':' + str(e)[:60])
                if os.path.exists(tp):
                    try:
                        os.remove(tp)
                    except OSError:
                        pass
                return ('', 204)
        finally:
            with _gen_lk:
                _generating.discard(name)
    if is_live_name(name):
        try:
            parts = liv_parts(name)
        except HTTPException:
            raise
        except Exception as e:
            log.warning('thumb(liv) ' + name + ':' + str(e)[:60])
            return ('', 204)
        if not parts or not parts.get('photo'):
            return ('', 204)
        try:
            with open(parts['photo'], 'rb') as local_file:
                data = local_file.read()
            if Image is None:
                return Response(data, mimetype='image/jpeg')
            im = Image.open(io.BytesIO(data)); im.thumbnail((220, 220)); im.convert('RGB').save(tp, 'JPEG', quality=75)
            return send_file(tp, mimetype='image/jpeg')
        except Exception as e:
            log.warning('thumb(liv) ' + name + ':' + str(e)[:60])
            return ('', 204)
    if not low.endswith(('.jpg', '.jpeg', '.insp', '.gif', '.png', '.webp')):
        return ('', 204)
    try:
        p = local_path(name)
        if p:
            with open(p, 'rb') as local_file:
                data = local_file.read()
        else:
            url = file_url(name)
            if not url:
                return ('', 204)
            CAMERA_CLIENT.connect()
            data = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'L'}), timeout=20).read()
        if Image is None:
            return Response(data, mimetype='image/jpeg')
        im = Image.open(io.BytesIO(data)); im.thumbnail((220, 220)); im.convert('RGB').save(tp, 'JPEG', quality=75)
        return send_file(tp, mimetype='image/jpeg')
    except HTTPException:
        raise
    except Exception as e:
        log.warning('thumb ' + name + ':' + str(e)[:60])
        return ('', 204)

@app.route('/img/<path:name>')
def img(name):
    if name.lower().endswith('.dng'):
        output = safe_path(THUMB_DIR, name + '.preview.jpg')
        try:
            preview = dng_preview(name, output, 2560)
            return send_file(preview, mimetype='image/jpeg') if preview else ('', 204)
        except Exception as e:
            log.warning('preview(dng) ' + name + ':' + str(e)[:60])
            return ('', 204)
    if is_live_name(name):
        parts = liv_parts(name)
        if parts and parts.get('photo'):
            return send_file(parts['photo'], mimetype='image/jpeg')
        abort(404)
    mime = mimetypes.guess_type(name)[0] or 'image/jpeg'
    p = local_path(name)
    if p:
        return send_file(p, mimetype=mime)
    url = file_url(name)
    if not url:
        abort(404)
    CAMERA_CLIENT.connect()
    data = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'L'}), timeout=60).read()
    return Response(data, mimetype=mime)

@app.route('/video/<path:name>')
def video(name):
    if is_live_name(name):
        parts = liv_parts(name)
        if parts and parts.get('video'):
            return send_file(parts['video'], mimetype='video/mp4', conditional=True)
        abort(404)
    local = local_path(name)
    if local:
        return send_file(local, mimetype=mimetypes.guess_type(name)[0] or 'video/mp4', conditional=True)
    url = file_url(name)
    if not url:
        abort(404)
    CAMERA_CLIENT.connect()
    headers = {'User-Agent': 'L'}
    range_h = request.headers.get('Range')
    if range_h:
        headers['Range'] = range_h
    try:
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)
        status = getattr(resp, 'status', None) or resp.getcode() or 200
    except urllib.error.HTTPError as e:
        resp = e; status = e.code
    def gen():
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                resp.close()
            except Exception:
                pass
    out = {'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store'}
    cr = resp.headers.get('Content-Range')
    cl = resp.headers.get('Content-Length')
    if cr:
        out['Content-Range'] = cr
    if cl:
        out['Content-Length'] = cl
    return Response(gen(), status=status, headers=out, mimetype='video/mp4')

if privacy_accepted():
    load_wifi_state()

workers_lk = threading.Lock()
workers_started = False

def start_workers():
    global workers_started
    with workers_lk:
        if workers_started:
            return
        workers_started = True
    if privacy_accepted():
        load_wifi_state()
        refresh_wifi_backend()
    threading.Thread(target=keeper, daemon=True).start()
    threading.Thread(target=camera_keepalive_worker, daemon=True).start()
    threading.Thread(target=dl_worker, daemon=True).start()
    threading.Thread(target=auto_sync_worker, daemon=True).start()
    threading.Thread(target=_daily_best_worker, daemon=True).start()
    font_catalog.start_background()      # 字体清单约半秒建好，先在后台备着
    # 商店版不管理 Wi-Fi：日志面板是给用户看的，「后端: none、网卡未检测到」像出了故障，换成一句指路
    if STORE_WIFI_LOCKED:
        addlog('Luna Sync 启动；相机 Wi-Fi 请在系统的 Wi-Fi 设置里连接')
    else:
        addlog('Luna Sync 启动，WiFi 后端: ' + WIFI_BACKEND + '，无线网卡: ' + (IFACE or '未检测到'))
    addlog('素材保存目录: ' + DLDIR)

def bridge_gateway_ips():
    try:
        out = subprocess.run(
            ['ip', '-o', '-4', 'addr', 'show'],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return []
    ips = []
    for line in out.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        if fields[1] == 'docker0' or fields[1].startswith('br-'):
            ip = fields[3].split('/')[0]
            if ip not in ips:
                ips.append(ip)
    return ips


def start_gateway_forwarder(listen_ip, listen_port, target_port=None):
    import socketserver

    target_port = target_port if target_port is not None else listen_port

    def pipe(source, target):
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                target.sendall(data)
        except OSError:
            pass
        finally:
            for sock in (source, target):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                upstream = socket.create_connection(('127.0.0.1', target_port), timeout=10)
            except OSError:
                try:
                    self.request.close()
                except OSError:
                    pass
                return
            pipes = [
                threading.Thread(target=pipe, args=(self.request, upstream), daemon=True),
                threading.Thread(target=pipe, args=(upstream, self.request), daemon=True),
            ]
            for worker in pipes:
                worker.start()
            for worker in pipes:
                worker.join()

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server((listen_ip, listen_port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_app(host=None, port=None):
    start_workers()
    port = port or int(os.environ.get('LUNA_WEB_PORT') or CFG.get('web_port', 8765))
    if (not host and not os.environ.get('LUNA_BIND_HOST')
            and os.environ.get('LUNA_GATEWAY_FORWARD', '').strip().lower() in ('1', 'true', 'yes')):
        bound = []
        for gateway_ip in bridge_gateway_ips():
            try:
                start_gateway_forwarder(gateway_ip, port)
                bound.append(gateway_ip)
            except OSError as err:
                addlog('容器网关转发监听失败 ' + gateway_ip + ':' + str(port) + ': ' + str(err))
        if bound:
            host = '127.0.0.1'
            addlog('Web 服务仅监听本机回环，容器网关转发入口: '
                   + ', '.join(ip + ':' + str(port) for ip in bound))
        else:
            host = '0.0.0.0'
            addlog('未找到可用的 docker 桥接网关地址，Web 服务回退监听所有网卡')
    host = host or os.environ.get('LUNA_BIND_HOST') or '0.0.0.0'
    global TLS_ENABLED
    ssl_context = None
    if tls_mode() not in ('off', 'false', '0', 'no', 'disabled'):
        ssl_context = build_ssl_context()
    TLS_ENABLED = ssl_context is not None
    if TLS_ENABLED:
        addlog('HTTPS 已启用，请使用 https:// 地址访问 Web 界面（自签证书首次打开会有告警，属正常现象）')
    else:
        addlog('警告：当前以明文 HTTP 提供服务，登录密码与 Wi-Fi 凭据将未加密传输；'
               '生产环境请保持 TLS 开启（LUNA_TLS=auto）')
    app.run(host=host, port=port, threaded=True, ssl_context=ssl_context)

if __name__ == '__main__':
    run_app()
