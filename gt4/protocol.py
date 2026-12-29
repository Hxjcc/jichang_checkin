"""GeeTest v4 同步协议客户端（适配 iKuuu 当前下发的 v1.9.10+ 动态参数）。

与旧版 GeekedTest 的区别：
1. lib_key / lib_val / lot 切片映射（abo）按 /load 返回的 static_path 精确匹配，
   并支持运行时从上游每日更新的配置仓库自动拉取最新版本（失败回退内置配置）；
2. 支持 pt=0 / pt=1 / pt=2 加密；
3. 携带鼠标点击轨迹 td、w 内的 td_sign，以及 v1.9.9/v1.9.10 新增的环境探针字段 nd/tc/cd/ce。

协议实现参考 wulu007/geetest-bypass（MIT License）。
"""

import hashlib
import json
import os
import re
import time
import uuid

import requests
from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad

from .models import CACHE_DIR
from .track import track_zip

API_SERVERS = (
    'https://gcaptcha4.geetest.com',
    'https://gcaptcha4.geevisit.com',
)
STATIC_BASE = 'https://static.geetest.com'

RSA_KEY = RSA.construct((
    int('00C1E3934D1614465B33053E7F48EE4EC87B14B95EF88947713D25EECBFF7E74C7977D02DC1D9451F79DD5D1C10C29ACB6A9B4D6FB7D0A0279B6719E1772565F09AF627715919221AEF91899CAE08C0D686D748B20A3603BE2318CA6BC2B59706592A9219D0BF05C9F65023A21D2330807252AE0066D59CEEFA5F2748EA80BAB81', 16),
    0x10001,
))
SM2_PUBKEY_X = '9a4ea935b2576f37516d9b29cd8d8cc9bffe548ba6853253ba20f4ba44fba8c9'
SM2_PUBKEY_Y = 'e97a398882769aa0dd1e3e1b5601429287303880ca17bd244ed73bf702a68fc7'
CBC_IV = b'0' * 16

REMOTE_CONFIG_URLS = (
    'https://cdn.jsdelivr.net/gh/wulu007/geetest-bypass@main/src/wulu_geetest_bypass/data/{major}-config.json',
    'https://raw.githubusercontent.com/wulu007/geetest-bypass/main/src/wulu_geetest_bypass/data/{major}-config.json',
)

_HASH_FN = {'md5': hashlib.md5, 'sha1': hashlib.sha1, 'sha256': hashlib.sha256}
_THRESHOLDS = {0: 'f', 1: '7', 2: '3', 3: '1'}

_CONFIG_CACHE = None
_CONFIG_FETCHED_MAJORS = set()

_DESKTOP_PROFILES = [
    (16, 16, 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
    (16, 16, 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002882) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
    (12, 16, 'ANGLE (Intel, Intel(R) UHD Graphics 770 (0x00004680) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
    (16, 8, 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
    (16, 16, 'ANGLE (AMD, AMD Radeon 780M Graphics (0x00001900) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
]


class CaptchaApiError(RuntimeError):
    pass


class CaptchaVerifyError(RuntimeError):
    def __init__(self, message, result=None):
        super().__init__(message)
        self.result = result or {}


def _load_bundled_config():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'config.json')
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _get_config_map():
    global _CONFIG_CACHE
    if _CONFIG_CACHE is not None:
        return _CONFIG_CACHE
    merged = {}
    cache_file = os.path.join(CACHE_DIR, 'patrol_config.json')
    if os.path.isfile(cache_file):
        try:
            with open(cache_file, encoding='utf-8') as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                merged.update(saved)
        except Exception:
            pass
    # 内置文件较新时覆盖缓存中的同名旧项
    merged.update(_load_bundled_config())
    _CONFIG_CACHE = merged
    return merged


def _refresh_major_config(major, force=False):
    """从上游拉取指定 major（如 v1.9.10）的最新 patrol 配置；失败不影响内置配置。"""
    if major in _CONFIG_FETCHED_MAJORS and not force:
        return
    _CONFIG_FETCHED_MAJORS.add(major)
    cfg_map = _get_config_map()
    for tpl in REMOTE_CONFIG_URLS:
        url = tpl.format(major=major)
        try:
            resp = requests.get(url, timeout=(3, 5))
            if resp.status_code != 200:
                continue
            data = resp.json()
            if not isinstance(data, dict) or not data:
                continue
            cfg_map.update(data)
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                with open(os.path.join(CACHE_DIR, 'patrol_config.json'), 'w', encoding='utf-8') as f:
                    json.dump(cfg_map, f, ensure_ascii=False, separators=(',', ':'))
            except OSError:
                pass
            print('已同步极验最新配置 {}（{} 个版本）'.format(major, len(data)))
            return
        except Exception:
            continue


def resolve_patrol(static_path):
    ver = (static_path or '').replace('/v4/static/', '').strip()
    major_match = re.match(r'v?\d+\.\d+\.\d+', ver)
    if not major_match:
        raise CaptchaApiError('无法识别的极验 static_path: {!r}'.format(static_path))
    major = major_match.group(0)
    if not major.startswith('v'):
        major = 'v' + major
    _refresh_major_config(major)
    cfg_map = _get_config_map()
    patrol = cfg_map.get(ver)
    if patrol is None:
        # 上游仓库也没收录该版本时，最后再强制刷新一次（兼容缓存文件过旧）
        _refresh_major_config(major, force=True)
        patrol = _get_config_map().get(ver)
    if patrol is None:
        raise CaptchaApiError('缺少 {} 的配置（static_path={}）'.format(ver, static_path))
    return patrol


def _parse_lot_string(pattern):
    result = []
    for part in pattern.split('+.+'):
        group = []
        for single in part.split('+'):
            inner = single[single.index('[') + 1:single.index(']')]
            group.append([int(n) for n in inner.split(':')])
        result.append(group)
    return result


def _string_by_indexes(indexes, s):
    parts = []
    for group in indexes:
        out = ''
        for r in group:
            start = r[0]
            end = r[1] + 1 if len(r) > 1 else start + 1
            out += s[start:end]
        parts.append(out)
    return '.'.join(parts)


def parse_abo_pair(key, value, lot_number):
    key_str = _string_by_indexes(_parse_lot_string(key), lot_number)
    val_str = _string_by_indexes(_parse_lot_string(value), lot_number)
    parts = key_str.split('.')
    obj = {}
    cur = obj
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    if parts:
        cur[parts[-1]] = val_str
    return obj


def generate_pow(lot_number, captcha_id, pow_detail):
    hashfunc = pow_detail.get('hashfunc', 'md5')
    version = pow_detail.get('version', '1')
    bits = int(pow_detail.get('bits', 0))
    dt = pow_detail.get('datetime', '')
    extra = pow_detail.get('extra', '')
    hasher = _HASH_FN[hashfunc]
    zero_count = bits // 4
    prefix = '0' * zero_count
    threshold = _THRESHOLDS[bits % 4]
    header = '{}|{}|{}|{}|{}|{}|{}|'.format(version, bits, hashfunc, dt, captcha_id, lot_number, extra)
    while True:
        msg = header + uuid.uuid4().hex
        h = hasher(msg.encode('utf-8')).hexdigest()
        if h.startswith(prefix) and h[zero_count] <= threshold:
            return {'pow_msg': msg, 'pow_sign': h}


def _encrypt_w(plaintext, pt):
    raw = plaintext.encode('utf-8')
    pt = int(pt)
    if pt == 0:
        import base64
        return base64.urlsafe_b64encode(raw).decode('ascii')
    if pt == 1:
        key = os.urandom(8).hex().encode('utf-8')
        cipher = AES.new(key, AES.MODE_CBC, CBC_IV).encrypt(pad(raw, AES.block_size))
        enc_key = PKCS1_v1_5.new(RSA_KEY).encrypt(key)
        return cipher.hex() + enc_key.hex()
    if pt == 2:
        from smcryptopy import sm2, sm4
        key = os.urandom(8).hex().encode('utf-8')
        cipher = sm4.encrypt_cbc(raw, key, CBC_IV)
        pk = SM2_PUBKEY_X + SM2_PUBKEY_Y
        enc_key = sm2.encrypt_c1c2c3(key, pk).hex()
        return cipher.hex() + enc_key
    raise CaptchaApiError('不支持的 pt 类型: {}'.format(pt))


def _gen_ce(seed_hex):
    import random
    rng = random.Random(seed_hex)
    cores, mem, gpu = rng.choice(_DESKTOP_PROFILES)
    screen = [1920, 1200] if rng.random() < 0.25 else [1920, 1080]
    screen_sorted = sorted(screen, key=str, reverse=True)
    return {
        'v': 1,
        'g1': cores,
        'g2': mem,
        'g3': tuple(screen_sorted),
        'g8': 'Win32',
        'g17': {'v5': gpu},
        's': {'g1': 0, 'g2': 0, 'g3': 0, 'g8': 0, 'g17': 0},
    }


def gt_callback():
    return 'geetest_{}'.format(int(time.time() * 1000))


def unwrap_jsonp(text):
    t = text.strip()
    start = t.index('(') + 1
    end = t.rindex(')')
    return json.loads(t[start:end])


class GeetestClient:
    """同步 GeeTest v4 客户端（桌面 Web 鼠标模式）。"""

    def __init__(self, captcha_id, risk_type='icon', lang='zh', referer=''):
        self.captcha_id = captcha_id
        self.risk_type = risk_type
        self.lang = lang
        self.referer = referer
        self.seed = uuid.uuid4().hex
        self.challenge = str(uuid.uuid4())
        self.session = self._new_session()

    @staticmethod
    def _new_session():
        from curl_cffi import requests as cffi_requests
        sess = cffi_requests.Session(impersonate='chrome124')
        sess.headers.update({
            'Accept': '*/*',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Sec-Fetch-Site': 'cross-site',
            'Sec-Fetch-Mode': 'no-cors',
            'Sec-Fetch-Dest': 'script',
        })
        return sess

    def load_captcha(self):
        self.challenge = str(uuid.uuid4())
        params = {
            'callback': gt_callback(),
            'captcha_id': self.captcha_id,
            'challenge': self.challenge,
            'client_type': 'web',
            'risk_type': self.risk_type,
            'lang': self.lang,
        }
        if self.referer:
            # curl_cffi 允许按请求覆盖头
            headers = {'Referer': self.referer if self.referer.endswith('/') else self.referer + '/'}
        else:
            headers = None
        last_err = None
        for base in API_SERVERS:
            try:
                resp = self.session.get(base + '/load', params=params, headers=headers, timeout=20)
                if resp.status_code == 429:
                    raise CaptchaApiError('load 触发 HTTP 429 限流')
                body = unwrap_jsonp(resp.text)
                if body.get('status') == 'error':
                    raise CaptchaApiError('load 返回错误: {}'.format(str(body)[:200]))
                data = body['data']
                data.setdefault('captcha_id', self.captcha_id)
                return data
            except CaptchaApiError:
                raise
            except Exception as ex:
                last_err = ex
                continue
        raise CaptchaApiError('load 请求失败: {}'.format(last_err))

    def build_w(self, data, extra_fields, td):
        lot_number = data['lot_number']
        patrol = resolve_patrol(data.get('static_path'))
        pow_detail = data['pow_detail']
        payload = {
            **generate_pow(lot_number, data['captcha_id'], pow_detail),
            **parse_abo_pair(patrol['abo_key'], patrol['abo_val'], lot_number),
            patrol['lib_key']: patrol['lib_val'],
            'biht': patrol['biht'],
            'device_id': '',
            'em': {'cp': 0, 'ek': '11', 'nt': 0, 'ph': 0, 'sc': 0, 'si': 0, 'wd': 1},
            'ep': '123',
            'geetest': 'captcha',
            'lang': 'zh',
            'lot_number': lot_number,
            'nd': [0, 0, 0, 0, 0, 0, 0],
            'tc': {'mtp': 0, 'te': False, 'ts': False},
            'tz': {'name': 'Asia/Shanghai', 'offset': 480},
            'cd': [0, 0, 0],
            'ce': _gen_ce(self.seed),
        }
        payload.update(extra_fields)
        if td is not None:
            import hmac
            payload['td_sign'] = hmac.new(
                lot_number.encode('utf-8'), td.encode('utf-8'), hashlib.sha256
            ).hexdigest()
        if data.get('guard'):
            payload['gee_guard'] = {
                'roe': {
                    'aup': '3', 'sep': '3', 'egp': '3', 'auh': '3',
                    'rew': '3', 'snh': '3', 'res': '3', 'cdc': '3',
                }
            }
        return _encrypt_w(json.dumps(payload, separators=(',', ':')), data.get('pt', 1))

    def submit_captcha(self, data, extra_fields, track_payload, risk_type=None):
        """提交验证结果，成功返回 seccode（dict），失败抛 CaptchaVerifyError。"""
        callback = gt_callback()
        td = track_zip(track_payload) if track_payload is not None else None
        params = {
            'callback': callback,
            'captcha_id': data['captcha_id'],
            'client_type': 'web',
            'risk_type': risk_type or data.get('captcha_type') or self.risk_type,
            'lot_number': data['lot_number'],
            'payload': data['payload'],
            'process_token': data['process_token'],
            'payload_protocol': data.get('payload_protocol', 1),
            'pt': data.get('pt', 1),
            'w': self.build_w(data, extra_fields, td),
        }
        if td is not None:
            params['td'] = td

        headers = {'Referer': self.referer if self.referer.endswith('/') else self.referer + '/'} if self.referer else None
        last_err = None
        body = None
        for base in API_SERVERS:
            try:
                resp = self.session.get(base + '/verify', params=params, headers=headers, timeout=20)
                if resp.status_code == 429:
                    raise CaptchaApiError('verify 触发 HTTP 429 限流')
                body = unwrap_jsonp(resp.text)
                break
            except CaptchaApiError:
                raise
            except Exception as ex:
                last_err = ex
                continue
        if body is None:
            raise CaptchaApiError('verify 请求失败: {}'.format(last_err))
        if body.get('status') == 'error':
            raise CaptchaVerifyError('verify 接口错误: {}'.format(str(body)[:220]), body)
        res = body.get('data') or {}
        if res.get('result') == 'success' and res.get('seccode') is not None:
            return res['seccode']
        raise CaptchaVerifyError('verify 未通过: {}'.format(str(res)[:220]), res)
