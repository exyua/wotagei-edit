"""Compare two constant-rate views using hand-marked physical events.

A is the reference. Add a shift to B time to express it on A's clock.
Each mark is one source frame or START+COUNT frames. Only 'live' votes.
A match is necessary for a single offset, never proof of the same take.
No image matching, audio inference, retiming, project or file access.
"""
import argparse
from fractions import Fraction as F
import json
from math import ceil, floor
import re

import frames


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rate(raw):
    require(re.fullmatch(r'[0-9]{1,8}(?:/[0-9]{1,8})?', str(raw)),
            '帧率请用整数或精确分数，如 25 或 30000/1001')
    fps = F(raw)
    frames.timecode(0, fps)
    return fps


def point(token, fps):
    text = str(token)
    if re.fullmatch('[0-9]{1,10}', text):
        return int(text)
    require(len(text) <= 21 and ':' in text, '请填相对文件开头的帧号或时码')
    return frames.frame(text, fps)


def span(mark, fps):
    token, separator, number = str(mark).partition('+')
    start = point(token, fps)
    if separator:
        require(re.fullmatch(r'[0-9]{1,8}', number) and int(number) > 0,
                '动作点可写为帧号或首帧+帧数，例如 180+3')
    return start, start + (int(number) if separator else 1)


def solve(fps_a, fps_b, events, span_a=None, frames_b=None):
    """Intersect possible displacements. Units inside the solver are A frames.

    For A=[a0,a1) and B=[b0,b1) scaled into the same timebase, A and
    B+d share a time iff a0-b1 < d < a1-b0. Both bounds are open.
    """
    fa, fb = rate(fps_a), rate(fps_b)
    ratio = fa/fb
    if frames_b is not None:
        require(re.fullmatch(r'[0-9]{1,10}', str(frames_b)) and int(frames_b) > 0,
                'B 的长度请填正整数总帧数')
        frames_b = int(frames_b)
    if span_a is not None:
        require(frames_b is not None and len(span_a) == 2,
                '核对余量请同时给出 --span-a 起点 终点 和 --frames-b 总帧数')
        first, end = (point(s, fa) for s in span_a)
        require(first < end, 'A 要保留的动作区间从小到大，终点不含')
    labels = set()
    live, others, records = [], [], []
    for kind, key, a, b in events:
        require(kind in ('live','check','screen','beat'), '事件类型可用 live、check、screen 或 beat')
        require(isinstance(key,str) and 1 <= len(key) <= 80 and key.isprintable()
                and key == key.strip() and key not in labels, '请给每个事件不同的简短名称，去掉首尾空格')
        labels.add(key)
        require(len(labels) <= 512, '请按段检查，每次最多 512 个事件')
        aa, bb = span(a,fa), span(b,fb)
        require(frames_b is None or bb[1] <= frames_b, '事件超出 B 的帧数，请核对 ' + key)
        lo, hi = aa[0] - bb[1]*ratio, aa[1] - bb[0]*ratio
        rec = dict(key=key, kind=kind, a=aa, b=bb,
                   possible_shift_a_frames_open=[str(lo),str(hi)])
        records.append(rec)
        (live if kind == 'live' else others).append((lo,hi,rec))
    require(records, '至少给出一项两边可见的事件')
    out = dict(status='no_live_event', integer_a_placements_inclusive=None,
               proved_same_take=False, fps_a=str(fa), fps_b=str(fb),
               direction='A_seconds = B_seconds + shift_seconds',
               live_events=len(live), live_only_shift_seconds_open=None,
               live_only_integer_a_placements_inclusive=None, events=records,
               note='只查给定区间能否共用一个固定片头偏移。屏幕和拍点不参与求解。'
                    '不能据此认定同一遍或手脚可见。检查没纳入计算的动作和现场声。')
    if not live:
        return out
    lower = max(live,key=lambda x:x[0])
    upper = min(live,key=lambda x:x[1])
    l, h = lower[0], upper[1]
    if l >= h:
        out.update(status='conflict', conflict_pair=[upper[2]['key'],lower[2]['key']],
                   gap_a_frames=str(l-h))
        return out
    # Several labels on one simultaneous action do not establish time-span.
    separated = any(p['a'][1] <= q['a'][0] and p['b'][1] <= q['b'][0]
                    for _,_,p in live for _,_,q in live)
    start, stop = floor(l)+1, ceil(h)-1
    out.update(status='possible' if separated else 'one_time_region',
               live_only_shift_seconds_open=[str(l/fa),str(h/fa)],
               live_only_integer_a_placements_inclusive=[start,stop] if start<=stop else None)
    out['other_events_disjoint'] = [e['key'] for a,b,e in others if a>=h or b<=l]
    # Compare unused physical events jointly. Never use them to refit the suggestion.
    checks = [(a,b,e) for a,b,e in others if e['kind']=='check']
    shared = None
    if checks:
        overlaps = [e['key'] for _,_,e in checks if any(
            max(e[k][0], v[k][0]) < min(e[k][1], v[k][1])
            for _,_,v in live for k in ('a','b'))]
        low = max([l]+[a for a,b,e in checks])
        high = min([h]+[b for a,b,e in checks])
        shared = [floor(low)+1,ceil(high)-1]
        out['held_out'] = dict(count=len(checks), continuous_compatible=low<high,
                               overlaps_live_time=overlaps,
                               surviving_integer_a_placements_inclusive=shared if shared[0]<=shared[1] else None)
        if low>=high:
            out['status']='check_conflict'
            return out
    if start > stop:
        out['status'] = out['grid_status'] = 'no_whole_frame_solution'
        return out
    out['grid_status']='possible'
    if shared is not None:
        if shared[0]>shared[1]:
            out['status']=out['grid_status']='check_no_whole_frame_solution'
            return out
        start,stop=shared
        if len(overlaps)==len(checks):
            out['status']='check_same_time_region'
    if span_a is not None:
        # Use frame boundaries, not frame centers, for footage handles.
        duration = frames_b*ratio
        a = max(start,ceil(end-duration))
        b = min(stop,first)
        ok = a <= b
        result = ('none' if not ok else 'all' if (a,b)==(start,stop) else 'some')
        out['coverage'] = dict(requested_a=[first,end], frames_b=frames_b,
                               tested_integer_a_placements_inclusive=[start,stop],
                               length_b_in_a_frames=str(duration),
                               feasible_integer_a_placements_inclusive=[a,b] if ok else None,
                               placements_covering_span=result,
                               head_short_at_best_frames=max(0,start-first),
                               tail_short_at_best_frames=max(0,ceil(end-stop-duration)),
                               note='仅核片长。首尾缺口分别取最优位置，两处都为零也可能无法同时保全。')
        if not ok:
            out['status']='span_incomplete'
            return out
        start,stop=a,b
    if out['status']=='possible':
        out['integer_a_placements_inclusive']=[start,stop]
    return out


def main():
    p = argparse.ArgumentParser(description='按共同动作核对两个机位的固定偏移和片头片尾余量，不改素材。')
    p.add_argument('--fps-a', required=True, help='参考画面帧率，如 25 或 24000/1001')
    p.add_argument('--fps-b', required=True, help='第二机位帧率')
    p.add_argument('--event', nargs=4, metavar=('TYPE','NAME','A','B'), action='append',
                   required=True, help='live 实拍动作，check 另留的复核点，screen 屏幕，beat 音乐。帧号从零计，可写首帧+帧数')
    p.add_argument('--span-a', nargs=2, metavar=('IN','OUT'), help='要求 B 能覆盖的 A 区间，终点不含')
    p.add_argument('--frames-b', help='B 文件总帧数')
    args = p.parse_args()
    try:
        result=solve(args.fps_a, args.fps_b, args.event, args.span_a, args.frames_b)
    except (ValueError, ZeroDivisionError) as e:
        p.error(str(e) if not isinstance(e,ZeroDivisionError) else '帧率分母不能为零')
    try:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except UnicodeEncodeError:
        print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
