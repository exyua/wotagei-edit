"""Check static composition and optional measured crop positions at one scale.

All marks use one oriented square-pixel source. With --panel, 100 percent is
the smallest uniform scale filling that destination rectangle. Below 100 any
shorter scaled axis is padded. This never moves a keyframe or detects motion.
Alternatively, --visible-at compares marks with measured changing rectangular
boundaries in the same coordinate space, one panel at a time.
"""
import argparse
import json
import re
from fractions import Fraction as F
from math import ceil, floor


def interval(extent, a, b, scale, target=None):
    # x' = scale*x - d + shift. Either fill this axis or show all of it.
    target = extent if target is None else target
    d = (scale*extent - target) / 2
    return max(-abs(d), d - scale*a), min(abs(d), target + d - scale*b)


def union(rects):
    left, top, right, bottom = zip(*rects)
    return min(left), min(top), max(right), max(bottom)


def nearest(limits, integer=False):
    result = []
    for lo, hi in limits:
        if integer:
            lo, hi = F(ceil(lo)), F(floor(hi))
        if lo > hi:
            return None
        result.append(max(lo, min(hi, F(0))))
    return result


def balanced_position(size, dest, scale, box, limits, picture=None):
    """Keep the declared outermost marks as far from both edges as possible.

    At fixed scale, margins along each axis have a constant sum. The smaller
    one is maximized when they are equal, or as close as the crop permits.
    Results concern the marked boxes only. A missing source edge stays missing.
    """
    ideal = [scale*(n-box[i]-box[i+2])/2 for i, n in enumerate(size)]

    def placement(integer):
        shift, room, borders = [], [F(0)]*4, [F(0)]*4
        for i, (lo, hi) in enumerate(limits):
            if integer:
                lo, hi = F(ceil(lo)), F(floor(hi))
            if lo > hi:
                return None
            t = max(lo, min(hi, ideal[i]))
            if integer:
                t = F(min((floor(t), ceil(t)), key=lambda v: (abs(v-t), abs(v))))
            shift.append(t)
            origin = t - (scale*size[i]-dest[i])/2
            room[i] = origin + scale*box[i]
            room[i+2] = dest[i] - origin - scale*box[i+2]
            borders[i] = max(F(0), origin)
            borders[i+2] = max(F(0), dest[i] - origin - scale*size[i])
        actual = [gap-matte for gap, matte in zip(room, borders)]
        if picture is not None:
            # The optical action stops at the inside of an encoded matte.
            # This remains a cap on usable room even after zooming out.
            for i in range(2):
                actual[i] = min(actual[i], scale*(box[i]-picture[i]))
                actual[i+2] = min(actual[i+2], scale*(picture[i+2]-box[i+2]))
        return dict(shift_xy_px=list(map(int if integer else str, shift)),
                    clearance_ltrb_px=list(map(str, room)),
                    picture_clearance_ltrb_px=list(map(str, actual)),
                    min_picture_clearance_px=str(min(actual)),
                    min_clearance_px=str(min(room)), borders_ltrb_px=list(map(str, borders)))

    return dict(exact=placement(False), integer=placement(True))


def picture_edges(size, boxes, picture):
    """Compare each drawn area with the declared active image, not the encoded canvas."""
    l,t,r,b=picture
    if not (0 <= l < r <= size[0] and 0 <= t < b <= size[1]):
        raise ValueError("--picture 应为源图内有效画面左上右下坐标，右下边界不含")
    touches, losses = [], []
    for fr, (x,y,u,v) in sorted(boxes.items()):
        gap = dict(left=x-l,top=y-t,right=r-u,bottom=b-v)
        for out, sides in ((touches,[k for k,n in gap.items() if n==0]),
                           (losses,[k for k,n in gap.items() if n<0])):
            if sides:
                out.append(dict(frame=fr, edges=sides))
    return dict(active_ltrb_px=list(picture), contacts=touches, outside=losses)


def inspect(size, marks, percent, panel=None, picture=None):
    """All marks are (relative_frame, left, top, right, bottom), half-open."""
    w, h = size
    ow, oh = dest = size if panel is None else panel
    if min(w, h, ow, oh) <= 0:
        raise ValueError("源和目标宽高须为正")
    base = max(F(ow,w), F(oh,h))
    zoom = F(percent) / 100
    if zoom <= 0 or (panel is None and zoom < 1):
        raise ValueError("同幅放大请给 100 或更大的百分数。指定 --panel 后可用小于 100 的正数留边")
    s = base*zoom
    at = {}
    for f, left, top, right, bottom in marks:
        if f < 0 or not (0 <= left < right <= w and 0 <= top < bottom <= h):
            raise ValueError(f"核对 F{f} 的帧号与左、上、右、下。保护框必须完整落在原画幅内")
        at.setdefault(f, []).append((left, top, right, bottom))
    if not at:
        raise ValueError("至少标出一个要保留的画面区域")
    boxes = {f: union(a) for f, a in at.items()}

    def bounds(q):
        return [interval(w, q[0], q[2], s, ow), interval(h, q[1], q[3], s, oh)]

    combined = union(boxes.values())
    span_x, span_y = combined[2]-combined[0], combined[3]-combined[1]
    maximum = min(F(ow, span_x), F(oh, span_y)) / base
    extents = bounds(combined)
    center_bad, alone_bad = [], []
    for frame, box in sorted(boxes.items()):
        limits = bounds(box)
        if any(a > 0 or b < 0 for a, b in limits):
            center_bad.append(frame)
        if any(a > b for a, b in limits):
            alone_bad.append(frame)
    exact = nearest(extents)
    status = ("cannot_fit_frame" if alone_bad else
              "no_common_position" if exact is None else
              "shift" if center_bad else "center")
    # Intervals are exact fractions. Never round a shift out of its interval.
    result = dict(status=status, size_px=size, scale_percent=str(zoom*100),
                  protected_ltrb=combined,
                  source_edge=any(a == b for a,b in zip(combined,(0,0,w,h))),
                  source_edge_sides=[k for k,a,b in zip(("left","top","right","bottom"),combined,(0,0,w,h)) if a==b],
                  action_completeness="not_checked",
                  edge_frames={k: sorted(f for f, b in boxes.items() if b[i] == combined[i])
                               for i,k in enumerate(("left","top","right","bottom"))},
                  max_static_percent=str(100*maximum),
                  max_static_percent_floor_2dp=floor(10000*maximum)/100,
                  clipped_if_centered=center_bad, cannot_fit_at_any_position=alone_bad,
                  feasible_shift_xy_px=None, nearest_shift_xy_px=None, integer_shift_xy_px=None,
                  convention="当前满幅图以中心等比放大后，画面向右、向下为正。只核对标注的帧与框。")
    if panel is not None:
        result.update(panel_px=panel, fill_ratio=str(base), applied_ratio=str(s),
                      can_fill_at_100=maximum >= 1, needs_borders=zoom < 1,
                      convention="先等比铺满这一格，算作 100%。再围绕中心变倍并按格内像素右移、下移。只核对标注的帧与框。")
    if picture is not None:
        result["picture"] = picture_edges(size, boxes, picture)
        result["picture"]["review_frames"] = sorted({row["frame"] for k in ("contacts","outside")
                                                   for row in result["picture"][k]})
        result["convention"] += "倍率与 status 仍按整个源图计算。另查 picture 中的有效画面边界，超出或贴边时回看未遮幅原片。"
    if exact is not None:
        result["feasible_shift_xy_px"] = [[str(a), str(b)] for a,b in extents]
        result["nearest_shift_xy_px"] = [str(v) for v in exact]
        integers = nearest(extents, integer=True)
        if integers is not None:
            result["integer_shift_xy_px"] = [int(v) for v in integers]
        margins = []
        borders = [F(0)]*4
        for i,n in enumerate(dest):
            origin = exact[i] - (s*size[i]-n)/2
            margins.extend((origin+s*combined[i], n-origin-s*combined[i+2]))
            borders[i] = max(F(0),origin)
            borders[i+2] = max(F(0),n-origin-s*size[i])
        result["touches_edge"] = min(margins) == 0
        result["balanced_position"] = balanced_position(size, dest, s, combined, extents, picture)
        if panel is not None:
            result["borders_ltrb_px"] = list(map(str,borders))
    return result


def coverage_gaps(frames, start, end):
    """Compact list of missing indices in [start, end). No interpolation."""
    gaps = []
    cursor = start
    for fr in sorted(frames):
        if fr > cursor:
            gaps.append([cursor, fr])
        cursor = fr + 1
    if cursor < end:
        gaps.append([cursor, end])
    return gaps


def review_origins(size, marks, percent, origins, panel=None, picture=None):
    """Test measured top-left source coordinates at fixed scale. Validate marks with inspect first."""
    ow, oh = size if panel is None else panel
    applied = max(F(ow, size[0]), F(oh, size[1])) * F(percent) / 100
    cw, ch = F(ow)/applied, F(oh)/applied
    crops = {}
    for fr, left, top in origins:
        if not re.fullmatch(r"[0-9]+", str(fr)):
            raise ValueError("--crop-at 帧号须为非负整数")
        fr = int(fr)
        if fr in crops:
            raise ValueError(f"F{fr} 重复给出了取景位置")
        if not all(re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+|/[0-9]+)?", str(v)) for v in (left, top)):
            raise ValueError("--crop-at 左上角请用整数、小数或分数")
        x, y = F(left), F(top)
        crops[fr] = (x, y, x+cw, y+ch)
    if not crops:
        raise ValueError("请提供取景位置")
    at = {}
    for f, *box in marks:
        at.setdefault(f, []).append(box)
    both = sorted(at.keys() & crops.keys())
    all_f = at.keys() | crops.keys()
    start, end = min(all_f), max(all_f)+1
    def edge_list(inner, outer, contact=False):
        return [side for side, distance in zip(('left','top','right','bottom'),
                (inner[0]-outer[0], inner[1]-outer[1], outer[2]-inner[2], outer[3]-inner[3]))
                if (distance == 0 if contact else distance < 0)]
    losses, extra, contacts = [], [], []
    for fr in sorted(crops):
        rect = crops[fr]
        over = edge_list(rect, (0, 0, *size))
        if over:
            extra.append(dict(frame=fr, edges=over))
        if fr in at:
            envelope = union(at[fr])
            edges = edge_list(envelope, rect)
            if edges:
                losses.append(dict(frame=fr, edges=edges))
            touching = edge_list(envelope, rect, contact=True)
            if touching:
                contacts.append(dict(frame=fr, edges=touching))
    gaps = coverage_gaps(both, start, end)
    status = ('no_comparison' if not both else 'clipped' if losses else
              'partial' if gaps else 'fits_marked_boxes')
    if picture is not None:
        edge_check=picture_edges(size,{fr:union(at[fr]) for fr in both},picture)
        if edge_check['outside']:
            status='outside_active_picture'
    return dict(status=status, window_wh_source_px=[str(cw), str(ch)], frame_span=[start, end],
                checked_frames=both, first_loss=losses[0] if losses else None,
                losses=losses, edge_contacts=contacts, outside_source=extra,
                missing_marks=coverage_gaps(at, start, end),
                missing_origins=coverage_gaps(crops, start, end),
                unchecked_ranges=gaps,
                note="只核有框又有取景位置的帧。edge_contacts 表示该帧合并框恰好贴边。区间右端不含。未推算中间位置或判断镜头动势。")


def measured_windows(size, marks, windows):
    """Test every box separately. Never fill missing frames by interpolation."""
    w, h = size
    if min(w, h) <= 0 or not marks or not windows:
        raise ValueError("请提供有效画幅、动作框和逐帧可见范围")
    def checked(row):
        f, l, t, r, b = row
        if f < 0 or not (0 <= l < r <= w and 0 <= t < b <= h):
            raise ValueError(f"核对 F{f} 的范围，左右和上下须有间距且都在画幅内")
        return f, (l, t, r, b)

    visible, at = {}, {}
    for row in windows:
        f, box = checked(row)
        if f in visible:
            raise ValueError(f"F{f} 有多个可见框。请分左右格或上下格分别运行")
        visible[f] = box
    for i, row in enumerate(marks, 1):
        f, box = checked(row)
        at.setdefault(f, []).append((i, box))
    both = sorted(visible.keys() & at.keys())
    frames = visible.keys() | at.keys()
    start, end = min(frames), max(frames) + 1
    gaps = coverage_gaps(both, start, end)
    flags, worst = [], None
    for f in both:
        left, top, right, bottom = visible[f]
        for i, (l, t, r, b) in at[f]:
            room = (l-left, t-top, right-r, bottom-b)
            item = dict(frame=f, keep_index=i, clearance_ltrb_px=room)
            if worst is None or min(room) < min(worst["clearance_ltrb_px"]):
                worst = item
            if min(room) <= 0:
                flags.append(dict(**item, kind="outside" if min(room) < 0 else "contact"))
    state = ("no_comparison" if not both else
             "outside" if min(worst["clearance_ltrb_px"]) < 0 else
             "partial" if gaps else "contact" if flags else "inside_marked")
    return dict(status=state, frame_span=[start,end], checked_frames=both,
                unchecked_ranges=gaps, missing_marks=coverage_gaps(at,start,end),
                missing_windows=coverage_gaps(visible,start,end), worst=worst, review=flags,
                note="仅比较同帧同坐标的框。keep_index 按输入顺序从 1 起。左上右下余量为负表示越界，"
                     "零为贴边。仅查首末标记之间，漏标人物、非矩形遮挡与真实动作须另看成片。")


def main():
    p = argparse.ArgumentParser(description="试算取景，或逐帧检查变化的遮幅和分屏边界。")
    p.add_argument("size", help="已校正方向并铺满画幅的尺寸，如 1920x1080")
    p.add_argument("--panel", help="可选，单格净尺寸（不含字条）如 1080x900。源与目标须方形像素")
    p.add_argument("--picture", nargs=4, type=int, metavar=("L","T","R","B"),
                   help="源图含固定黑边时，另标有效画面边界，右下不含。保持全图坐标，不自动裁边")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scale", help="等比铺满为 100，例 108 或 105.5。给了 --panel 可缩小留边")
    mode.add_argument("--visible-at", nargs=5, type=int, action="append",
                      metavar=("F","L","T","R","B"),
                      help="逐帧量单格可见范围，和 --keep 同坐标，右下不含。每帧最多一格，可重复给不同帧")
    p.add_argument("--keep", nargs=5, type=int, action="append", required=True,
                   metavar=("F", "L", "T", "R", "B"),
                   help="从 0 起的帧号和保护框左、上、右、下，右下边界不含。可重复，倍率模式同帧合并，--visible-at 逐框检查")
    p.add_argument("--crop-at", nargs=3, action="append", metavar=("F", "X", "Y"),
                   help="可选，固定倍率下每帧取景左上角在源上的坐标，可多次指定，不是 PR 位置值")
    a = p.parse_args()
    try:
        if a.scale is not None and not re.fullmatch(r"[0-9]+(?:\.[0-9]+|/[0-9]+)?", a.scale):
            raise ValueError("倍率请写百分数，如 108、105.5 或 320/3")
        def dimensions(raw):
            if not re.fullmatch(r"[0-9]+[xX×][0-9]+", raw):
                raise ValueError("尺寸请写成宽x高，如 1920x1080")
            return tuple(map(int,re.split(r"[xX×]",raw)))
        size = dimensions(a.size)
        if a.visible_at:
            if a.panel or a.picture or a.crop_at:
                p.error("--visible-at 直接比较实测范围，不能混用 --panel、--picture 或 --crop-at")
            print(json.dumps(measured_windows(size, a.keep, a.visible_at), ensure_ascii=False, indent=2))
            return
        panel = dimensions(a.panel) if a.panel is not None else None
        result = inspect(size, a.keep, a.scale, panel, a.picture)
        if a.crop_at:
            result["moving_window"] = review_origins(size, a.keep, a.scale, a.crop_at, panel, a.picture)
    except (ValueError, ZeroDivisionError, OverflowError) as e:
        p.error(str(e))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
