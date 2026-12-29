"""Place whole takes against ONE continuous song and flag impossible cuts.
Reads positions only. No auto cut, audio edit, duration change or NLE writes.
"""
import argparse
import json
from fractions import Fraction as F
from beats import number, position
from frames import nearest


def keyed(values, size, single=False):
    out = {}
    for spec in values:
        n, sep, v = spec.partition("=")
        if not sep or not n.isdecimal() or not 1 <= int(n) <= size or not v:
            raise ValueError(f"缺少有效遍次或位置 {spec!r}，遍次从 1 开始")
        if single and int(n) in out:
            raise ValueError(f"第 {n} 遍重复指定")
        out.setdefault(int(n), []).append(v)
    return out


def ordered_windows(items, joins, total, issues):
    """For a cut after take i, finish ALL earlier actions before ANY later one.

    Keep the intersection and hit fields pairwise. A valid boundary here
    cannot resolve an overlap inside either group, or replace missing footage.
    """
    if not joins:
        return
    later = [items[-1]]
    for row in reversed(items[1:-1]):
        later.append(min(row, later[-1], key=lambda t: t["start"]))
    last = items[0]
    for row, first, join in zip(items, reversed(later), joins):
        last = max(last, row, key=lambda t: t["end_exclusive"])
        lo = max(0, last["end_exclusive"])
        hi = first["start"] if total is None else min(total, first["start"])
        gap = max(0, hi - lo)
        fx = join["requested_fx_frames"]
        a, b = join["pair"]
        local_lo, local_hi = row["end_exclusive"], items[b-1]["start"]
        join.update(clean_gap_frames=gap, clean_gap=[lo, hi] if gap else None,
                    cut_bounds_inclusive=[lo, hi] if lo <= hi else None,
                    clear_fx_fits=hi - lo >= fx, no_obstruction_from=first["start"],
                    latest_before_take=last["take"], earliest_after_take=first["take"])
        # Preserve adjacent-pair diagnostics without recommending an unsafe cut.
        if (lo, hi) != (local_lo, local_hi):
            join["pair_gap_frames"] = max(0, local_hi - local_lo)
            note = (f"第 {a} 至第 {b} 遍按指定顺序，先看第 {last['take']} 遍末手、"
                    f"第 {first['take']} 遍预备和序列边界。")
            issues.append(note + (f"可切边界 {lo} 至 {hi}，空 {gap} 帧" if lo <= hi
                                  else "没有能保住两侧全部动作的顺序剪点"))
        if fx > gap:
            issues.append(f"第 {a} 至第 {b} 遍之间只有 {gap} 帧无动作空隙，需改短、移开或去掉遮挡")


def build(a):
    if a.fps <= 0 or a.music_in < 0 or a.fx < 0 or (a.total is not None and a.total <= 0):
        raise ValueError("检查帧率、歌曲入点、特效帧数与序列长度")
    num = len(a.take)
    rates = keyed(a.rate, num, True)
    placements = keyed(a.place, num, True)
    checks = keyed(a.check, num)
    items, joins, issues = [], [], []

    def pos(s, rate):
        x = position(s, rate)
        if x < 0 or x.denominator != 1:
            raise ValueError("请提供相对于文件零点的非负整帧或对应时码")
        return int(x)

    for k, (offset, ready, hit, last) in enumerate(a.take, 1):
        rate = F(rates[k][0]) if k in rates else a.fps
        if rate <= 0:
            raise ValueError(f"第 {k} 遍源帧率须为正")
        r, h, z = [pos(s, rate) for s in (ready, hit, last)]
        if not r <= h <= z:
            raise ValueError(f"第 {k} 遍应满足 预备 ≤ 关键动作 ≤ 最后必留帧")
        natural = None if offset == "?" else F(offset) - a.music_in
        if k in placements:
            shift = F(pos(placements[k][0], a.fps), a.fps) - h / rate
            mode = "manual_hit" if natural is None else "remapped"
        elif natural is not None:
            shift, mode = natural, "camera_candidate"
        else:
            raise ValueError(f"第 {k} 遍缺现场偏移，须用 --place {k}=时间线关键帧号 指定对照点")

        def tl(frame):
            return (shift + frame / rate) * a.fps

        p, q, stop = [nearest(tl(i)) for i in (r, h, z+1)]
        row = dict(take=k, mode=mode, source_fps=str(rate), source=[r, z+1],
                   source_hit=h, start=p, hit=q, end_exclusive=stop,
                   song_hit_s=number(a.music_in + shift + h / rate),
                   moved_from_camera_ms=None if natural is None else number((shift-natural)*1000),
                   checks=[])
        if p < 0:
            issues.append(f"第 {k} 遍预备在序列之前 {-p} 帧")
        if a.total is not None and stop > a.total:
            issues.append(f"第 {k} 遍缺少尾部 {stop-a.total} 帧")
        if not p <= q < stop:
            issues.append(f"第 {k} 遍关键动作在换帧率后没有对应显示帧，回看相邻源帧")
        if rate != a.fps:
            issues.append(f"第 {k} 遍帧率不同，边界按最近帧估计，需逐帧复查采样和手势")
        if k in placements:
            issues.append(f"第 {k} 遍按指定关键动作重新定位，另验中段与收势，不能据此声称全程现场同步")
        for spec in checks.get(k, []):
            s, sep, t = spec.partition("@")
            if not sep:
                raise ValueError("校验用 遍次=源帧@时间线帧，例如 2=136@365")
            source, actual = pos(s, rate), pos(t, a.fps)
            expected = tl(source)
            if a.total is not None and actual >= a.total:
                raise ValueError(f"校验位置 {actual} 超出序列")
            delta = actual-nearest(expected)
            row["checks"].append(dict(source=source, timeline=actual, expected=nearest(expected),
                                      delta_frames=delta, delta_ms=number((actual-expected)*1000/a.fps),
                                      source_after_ready_frames=max(0, source-r),
                                      starts_after_ready_frames=max(0, actual-p),
                                      starts_after_hit_frames=max(0, actual-q)))
            if delta:
                issues.append(f"第 {k} 遍源帧 {source} 对应位置相差 {delta:+d} 帧")
            if source > r and actual <= p:
                issues.append(f"第 {k} 遍 @{actual} 已经上画，但这段的源入点在预备之后 {source-r} 个源帧。"
                              "检查更早片段和实际采样，平移不能找回这段没有取用的画面")
            if actual > p and source > r:
                # Each check is one clip's in point. Earlier clips or overlays might
                # contain the rest of the take. No duration or visibility is known.
                phase = "关键动作之后" if actual > q and source > h else "预备之后"
                watch = "预备和关键动作" if phase == "关键动作之后" else "预备动作"
                issues.append(f"第 {k} 遍 @{actual} 这个片段从{phase}开始，比预备晚 {actual-p} 个序列帧，源入点晚 {source-r} 个源帧。"
                              f"检查更早的片段或上层是否已显示{watch}")
        for earlier in items[:-1]:
            both = min(earlier["end_exclusive"], stop)-max(earlier["start"], p)
            if both > 0:
                issues.append(f"非相邻的第 {earlier['take']} 和第 {k} 遍也有 {both} 帧重叠，先查录次和配拍")
        if items:
            prev = items[-1]
            lo = prev["end_exclusive"]
            common = [max(prev["start"], p), min(lo, stop)]
            overlap = max(0, common[1]-common[0])
            if overlap:
                issues.append(f"第 {k-1} 和第 {k} 遍必留动作重叠 {overlap} 帧，单刀无法完整显示两遍")
            if p < prev["start"] or q < prev["hit"]:
                issues.append(f"第 {k} 遍时间倒序，核实原曲位置与指定顺序")
            joins.append(dict(pair=[k-1, k],
                              overlap_frames=overlap, overlap=[*common] if overlap else None,
                              next_hit_inside_previous=prev["start"] <= q < lo,
                              requested_fx_frames=a.fx))
        items.append(row)
    ordered_windows(items, joins, a.total, issues)
    result = dict(fps=str(a.fps), music_in_s=number(a.music_in), takes=items, joins=joins, review=issues)
    # --fx only tests capacity. A marked risk can intersect several takes
    # or just one of many essential gestures. It never implies a visual cut.
    for left, right in getattr(a, "block", ()) or ():
        begin, end = pos(left, a.fps), pos(right, a.fps)
        if begin >= end or (a.total is not None and end > a.total):
            raise ValueError("--block 需给序列内非空区间，起帧含，结束帧不含")
        conflicts = []
        for item in items:
            b = max(begin, item["start"])
            e = min(end, item["end_exclusive"])
            if b < e:
                hit = b <= item["hit"] < e
                conflicts.append(dict(take=item["take"], span=[b, e], frames=e-b, includes_hit=hit))
                suffix = "，含关键动作" if hit else ""
                issues.append(f"标出的遮挡区间 [{begin},{end}) 与第 {item['take']} 遍必留画面"
                              f"相交 [{b},{e}) 共 {e-b} 帧{suffix}。回看实际挡到哪只手或哪一步")
        result.setdefault("blocks", []).append(dict(span=[begin, end], conflicts=conflicts))
    return result


def main():
    p = argparse.ArgumentParser(description="连续音乐，常速录像。取预备至末个必留帧（含），输出半开区间。")
    p.add_argument("--fps", required=True, type=F, help="序列帧率")
    p.add_argument("--music-in", required=True, type=F, help="序列第 0 帧对应原曲秒数")
    p.add_argument("--take", required=True, nargs=4, action="append",
                   metavar=("OFFSET", "READY", "HIT", "LAST"),
                   help="每遍依次给现场偏移秒数或 ?、源片预备、关键动作帧（统一选发力或到位）、最后必留帧（含）。可重复")
    p.add_argument("--rate", action="append", default=[], help="例 2=50 指定第二遍源帧率，默认同序列")
    p.add_argument("--place", action="append", default=[], help="主动将指定遍的关键动作配到另一位置，例如 2=412")
    p.add_argument("--check", action="append", default=[], help="复核片段入点，例如 2=136@365，可重复")
    p.add_argument("--fx", type=int, default=0, help="按所有遍的顺序和序列边界检查空隙容量，默认 0")
    p.add_argument("--block", nargs=2, action="append", metavar=("START", "END"),
                   help="核对可能挡动作的序列区间，例如 --block 355 365，含头不含尾，可重复")
    p.add_argument("--total", type=int, help="序列长度，单位为帧")
    args = p.parse_args()
    try:
        print(json.dumps(build(args), ensure_ascii=False, indent=2))
    except (ValueError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
