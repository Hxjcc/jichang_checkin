"""GeeTest v4 鼠标点击轨迹与压缩（参考 wulu-geetest-bypass track 模块，MIT）。"""

import base64
import json
import math
import random
import time
import zlib

START = 0
MOVE = 1
END = 2
DOWN = 3
MOUSE = 1


def _round_point(pt):
    return (round(pt[0], 4), round(pt[1], 4))


def _timestamps(duration, base_time=0, base_interval=17, max_extra=10, min_interval=17):
    if duration <= 0:
        yield base_time
        return
    cur = 0
    yield cur + base_time
    while duration - cur >= min_interval:
        interval = max(min_interval, base_interval + random.randint(0, max_extra))
        nxt = cur + interval
        if duration - nxt >= min_interval:
            yield nxt + base_time
            cur = nxt
        else:
            break
    yield duration + base_time


def _control_points(start, end):
    x0, y0 = start
    x1, y1 = end
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    base = min(0.2, max(0.05, dist * 0.3))
    a1 = random.uniform(-math.pi, math.pi)
    a2 = random.uniform(-math.pi, math.pi)
    o1 = base * random.uniform(0.5, 1.0)
    o2 = base * random.uniform(0.5, 1.0)
    c1 = (x0 + dx * random.uniform(0.3, 0.7) + math.cos(a1) * o1,
          y0 + dy * random.uniform(0.3, 0.7) + math.sin(a1) * o1)
    c2 = (x1 - dx * random.uniform(0.3, 0.7) + math.cos(a2) * o2,
          y1 - dy * random.uniform(0.3, 0.7) + math.sin(a2) * o2)
    return c1, c2


def _bezier(t, p0, p1, cp1, cp2):
    x0, y0 = p0
    x1, y1 = p1
    cx1, cy1 = cp1
    cx2, cy2 = cp2
    mt = 1 - t
    return (
        mt ** 3 * x0 + 3 * mt ** 2 * t * cx1 + 3 * mt * t ** 2 * cx2 + t ** 3 * x1,
        mt ** 3 * y0 + 3 * mt ** 2 * t * cy1 + 3 * mt * t ** 2 * cy2 + t ** 3 * y1,
    )


def _segment(start, end, duration, base_time):
    times = list(_timestamps(duration, base_time))
    total = max(times[-1] - times[0], 1)
    cp1, cp2 = _control_points(start, end)
    events = [(times[0], *_round_point(start), MOVE)]
    for t in times[1:-1]:
        progress = (t - times[0]) / total
        eased = 3 * progress * progress - 2 * progress * progress * progress
        x, y = _bezier(eased, start, end, cp1, cp2)
        x = max(0.0, min(1.0, x + random.uniform(-0.002, 0.002)))
        y = max(0.0, min(1.0, y + random.uniform(-0.002, 0.002)))
        events.append((t, *_round_point((x, y)), MOVE))
    events.append((times[-1], *_round_point(end), MOVE))
    return events


class _TrackBuilder:
    def __init__(self, start):
        self._cur = start
        self.duration = 0
        self._events = [(0, *_round_point(start), START)]

    def move_to(self, x, y, duration):
        events = _segment(self._cur, (x, y), duration, self._events[-1][0])
        self._events.extend(events[1:])
        self._cur = (x, y)
        self.duration += duration
        return self

    def click(self, release_delay=90):
        self._events[-1] = (*self._events[-1][:3], DOWN)
        self._events.append((self._events[-1][0] + release_delay,
                             *_round_point(self._cur), END))
        self.duration += release_delay
        return self

    def build(self):
        return self._compress(self._events)

    def _compress(self, track, max_points=150, keep_ms=150):
        if len(track) <= max_points:
            return track
        first = track[0]
        rest = track[1:]
        moves = [p for p in rest if p[3] == MOVE]
        actions = [p for p in rest if p[3] != MOVE]
        if len(actions) >= max_points:
            return [first] + actions[-(max_points - 1):]
        need = max_points - len(actions) - 1
        end_time = track[-1][0]
        near = [p for p in moves if end_time - p[0] <= keep_ms]
        selected = near[-need:] if len(near) >= need else near[:]
        if len(selected) < need:
            older = [p for p in moves if p not in near]
            for p in reversed(older):
                if len(selected) >= need:
                    break
                selected.insert(0, p)
        return [first] + selected + actions


def _jitter(pt, amount):
    return (max(0.0, min(1.0, pt[0] + random.uniform(-amount, amount))),
            max(0.0, min(1.0, pt[1] + random.uniform(-amount, amount))))


def _build_sequence(targets, submit, passtime_range, el_w, el_h):
    n = len(targets) + (1 if submit is not None else 0)
    delays = [random.randint(80, 120) for _ in range(n)]
    move_total = max(random.randint(*passtime_range) - sum(delays), 1)
    weights = [random.random() for _ in range(n)]
    denom = sum(weights)
    moves = [max(int(move_total * w / denom), 1) for w in weights]
    moves[-1] = max(move_total - sum(moves[:-1]), 1)

    origin = (random.uniform(0.4, 0.6), random.uniform(0.9, 1.0))
    tb = _TrackBuilder(origin)
    for (tx, ty), delay, mv in zip(list(targets) + ([submit] if submit else []),
                                   delays, moves):
        tb.move_to(tx, ty, mv).click(delay)
    events = tb.build()
    begin_ms = int(time.time() * 1000)
    payload = {
        'm': MOUSE,
        'w': el_w,
        'h': el_h,
        's': begin_ms,
        'e': begin_ms + events[-1][0],
        'p': events,
    }
    return payload, events[-1][0]


def gen_click_track(clicks, img_w=300.0, img_h=200.0):
    """clicks: 归一化到图片的 [(x, y), ...]，范围为 0~1。"""
    if not clicks:
        raise ValueError('clicks 不能为空')
    el_w, el_h = 300.015625, 259.6015625
    targets = [_jitter((p[0] * img_w / el_w, p[1] * img_h / el_h), 0.02) for p in clicks]
    submit = _jitter((0.5, 0.92), 0.01)
    return _build_sequence(targets, submit, (2500, 4000), el_w, el_h)


def gen_nine_track(cells):
    """cells: 1-based [(row, col), ...]（行、列取值 1~3），九宫格点满自动提交。"""
    if not cells:
        raise ValueError('cells 不能为空')
    el_w, el_h = 300.015625, 259.6015625
    targets = [_jitter(((col - 0.5) / 3.0, (row - 0.5) / 3.0), 0.05) for row, col in cells]
    return _build_sequence(targets, None, (2500, 4000), el_w, el_h)


def track_zip(track_data, mtime=None):
    """与 fflate gzipSync 一致的 gzip + urlsafe base64（去掉末尾 =）。"""
    raw = json.dumps(track_data, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    compressor = zlib.compressobj(6, zlib.DEFLATED, -zlib.MAX_WBITS)
    deflated = compressor.compress(raw) + compressor.flush()
    header = (b'\x1f\x8b\x08\x00'
              + (int(time.time()) if mtime is None else mtime).to_bytes(4, 'little')
              + b'\x00\x03')
    trailer = ((zlib.crc32(raw) & 0xFFFFFFFF).to_bytes(4, 'little')
               + (len(raw) & 0xFFFFFFFF).to_bytes(4, 'little'))
    return base64.urlsafe_b64encode(header + deflated + trailer).decode('ascii').rstrip('=')
