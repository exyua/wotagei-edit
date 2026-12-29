"""Map counted musical beats to a sequence without rounding each beat.
No beat detection, audio processing, retiming or project changes. Python 3.10+.
"""
import argparse
import csv
import json
import re
from fractions import Fraction as F
from pathlib import Path

from frames import frame, nearest


def position(text, fps, origin=None):
    """Raw numbers mean relative frames. Timecodes may have an absolute origin."""
    if text.isdecimal():
        return F(int(text))
    if text.endswith("s"):
        return F(text[:-1]) * fps
    if origin and (";" in origin) != (";" in text):
        raise ValueError("输入时码与序列起点的丢帧格式不一致")
    return F(frame(text, fps) - (frame(origin, fps) if origin else 0))


def beat_number(text):
    # Absolute, one-based beat or eight-count + position within it.
    if text.isdecimal() and int(text) > 0:
        return int(text)
    m = re.fullmatch(r"([1-9]\d*)-([1-8])", text)
    if not m:
        raise ValueError(f"拍位 {text!r} 不明确，请写 14 或 2-6")
    return 8 * (int(m[1]) - 1) + int(m[2])


def beat_range(text, count):
    m = re.fullmatch(r"([1-9]\d*)-([1-8])-([1-8])", text)
    if m:
        lo, hi = (beat_number(f"{m[1]}-{x}") for x in (m[2], m[3]))
    elif ".." in text:
        left, right = text.split("..", 1)
        lo, hi = beat_number(left), beat_number(right)
    else:
        lo = hi = beat_number(text)
    if not 1 <= lo <= hi <= count:
        raise ValueError(f"区间 {text!r} 越界或倒序，当前共 {count} 拍")
    return lo, hi


def label(i):
    return f"{(i - 1) // 8 + 1}-{(i - 1) % 8 + 1}"


def number(x):
    return round(float(x), 7)


def point_reference(text, grid, previous=None):
    """Straight subdivisions, using the adjacent local interval, not an average BPM."""
    m = re.fullmatch(r'(\d+(?:-[1-8])?)(?:([+-])(\d+/\d+))?', text)
    if not m:
        raise ValueError(f"拍内位置 {text!r} 请写 2-6+1/2 或 3-1-1/4")
    i = beat_number(m[1])
    n = len(grid)-1
    try:
        part = F(m[3] or '0')
    except ZeroDivisionError:
        raise ValueError("拍内分数的分母不能为零") from None
    if i > n + 1 or not 0 <= part < 1:
        raise ValueError("分数须小于一拍，且拍位不能超过下一拍边界")
    base = grid[i-1]
    if part and m[2] == '-':
        earlier = previous if i == 1 else grid[i-2]
        if earlier is None:
            raise ValueError("第一拍前的分拍需要用 --previous 指定前一个实测拍点")
        base -= part * (base-earlier)
    elif part:
        if i > n:
            raise ValueError("该位置晚于下一拍边界")
        base += part * (grid[i]-base)
    return i, base


def point_row(text, base, fps, music_in):
    t = base/fps
    point = dict(position=text, frame=nearest(base), timeline_s=number(t))
    if music_in is not None:
        point["song_s"] = number(t+music_in)
    return point


def point_at(text, grid, fps, music_in, previous=None):
    _, base = point_reference(text, grid, previous)
    return point_row(text, base, fps, music_in)


def observation_parts(text):
    left, sep, value = text.partition("=")
    action, at, key = left.rpartition("@")
    action = action.strip()
    if not sep or not value or not key or "=" in value or (at and (not action or "@" in action)):
        raise ValueError("观察值请写 2-6=235 或 动作名@拍位=位置，例如 预备@1-1-1/2=94")
    return action, key, value


def build(args):
    fps, count = args.fps, args.count
    if fps <= 0 or not 1 <= count <= 10000:
        raise ValueError("帧率须为正，拍数使用 1 至 10000 的整数")
    if args.origin:
        frame(args.origin, fps)
    if args.music_in is not None and args.music_in < 0:
        raise ValueError("原曲入点不能为负")

    def pos(s):
        x = position(s, fps, args.origin)
        if x < 0:
            raise ValueError(f"{s!r} 早于序列起点")
        return x

    def pair(text):
        k, sep, t = text.partition("=")
        if not sep:
            raise ValueError("锚点或观察值请写 拍位=位置，例如 2-6=235")
        i = beat_number(k)
        if i > count:
            raise ValueError(f"第 {i} 拍超出乐句范围")
        return i, pos(t)

    first = pos(args.first)
    # The preceding interval can differ from the tempo of the new phrase.
    # Keep it separate so relative beat numbers, eights and CSV rows do not shift.
    previous = pos(args.previous) if getattr(args, 'previous', None) is not None else None
    if previous is not None and first - previous < 1:
        raise ValueError("前一拍须比第一拍早至少一帧")
    if args.bpm is not None:
        if args.bpm <= 0:
            raise ValueError("BPM 必须为正，且对应实际数拍的拍速")
        if args.pin:
            raise ValueError("变速乐句用 --first、--next 和 --pin 标记，不同时指定 --bpm")
        after = first + count * fps * 60 / args.bpm
    else:
        after = pos(args.next)
    anchors = {1: first, count + 1: after}
    for s in args.pin:
        i, x = pair(s)
        if i in anchors:
            raise ValueError(f"第 {i} 拍已有锚点")
        anchors[i] = x

    grid, sections = [], []
    keys = sorted(anchors)
    for i, j in zip(keys, keys[1:]):
        step = (anchors[j] - anchors[i]) / (j - i)
        if step < 1:
            raise ValueError("锚点须依次递增，每拍至少一帧")
        sections.append(dict(first_beat=i, last_beat=j-1, counted_bpm=number(60*fps/step)))
        grid.extend(anchors[i] + k * step for k in range(j-i))
    grid.append(after)
    f = [nearest(x) for x in grid]
    if args.total is not None and f[-1] > args.total:
        raise ValueError(f"乐句结束边界超出序列 {f[-1] - args.total} 帧，先核实拍位和尾部余量")

    def span(lo, hi):
        return dict(first_beat=lo, last_beat=hi, first_label=label(lo), last_label=label(hi),
                    start=f[lo-1], end_exclusive=f[hi], frames=f[hi]-f[lo-1])

    def row(i):
        t = grid[i-1]/fps
        item = dict(beat=i, eight=(i-1)//8+1, within=(i-1)%8+1,
                    start=f[i-1], end_exclusive=f[i], timeline_s=number(t))
        if args.music_in is not None:
            item["song_s"] = number(args.music_in+t)
        return item

    # Compare exact instants, not the spelling of equivalent subdivisions.
    # Include whole beats so a lone pickup rounded to beat one is also flagged.
    by_frame = {}

    def reference(key):
        i, exact = point_reference(key, grid, previous)
        bucket = by_frame.setdefault(nearest(exact), {})
        bucket.setdefault(exact, key)
        return i, exact

    observed = []
    for s in args.observe:
        action, key, value = observation_parts(s)
        i, exact = reference(key)
        actual = pos(value)
        if args.total is not None and nearest(actual) >= args.total:
            raise ValueError("观察值越出序列")
        ref = nearest(exact)
        item = dict(beat=i, label=label(i), reference=ref, observed=nearest(actual),
                    delta_frames=nearest(actual)-ref, delta_ms=number(1000*(actual-exact)/fps))
        if action or "/" in key:
            item["position"] = key
        if action:
            item["action"] = action
        observed.append(item)
    # Keep the heard transient at sample precision. A video frame denotes its
    # leading edge, not the closest audio sample or the centre of its exposure.
    accents = []
    brackets = []
    for name, sound, image, *end in [*(getattr(args, "accent", None) or []),
                                    *(getattr(args, "bracket", None) or [])]:
        action, at, key = name.strip().rpartition("@")
        action, key = action.strip(), key.strip()
        if not at or not action or "@" in action or not key:
            raise ValueError("请填 动作名@拍位、复听的起音位置、实拍帧。例 --accent 碰膝@2-1 7.213s 180 或 --bracket 折返@2-1 7.213s 179 181")
        i, exact = reference(key)
        heard, seen = pos(sound), pos(image)
        last = pos(end[0]) if end else seen
        if seen.denominator != 1 or last.denominator != 1:
            raise ValueError("画面事件请填整帧号、时码或恰在帧首的秒数")
        if last < seen:
            raise ValueError("候选末帧不能早于首帧")
        if args.total is not None and max(heard, last) >= args.total:
            raise ValueError("起音或画面事件越出序列，片尾边界没有画面")
        row_data = dict(action=action, position=key, beat=i, grid_frame=nearest(exact),
                        grid_s=number(exact/fps), sound_s=number(heard/fps),
                        sound_exact=f"{heard/fps}s", grid_exact=f"{exact/fps}s",
                        sound_containing_frame=int(heard), sound_nearest_frame=nearest(heard),
                        sound_minus_grid_ms=number(1000*(heard-exact)/fps))
        if args.total is not None and nearest(heard) == args.total:
            row_data["sound_nearest_is_end_boundary"] = True
        if args.music_in is not None:
            row_data["sound_file_s"] = number(args.music_in+heard/fps)
        if end:
            # Describe the display window, not the camera's exposure or a
            # measured instant. Classify before rounding for fractional rates.
            stop = last + 1
            relation = "before" if heard < seen else "inside" if heard < stop else "after"
            row_data.update(picture_window=[int(seen), int(stop)],
                            window_minus_sound_ms=[number(1000*(x-heard)/fps) for x in (seen, stop)],
                            sound_vs_window=relation)
            brackets.append(row_data)
        else:
            row_data.update(picture_frame=int(seen), picture_s=number(seen/fps),
                            picture_minus_grid_ms=number(1000*(seen-exact)/fps),
                            picture_minus_sound_ms=number(1000*(seen-heard)/fps),
                            picture_minus_sound_frames=number(seen-heard))
            accents.append(row_data)
    result = dict(fps=str(fps), count=count, method="tempo" if args.bpm is not None else "anchors",
                  phrase=span(1, count), last_beat_start=f[-2], next_beat_start=f[-1],
                  sections=sections, eights=[span(i, min(i+7, count)) for i in range(1, count+1, 8)],
                  selected=[span(*beat_range(s, count)) for s in args.select],
                  observations=observed)
    if accents:
        result["accents"] = accents
        result["accent_note"] = "声音用复听标记，画面按帧首。画减声为正指画面较晚。同帧也可能有毫秒差，差值不判对错。"
    if brackets:
        result["brackets"] = brackets
        result["bracket_note"] = ("候选首帧到末帧显示完为止，右端不含。before、inside、after 指声音相对该范围的位置。"
                                  "范围减声音为毫秒差。落在范围内仍不确定真实动作瞬间。")
    if previous is not None:
        start = nearest(previous)
        pickup = dict(start=start, end_exclusive=f[0], frames=f[0]-start,
                      timeline_s=number(previous/fps))
        if args.music_in is not None:
            pickup['song_s'] = number(args.music_in+previous/fps)
        result['previous_beat'] = pickup
    if args.point:
        result['points'] = [point_row(s, reference(s)[1], fps, args.music_in) for s in args.point]
    if by_frame:
        if args.total is not None and args.total in by_frame:
            result['end_boundary'] = dict(
                frame=args.total, last_picture_frame=args.total-1,
                positions=list(by_frame[args.total].values()),
                note="这些参考时刻取整后在序列结束边界，那里没有画面。不要把末手移到边界。")
        if previous is not None and nearest(previous) in by_frame:
            by_frame[nearest(previous)].setdefault(previous, 'previous')
        for i, x in enumerate(grid, 1):
            if f[i-1] in by_frame:
                by_frame[f[i-1]].setdefault(x, label(i))
        collisions = [
            dict(frame=k, positions=[bucket[x] for x in sorted(bucket)],
                 note=("取整后都在结束边界，这一格没有画面" if k == args.total else
                       "不同理论拍点显示在同一帧，不能据此判断动作错位"))
            for k, bucket in sorted(by_frame.items()) if len(bucket) > 1
        ]
        if collisions:
            result["frame_collisions"] = collisions
    rows = [row(i) for i in range(1, count+1)]
    if args.grid:
        result["grid"] = rows
    return result, rows


def main():
    p = argparse.ArgumentParser(description="把已经数清的拍位投到时间线。帧号从 0 开始，拍号从 1 开始，结束帧不含。")
    p.add_argument("--fps", required=True, type=F, help="序列帧率，例如 24000/1001")
    p.add_argument("--count", required=True, type=int, help="本段实际拍数，四个八拍填 32")
    p.add_argument("--first", required=True, help="第 1 拍。位置用帧号、时码或 3.25s")
    p.add_argument("--previous", help="可选，前一拍实测位置。支持第一拍前的分拍，不改本段编号和 CSV")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bpm", type=F, help="等拍速，用实际数拍的 BPM")
    mode.add_argument("--next", help="数完本段后的下一拍位置，32 拍填第 33 拍，不能填第 32 拍")
    p.add_argument("--pin", action="append", default=[], help="中间的已知音乐拍点，搭配 --next，可重复，例如 3-1=254")
    p.add_argument("--select", action="append", default=[], help="查询 2-6、1-4-8 或 2-8..3-2，可重复")
    p.add_argument("--point", action="append", default=[], help="等分拍内定位，例 2-6+1/2、3-1-1/4，可重复")
    p.add_argument("--observe", action="append", default=[], help="可重复，例如 2-6=235、预备@1-1-1/2=94、低手@3-1+1/2=275。支持下一拍边界，正差代表较晚")
    p.add_argument("--origin", help="序列起始时码，只影响时码输入")
    p.add_argument("--accent", action="append", nargs=3, metavar=("事件@拍位", "声音", "画面"),
                   help="复听后对照拍格、起音与画面帧。例如 碰膝@2-1 7.213s 180，可重复。位置用序列时间")
    p.add_argument("--bracket", action="append", nargs=4, metavar=("事件@拍位", "声音", "候选首帧", "候选末帧"),
                   help="折返等无法定帧时，比较已复听的声音与候选画面范围。输入两端均含，输出右端不含，可重复")
    p.add_argument("--music-in", type=F, help="连续常速母带在序列零点的原曲秒数")
    p.add_argument("--total", type=int, help="可选的序列总帧数校验")
    p.add_argument("--grid", action="store_true", help="同时返回每一拍")
    p.add_argument("--csv", type=Path, help="另存一份新 CSV 供核对，每拍一行")
    try:
        args = p.parse_args()
        result, rows = build(args)
        if args.csv:
            if args.csv.suffix.lower() != ".csv":
                raise ValueError("拍表请使用未占用的 .csv 文件名")
            with args.csv.open("x", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except ZeroDivisionError:
        p.error("分数的分母不能为零，请检查帧率、拍速和输入时间")
    except (ValueError, OSError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
