"""ONNX 模型下载与缓存。

所有模型均托管在公开的 HuggingFace 仓库，固定 SHA256 校验。
默认缓存在项目根目录的 .gt_cache/（CI 中通过 actions/cache 持久化，命中缓存零下载）。
"""

import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.environ.get('GT_MODEL_CACHE') or os.path.join(PROJECT_ROOT, '.gt_cache')

# (本地文件名, HuggingFace 相对路径, SHA256, 精确字节数)
MODEL_SPECS = {
    'nine_clip': (
        'mobileclip_vision.onnx',
        'Xenova/mobileclip_s0/resolve/main/onnx/vision_model.onnx',
        '17d3c037b1d488c10c50e09f6009ea5a198caef4e0e8f4ea5617b7cb2d067ac0',
        45543630,
    ),
    'word_locate': (
        'word_locate.onnx',
        'wulu007/gt/resolve/main/yolo-text/261028/locate.onnx',
        '7c576268d6c8a4ced7e9248df569378bb971fd666c974b11816fb915230e0519',
        8300015,
    ),
    'word_rec': (
        'word_rec.onnx',
        'PaddlePaddle/PP-OCRv6_small_rec_onnx/resolve/main/inference.onnx',
        '5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634',
        21159378,
    ),
    'icon_direction': (
        'icon_direction.onnx',
        'wulu007/gt/resolve/main/yolo-icon/20260825/direction.onnx',
        'b536dad9b59a45765c09b45a4cac6160a503d69d895edaf50b32bfb11b974cd2',
        8353558,
    ),
    'icon_locate': (
        'icon_locate.onnx',
        'wulu007/gt/resolve/main/yolo-icon/20260825/locate.onnx',
        '506a890eaef6fc3a0d99f2f2521c9303ef992cc0bb47d8fd06139eb0368e76ee',
        8346683,
    ),
    'icon_siamese': (
        'icon_siamese.onnx',
        'wulu007/gt/resolve/main/yolo-icon/20260825/siamese.onnx',
        '684e04f60777a83636295b1a08b47e2443d97cda0e46e171ce39e50e5df1875c',
        14145040,
    ),
}

_LOCKS = {name: threading.Lock() for name in MODEL_SPECS}


def model_path(key):
    return os.path.join(CACHE_DIR, MODEL_SPECS[key][0])


def _endpoints():
    custom = os.environ.get('HF_ENDPOINT')
    if custom:
        return [custom.rstrip('/')]
    return ['https://huggingface.co', 'https://hf-mirror.com']


def ensure_model(key):
    """确保模型文件存在且哈希正确，返回本地路径。"""
    fname, rel, sha, size_hint = MODEL_SPECS[key]
    dest = model_path(key)
    # 已缓存文件只比对精确字节数（零哈希开销）；新下载的文件才做完整 SHA256 校验
    if os.path.isfile(dest) and size_hint and os.path.getsize(dest) == size_hint:
        return dest

    with _LOCKS[key]:
        if os.path.isfile(dest):
            ok, _ = _verify(dest, sha, size_hint)
            if ok:
                return dest
        os.makedirs(CACHE_DIR, exist_ok=True)
        last_err = None
        for base in _endpoints():
            url = '{}/{}'.format(base, rel)
            tmp = dest + '.part'
            try:
                with requests.get(url, stream=True, timeout=(15, 120)) as resp:
                    resp.raise_for_status()
                    h = hashlib.sha256()
                    with open(tmp, 'wb') as f:
                        for chunk in resp.iter_content(1024 * 1024):
                            if chunk:
                                f.write(chunk)
                                h.update(chunk)
                digest = h.hexdigest()
                size = os.path.getsize(tmp)
                if sha and digest != sha:
                    raise ValueError('SHA256 不匹配: {} != {}'.format(digest, sha))
                if not sha and size_hint and size != size_hint:
                    raise ValueError('文件大小异常: {} != {}'.format(size, size_hint))
                os.replace(tmp, dest)
                return dest
            except Exception as ex:
                last_err = ex
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        raise RuntimeError('下载模型 {} 失败: {}'.format(key, last_err))


def _verify(path, sha, size_hint):
    try:
        if size_hint and os.path.getsize(path) != size_hint:
            return False, 'size'
        if sha:
            h = hashlib.sha256()
            with open(path, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            if h.hexdigest() != sha:
                return False, 'sha256'
        return True, ''
    except OSError as ex:
        return False, str(ex)


def prefetch(keys):
    """并行预下载一组模型，单个失败不阻塞其他模型。"""
    errors = []
    with ThreadPoolExecutor(max_workers=min(4, len(keys))) as pool:
        for fut in [pool.submit(ensure_model, k) for k in keys]:
            try:
                fut.result()
            except Exception as ex:
                errors.append(str(ex))
    if errors:
        raise RuntimeError('; '.join(errors))
