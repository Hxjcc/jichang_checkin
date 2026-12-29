"""GeeTest v4 三类交互验证码的本地 ONNX 求解器：icon / word / nine。

模型与推理解法参考 wulu007/geetest-bypass（MIT License）：
- icon（direction）：YOLO9 方向检测 + 箭头题目 MD5 映射 + 全局指派；
- icon（similarity）：YOLO 图标检测 + Siamese 特征（0/±45° 旋转 TTA）余弦匹配；
- word：YOLO 字符定位 + PP-OCRv6 rec 单字峰值帧 CTC 后验向量余弦匹配、全局最优指派；
- nine：MobileCLIP-S0 视觉语义向量匹配提示图与 9 个格子，结合组合内聚度选出 nine_nums 个格子。
"""

import ast
import itertools
import math
from collections.abc import Sequence
from functools import lru_cache
from io import BytesIO

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

from .models import ensure_model

CONF_THRES = 0.15
IOU_THRES = 0.45
MAX_DET = 4

SIM_CONF_THRES = 0.25
SIM_IOU_THRES = 0.45
SIM_MAX_DET = 5
SIM_ANGLES = (0.0, 45.0, -45.0)

DIR_HASHES = {
    '8da090c135ff029f3b5e19f4c44f73c8': 'u',
    'cb0eaa639b2117a69a81af3d8c1496a1': 'd',
    '315ce8665e781dabcd1eb09d3e604803': 'l',
    '38bd9dda695098c7dfad74c921923a7d': 'lu',
    '502e51dbabf411beba2dcd55fd38ebbd': 'ld',
    '2b2387f566f6a03ed594d4d7cfda471f': 'r',
    '78dc29045d587ad054c7353732df53c5': 'ru',
    '23ef93e6b0e0df0e15b66667c99a5fb4': 'rd',
}


def _session(path):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), sess_options=opts, providers=['CPUExecutionProvider'])


def _static_dim(dim, fallback):
    return dim if isinstance(dim, int) and dim > 0 else fallback


# ---------------------------------------------------------------------------
# 通用图像与 YOLO 工具
# ---------------------------------------------------------------------------

def decode_cv(raw):
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError('图片解码失败')
    return img


def to_bgr_white(img):
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        return np.clip(bgr * alpha + 255.0 * (1.0 - alpha), 0, 255).astype(np.uint8)
    return img[:, :, :3]


def to_rgb_white(src):
    img = decode_cv(src) if isinstance(src, (bytes, bytearray)) else src
    if img is None:
        raise ValueError('图片解码失败')
    return to_bgr_white(img)[..., ::-1].copy()


def _letterbox_params(shape, target):
    h, w = shape
    in_h, in_w = target
    r = min(in_w / w, in_h / h)
    nw, nh = round(w * r), round(h * r)
    pw, ph = (in_w - nw) // 2, (in_h - nh) // 2
    return r, nw, nh, pw, ph


def _letterbox_blob(bgr, shape):
    in_h, in_w = shape
    bgr = to_bgr_white(bgr)
    _, nw, nh, pw, ph = _letterbox_params(bgr.shape[:2], shape)
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((in_h, in_w, 3), 114, np.uint8)
    canvas[ph:ph + nh, pw:pw + nw] = resized
    blob = canvas[..., ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
    return np.ascontiguousarray(blob[None])


def _box_format(meta, default='xyxy'):
    fmt = (meta.get('box_format') or '').strip().lower()
    if fmt in ('xyxy', 'cxcywh'):
        return fmt
    if 'libreyolo_version' in meta:
        return 'xyxy'
    return default


@lru_cache(maxsize=8)
def _yolo(key, default_fmt='xyxy'):
    sess = _session(ensure_model(key))
    meta = sess.get_modelmeta().custom_metadata_map
    inp = sess.get_inputs()[0]
    shape = (_static_dim(inp.shape[2], 320), _static_dim(inp.shape[3], 320))
    return sess, inp.name, shape, _box_format(meta, default_fmt), meta


def _run_yolo(key, bgr, conf_thres, iou_thres, max_det, expected_nc=None, default_fmt='xyxy'):
    sess, inp_name, shape, box_fmt, _ = _yolo(key, default_fmt)
    h, w = bgr.shape[:2]
    blob = _letterbox_blob(bgr, shape)
    raw = np.asarray(sess.run(None, {inp_name: blob})[0])[0]
    rows = raw.T if raw.shape[0] < raw.shape[1] else raw
    if rows.shape[1] < 5 or (expected_nc is not None and rows.shape[1] != 4 + expected_nc):
        raise RuntimeError('YOLO 输出形状异常: {}'.format(rows.shape))
    probs = rows[:, 4:]
    confs = probs.max(axis=1)
    cls_ids = probs.argmax(axis=1)
    mask = confs >= conf_thres
    if not np.any(mask):
        return (np.empty((0, 4), dtype=np.float32), np.empty((0,), dtype=np.float32),
                np.empty((0,), dtype=np.int64), np.empty((0, probs.shape[1]), dtype=np.float32))

    coords = rows[mask, :4]
    a, b, c, d = coords.T
    if box_fmt == 'cxcywh':
        x1, y1, x2, y2 = a - c / 2, b - d / 2, a + c / 2, b + d / 2
    else:
        x1, y1, x2, y2 = a, b, c, d
    in_h, in_w = shape
    r, _, _, pw, ph = _letterbox_params((h, w), shape)
    boxes = np.stack((
        np.clip((x1 - pw) / r, 0, w), np.clip((y1 - ph) / r, 0, h),
        np.clip((x2 - pw) / r, 0, w), np.clip((y2 - ph) / r, 0, h),
    ), axis=1)
    confs, cls_ids, probs = confs[mask], cls_ids[mask], probs[mask]

    order = np.argsort(-confs)
    keep = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        if not rest.size:
            break
        ix1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        iy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        ix2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        iy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0, ix2 - ix1) * np.maximum(0, iy2 - iy1)
        area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        iou = inter / (area_i + area_r - inter + 1e-7)
        order = rest[iou <= iou_thres]
    keep = keep[:max_det]
    return boxes[keep], confs[keep], cls_ids[keep], probs[keep]


def _assign_one_to_one(score_matrix):
    """最大化总分的行到列一一指派（行数不超过列数）。"""
    n, m = score_matrix.shape
    if n > m:
        raise ValueError('题目数 {} 多于候选框数 {}'.format(n, m))
    if n == 0:
        return []
    if math.perm(m, n) <= 50000:
        perms = np.array(list(itertools.permutations(range(m), n)))
        return perms[np.argmax(score_matrix[np.arange(n), perms].sum(axis=1))].tolist()
    chosen = [-1] * n
    used_r, used_c = set(), set()
    for flat in np.argsort(-score_matrix, axis=None):
        r, c = divmod(int(flat), m)
        if r not in used_r and c not in used_c:
            chosen[r] = c
            used_r.add(r)
            used_c.add(c)
            if len(used_r) == n:
                break
    return chosen


def _box_center(box, h, w):
    x1, y1, x2, y2 = (float(v) for v in box)
    return (min(1.0, max(0.0, (x1 + (x2 - x1) / 2.0) / w)),
            min(1.0, max(0.0, (y1 + (y2 - y1) / 2.0) / h)))


# ---------------------------------------------------------------------------
# icon
# ---------------------------------------------------------------------------

def detect_icon_type(ques_paths):
    paths = [str(p) for p in (ques_paths or [])]
    if any('icon_arrows' in p or 'icon_material' in p for p in paths):
        return 'direction'
    if any(p.lstrip('/').startswith('static_resources/icon/') for p in paths):
        return 'similarity'
    return 'direction'


def _solve_icon_direction(bg, ques):
    import hashlib
    dirs = []
    for q in ques:
        d = DIR_HASHES.get(hashlib.md5(q).hexdigest())
        if d is None:
            raise ValueError('未知的方向图标 MD5')
        dirs.append(d)
    _, _, _, _, meta = _yolo('icon_direction', 'cxcywh')
    raw_names = meta.get('names')
    names = tuple(ast.literal_eval(raw_names)[i] for i in sorted(ast.literal_eval(raw_names))) if raw_names else ('u', 'd', 'l', 'r', 'lu', 'ld', 'ru', 'rd')
    h, w = bg.shape[:2]
    boxes, confs, cls_ids, probs = _run_yolo(
        'icon_direction', bg, CONF_THRES, IOU_THRES, MAX_DET,
        expected_nc=len(names), default_fmt='cxcywh',
    )
    if len(boxes) < len(dirs):
        raise ValueError('icon(direction) 只检测到 {} 个图标，题目需要 {}'.format(len(boxes), len(dirs)))
    dir_to_col = {n: i for i, n in enumerate(names)}
    col_idx = [dir_to_col[d] for d in dirs]
    score = np.log(np.clip(probs[:, col_idx].T, 1e-6, 1.0))
    matched = _assign_one_to_one(score)
    return [_box_center(boxes[i], h, w) for i in matched]


@lru_cache(maxsize=1)
def _siamese():
    sess = _session(ensure_model('icon_siamese'))
    meta = sess.get_modelmeta().custom_metadata_map
    inp = sess.get_inputs()[0]
    size = int(meta.get('img_size', _static_dim(inp.shape[2], 64)))
    mean = np.asarray(ast.literal_eval(meta['mean']) if 'mean' in meta else (0.485, 0.456, 0.406), np.float32).reshape(3, 1, 1)
    std = np.asarray(ast.literal_eval(meta['std']) if 'std' in meta else (0.229, 0.224, 0.225), np.float32).reshape(3, 1, 1)
    return sess, inp.name, size, mean, std


def _prep_icon_rgb(rgb, size, mean, std):
    im = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_LINEAR)
    chw = im.transpose(2, 0, 1).astype(np.float32) / 255.0
    return (chw - mean) / std


def _rot_prompt_blobs(rgb, size, mean, std):
    im = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_LINEAR)
    center = ((size - 1) / 2.0, (size - 1) / 2.0)
    out = []
    for ang in SIM_ANGLES:
        if ang == 0.0:
            r = im
        else:
            m = cv2.getRotationMatrix2D(center, ang, 1.0)
            r = cv2.warpAffine(im, m, (size, size), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
        chw = r.transpose(2, 0, 1).astype(np.float32) / 255.0
        out.append((chw - mean) / std)
    return out


def _solve_icon_similarity(bg, ques):
    h, w = bg.shape[:2]
    boxes, _, _, _ = _run_yolo('icon_locate', bg, SIM_CONF_THRES, SIM_IOU_THRES, SIM_MAX_DET)
    boxes = [b for b in boxes if b[2] > b[0] and b[3] > b[1]]
    if len(boxes) < len(ques):
        raise ValueError('icon(similarity) 只检测到 {} 个图标，题目需要 {}'.format(len(boxes), len(ques)))
    crops = [bg[int(y1):int(y2), int(x1):int(x2)] for x1, y1, x2, y2 in boxes]
    sess, inp_name, size, mean, std = _siamese()
    q_blobs = [b for q in ques for b in _rot_prompt_blobs(to_rgb_white(q), size, mean, std)]
    c_blobs = [_prep_icon_rgb(to_rgb_white(c), size, mean, std) for c in crops]
    blob = np.stack([*q_blobs, *c_blobs]).astype(np.float32)
    embs = np.asarray(sess.run(None, {inp_name: blob})[0])
    embs = embs / (np.linalg.norm(embs, axis=1, keepdims=True) + 1e-9)
    n = len(ques)
    q_embs = embs[:n * len(SIM_ANGLES)].reshape(n, len(SIM_ANGLES), -1)
    c_embs = embs[n * len(SIM_ANGLES):]
    sim = np.einsum('nkd,md->knm', q_embs, c_embs).max(axis=0)
    matched = _assign_one_to_one(sim)
    return [_box_center(boxes[i], h, w) for i in matched]


def solve_icon(imgs, ques, icon_type=None, ques_paths=None):
    """返回归一化到 0~1 的 [(x, y), ...]（与题目顺序一致）。"""
    bg = to_bgr_white(decode_cv(imgs))
    if icon_type is None:
        icon_type = detect_icon_type(ques_paths)
    if icon_type == 'similarity':
        return _solve_icon_similarity(bg, ques)
    return _solve_icon_direction(bg, ques)


# ---------------------------------------------------------------------------
# word
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _word_rec():
    sess = _session(ensure_model('word_rec'))
    inp = sess.get_inputs()[0]
    return sess, inp.name, _static_dim(inp.shape[2], 48)


def _norm_rec_image(img, height, width):
    resized_w = min(math.ceil(height * img.shape[1] / float(img.shape[0])), width)
    resized = cv2.resize(img, (resized_w, height)).astype(np.float32)
    canvas = np.zeros((3, height, width), np.float32)
    canvas[:, :, :resized_w] = (resized.transpose((2, 0, 1)) / 255.0 - 0.5) / 0.5
    return canvas, resized_w


def _word_features(images):
    """取每个字非空白概率最集中的那一帧 CTC 后验作为特征（对对齐偏移最稳）。"""
    sess, inp_name, height = _word_rec()
    feats = []
    for start in range(0, len(images), 8):
        chunk = images[start:start + 8]
        ratio = max(max(im.shape[1] / float(im.shape[0]) for im in chunk), 2.0)
        width = int(height * ratio)
        packed = [_norm_rec_image(im, height, width) for im in chunk]
        blob = np.stack([p[0] for p in packed])
        out = np.asarray(sess.run(None, {inp_name: blob})[0])
        t_steps = out.shape[1]
        for i, (_, rw) in enumerate(packed):
            frames = max(1, min(t_steps, int(round(rw * t_steps / float(width)))))
            seq = out[i, :frames]
            best_frame = int(np.argmax(seq[:, 1:].sum(axis=1)))
            feats.append(seq[best_frame])
    arr = np.stack(feats)
    return arr / (np.linalg.norm(arr, axis=1, keepdims=True) + 1e-9)


def solve_word(imgs, ques, conf=0.4, iou=0.45, max_candidates=10):
    """返回归一化到 0~1 的 [(x, y), ...]，顺序与题目字一致。"""
    bg = to_bgr_white(decode_cv(imgs))
    h, w = bg.shape[:2]
    boxes, _, _, _ = _run_yolo('word_locate', bg, conf, iou, max_candidates)
    if len(boxes) < len(ques):
        raise ValueError('word 只检测到 {} 个字框，题目需要 {}'.format(len(boxes), len(ques)))
    boxes_list = []
    crops = []
    for x1, y1, x2, y2 in boxes:
        xa, ya, xb, yb = int(x1), int(y1), int(x2), int(y2)
        if xb > xa and yb > ya:
            boxes_list.append((xa, ya, xb - xa, yb - ya))
            crops.append(bg[ya:yb, xa:xb])
    if len(boxes_list) < len(ques):
        raise ValueError('word 有效字框不足')
    prompts = [to_bgr_white(decode_cv(q)) for q in ques]
    units = _word_features([*prompts, *crops])
    n = len(prompts)
    sim = units[:n] @ units[n:].T
    order = _assign_one_to_one(sim)
    return [
        ((boxes_list[i][0] + boxes_list[i][2] / 2.0) / w,
         (boxes_list[i][1] + boxes_list[i][3] / 2.0) / h)
        for i in order
    ]


# ---------------------------------------------------------------------------
# nine
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _nine_clip():
    return _session(ensure_model('nine_clip'))


def _bar_rows(img):
    h = img.height
    bottom = img.crop((0, max(0, h - 8), img.width, h)).convert('RGB')
    means = np.asarray(bottom).mean(axis=(1, 2))[::-1]
    dark = means < 30
    if dark.all():
        return len(means)
    return int(np.argmin(dark))


def _split_nine_cells(img):
    bar = _bar_rows(img)
    if bar:
        img = img.crop((0, 0, img.width, img.height - bar))
    w, h = img.width, img.height
    xs = [math.ceil(i * w / 3) for i in range(3)]
    ys = [math.ceil(i * h / 3) for i in range(3)]
    cw, ch = w // 3, h // 3
    return [img.crop((xs[c], ys[r], xs[c] + cw, ys[r] + ch)) for r in range(3) for c in range(3)]


def _nine_pad_tensor(im, size=256):
    """保持长宽比缩放到正方形，白底填充（不裁掉物体边缘）。"""
    w, h = im.size
    s = size / float(max(w, h))
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    im = im.resize((nw, nh), Image.Resampling.BICUBIC)
    bg = Image.new('RGB', (size, size), (255, 255, 255))
    bg.paste(im, ((size - nw) // 2, (size - nh) // 2))
    return np.transpose(np.asarray(bg, np.float32) / 255.0, (2, 0, 1))


def solve_nine(imgs, ques, nine_nums=3, cohesion_weight=0.4):
    """用 MobileCLIP 语义向量匹配提示图与格子，并结合同类格子的内部相似度选 N 格。

    返回 1-based [[row, col], ...]（行、列 1~3），按格子从左到右、从上到下排序。
    """
    sess = _nine_clip()
    inp_name = sess.get_inputs()[0].name
    grid = Image.open(BytesIO(imgs)).convert('RGB')
    cells = _split_nine_cells(grid)
    p_rgba = Image.open(BytesIO(ques[0])).convert('RGBA')
    bg = Image.new('RGBA', p_rgba.size, (255, 255, 255, 255))
    bg.alpha_composite(p_rgba)
    prompt = bg.convert('RGB')

    batch = np.stack([_nine_pad_tensor(prompt)] + [_nine_pad_tensor(c) for c in cells])
    embs = np.asarray(sess.run(None, {inp_name: batch})[0], dtype=np.float32)
    embs = embs / (np.linalg.norm(embs, axis=1, keepdims=True) + 1e-9)
    pe, ce = embs[0], embs[1:]
    p_sims = ce @ pe
    c_sims = ce @ ce.T

    n = int(nine_nums or 3)
    n = max(1, min(9, n))
    best_combo = None
    best_score = -1e9
    for cb in itertools.combinations(range(9), n):
        pairs = list(itertools.combinations(cb, 2))
        coh = sum(c_sims[a, b] for a, b in pairs) / len(pairs) if pairs else 0.0
        sc = float(p_sims[list(cb)].mean()) + cohesion_weight * coh
        if sc > best_score:
            best_score = sc
            best_combo = cb
    return [[i // 3 + 1, i % 3 + 1] for i in sorted(best_combo)]


def preload_for(captcha_type, icon_type=None):
    """提前并行下载该题型所需模型，避免首次求解时串行等待。"""
    from .models import prefetch
    if captcha_type == 'nine':
        prefetch(['nine_clip'])
    elif captcha_type == 'word':
        prefetch(['word_locate', 'word_rec'])
    elif captcha_type == 'icon':
        if icon_type == 'similarity':
            prefetch(['icon_locate', 'icon_siamese'])
        else:
            prefetch(['icon_direction'])
