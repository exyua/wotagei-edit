"""Plan two full-bleed still crops. No image I/O or third-party modules."""
import argparse
from fractions import Fraction as F
from math import ceil, floor


def union(boxes):
    l, t, r, b = zip(*boxes)
    return min(l), min(t), max(r), max(b)


def overlap(a, b):
    return all(a[i] < b[i + 2] and b[i] < a[i + 2] for i in (0, 1))


def plan(size, body, output, text=None, guards=(), pad=0, sar=1, behind=False, *, texts=(), behind_text=(), integer=False):
    """Source boxes are [left, top, right, bottom). All math uses pixel edges.

    pad is a display-pixel margin at source height. sar is pixel width/height.
    Returned windows use source coordinates. Spare bands use output pixels.
    integer requires whole source pixels for size, origin and suggested shifts.
    """
    w, h = size
    ow, oh = output
    sar = F(sar)
    guards = tuple(guards)
    captions = ((text,) if text is not None else ()) + tuple(texts)
    individual = frozenset(behind_text)
    if behind and individual:
        raise ValueError("整组放到人后用 --behind，只放部分请单用 --behind-text")
    if any(type(i) is not int or not 1 <= i <= len(captions) for i in individual):
        raise ValueError("--behind-text 编号须对应已输入的 --text，从 1 起")
    boxes = (body,) + guards
    if min(w, h, ow, oh, sar) <= 0 or pad < 0:
        raise ValueError("尺寸和像素宽高比须为正，余量不能为负")
    for q in boxes + captions:
        if len(q) != 4 or q[0] >= q[2] or q[1] >= q[3]:
            raise ValueError("框须按左,上,右,下给出，且宽高为正")
    # The display ratio equals source width / height times pixel aspect ratio.
    ratio = F(ow, oh) / sar
    if integer:
        unit_w, unit_h = ratio.numerator, ratio.denominator
        n = min(w // unit_w, h // unit_h)
        if not n:
            return dict(output=output, crop=None, action=None, status="无法整像素裁切",
                        issues=["所需最小整数源裁幅为 {}×{}，请换用等比缩放或留边".format(unit_w, unit_h)])
        cw, ch = F(n * unit_w), F(n * unit_h)
    else:
        cw = min(F(w), h * ratio)
        ch = cw / ratio
    sx, sy = ow / cw, oh / ch
    l, t, r, b = hard = union(boxes)

    def windows(box, p):
        x, y, u, v = box
        a, c = max(0, u + p / sar - cw), min(w - cw, x - p / sar)
        d, e = max(0, v + p - ch), min(h - ch, y - p)
        if integer:
            a, c, d, e = ceil(a), floor(c), ceil(d), floor(e)
        if a <= c and d <= e:
            return (F(a), F(c)), (F(d), F(e))

    free = windows(hard, 0)
    result = dict(output=output, crop=(cw, ch), action=free, issues=[])
    issues = result["issues"]
    if not free:
        if l < 0 or t < 0 or r > w or b > h:
            issues.append("动作或保护区越出原图，先核对坐标和原片")
        if r - l > cw:
            issues.append("动作横向跨度超出裁幅")
        if b - t > ch:
            issues.append("动作纵向跨度超出裁幅")
        return dict(result, status="必须换帧")

    allowed = windows(hard, pad)
    if not allowed:
        issues.append("动作可保留，但要求的边距放不下。以下为无边距复核")
        allowed = free
    if captions:
        joint = windows(union((hard,) + captions), pad)
        if not joint:
            issues.append("连同全部字框和边距无法完整入画" if len(captions)>1 else "连同字框和边距无法完整入画")
        for idx, title in enumerate(captions, 1):
            label = "标题{} ".format(idx) if len(captions) > 1 else ""
            if overlap(body, title):
                if behind or idx in individual:
                    # A bounding box may contain empty space. A mask must be inspected.
                    area = F(1)
                    for i in (0, 1):
                        area *= F(min(body[i+2], title[i+2]) - max(body[i], title[i]),
                                  title[i+2] - title[i])
                    if len(captions) == 1:
                        result["body_intersection"] = area
                    else:
                        result.setdefault("intersections", {})[idx] = area
                else:
                    issues.append(label + "字框与人物相交，请移字或核实人前字后")
            if any(overlap(q, title) for q in guards):
                issues.append(label + "字框压到保护区，请移字或拆分")
            for j, other in enumerate(captions[:idx-1], 1):
                if overlap(title, other):
                    issues.append("标题{} 与标题{} 相交，请核对间距".format(j,idx))
        if not issues:
            allowed = joint
        elif len(captions) > 1:
            issues.append("以下只保动作和保护区。请分组移动标题，再同时复核全部字框。")

    # Choose inside the feasible window, never assume a centered source crop.
    (x0, x1), (y0, y1) = allowed
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    if integer:
        x, y = F(floor(x)), F(floor(y))
    if len(captions) == 1 and issues and windows(hard, pad):
        text = captions[0]
        # Try the widest empty strip on each side of the protected union.
        # Keep title size. Prefer the smallest translation in display space.
        dx, dy = pad / sar, pad
        if integer:
            dx, dy = ceil(dx), ceil(dy)
        tw, th = text[2] - text[0], text[3] - text[1]
        options = []
        for side, i, j, a, c, u, v in (
            ("左", x0, y, x0, y, l, y + ch),
            ("右", x1, y, r, y, x1 + cw, y + ch),
            ("上", x, y0, x, y0, x + cw, t),
            ("下", x, y1, x, b, x + cw, y1 + ch),
        ):
            if u - a >= tw + 2 * dx and v - c >= th + 2 * dy:
                tx = min(max(a + dx, text[0]), u - dx - tw)
                ty = min(max(c + dy, text[1]), v - dy - th)
                move = abs(tx - text[0]) * sar + abs(ty - text[1])
                options.append((move, side, i, j, (tx, ty, tx + tw, ty + th)))
        if options:
            _, result["side"], x, y, result["moved"] = min(options)
        else:
            issues.append("四侧直条均放不下原字号，请试分行或重新选位")
    bands = ((l - x) * sx, (t - y) * sy, (x + cw - r) * sx, (y + ch - b) * sy)
    if min(bands) == 0:
        result["edge"] = True
    return dict(result, status="需重排" if issues else "可行", allowed=allowed,
                origin=(x, y), bands=bands)


def numbers(items):
    return ", ".join(str(i) for i in items)


def combined_margins(p, captions):
    """Smallest distance to each edge including action and all placed text."""
    if not p.get("action") or not captions:
        return None
    if "moved" in p:
        captions = (p["moved"],)
    elif p["issues"]:
        return None
    x, y = p["origin"]
    cw, ch = p["crop"]
    ow, oh = p["output"]
    l, t, r, b = union(captions)
    title = ((l - x) * ow / cw, (t - y) * oh / ch,
             (x + cw - r) * ow / cw, (y + ch - b) * oh / ch)
    return tuple(min(a, b) for a, b in zip(p["bands"], title))


def margin_text(v):
    # Keep the printed value consistent with the exact comparison below.
    label = "{:.2f}".format(float(v))
    if 0 < v < 1 and label in ("0.00", "1.00"):
        return "<0.01" if label == "0.00" else "<1"
    return label


def describe(p, captions=(), integer=False):
    ratio = F(*p["output"])
    mode = "整像素" if integer else "等比"
    print("{}:{}  {}×{}  {}  {}取景宽高（源像素）{}".format(
        ratio.numerator, ratio.denominator, *p["output"], p["status"], mode,
        numbers(p["crop"]) if p["crop"] else "无"))
    for reason in p["issues"]:
        print(" ", reason)
    if not p["action"]:
        return
    def show(label, limits):
        print("  {}  X [{}]  Y [{}]".format(label, *map(numbers, limits)))
    show("保动作，裁框左上角可选", p["action"])
    if p["allowed"] != p["action"]:
        show("附加条件后可选", p["allowed"])
    print("  试取左上角（源像素）", numbers(p["origin"]))
    if "moved" in p:
        print("  试将原字号移到{}侧（源坐标）{}".format(p["side"], numbers(p["moved"])))
    for idx, area in p.get("intersections", {}).items():
        print("  标题{} 与主体矩形相交 {:.1%}，请核对关键笔画".format(idx, float(area)))
    if "body_intersection" in p:
        print("  原字框与主体矩形相交 {:.1%}，请开关人物蒙版核对关键笔画".format(
            float(p["body_intersection"])))
    print("  动作框外左/上/右/下（成图像素，向下取整）",
          numbers(int(v) for v in p["bands"]))
    if p.get("edge"):
        print("  保护内容贴边，请放大核对棒尖、亮弧或鞋底")
    bands = combined_margins(p, captions)
    if bands is not None:
        kind = "试移字后" if "moved" in p else "当前排版"
        print("  {}含字左/上/右/下（成图像素，约）".format(kind),
              ", ".join(margin_text(v) for v in bands))
        sides = "、".join(s for s, v in zip("左上右下", bands) if v < 1)
        if sides:
            print("  含字后{}侧不足 1 个成图像素，请留边或移字后复查缩图".format(sides))
    elif captions:
        print("  字位待调整，以上动作余量不含字框")
    if not integer and any(F(v).denominator != 1 for v in p["crop"] + p["origin"]):
        print("  软件只收整数源像素时加 --integer 重算宽高和起点")


def center_windows(size, crop, integer=False):
    """All nearest central crops as [left,top,right,bottom) in source pixels."""
    def starts(length, step):
        d = F(length - step) / 2
        if integer:
            return tuple(sorted({floor(d), ceil(d)}))
        return (d,)
    w, h = size
    cw, ch = crop
    return tuple((x, y, x + cw, y + ch)
                 for x in starts(w, cw) for y in starts(h, ch))


def center_check(size, p, body, guards=(), captions=(), pad=0, sar=1, integer=False):
    """Compare fixed, unmodified layouts. Do not apply the automatic shifts in p."""
    if not p["crop"]:
        return ()
    labels = [("主体", body)]
    for label, boxes in (("保护区", guards), ("字框", captions)):
        labels.extend((label + str(i), box) for i, box in enumerate(boxes, 1))
    windows = center_windows(size, p["crop"], integer)
    print("  原位居中核对（不移字、不移人，源像素）")
    if len(windows) > 1:
        print("    整像素居中有两种舍入方向，逐一核对")
    for win in windows:
        x, y, r, b = win
        print("    [{}]".format(numbers(win)))
        failed = False
        for name, box in labels:
            l, t, u, v = box
            if not overlap(box, win):
                print("      {} 完全在裁框外".format(name))
                failed = True
                continue
            margins = (l - x, t - y, r - u, b - v)
            lost = ["{}少{}".format(side, -m) for side, m in zip("左上右下", margins) if m < 0]
            if lost:
                print("      {} 部分被切，{}".format(name, "、".join(lost)))
                failed = True
            elif pad and min(margins[0] * sar, margins[1], margins[2] * sar, margins[3]) < pad:
                print("      {} 已入画，未留足边距".format(name))
                failed = True
        if not failed:
            print("      原框和指定边距都在画内，重叠与可读性另查")
    return windows


def shared_center(windows):
    """Intersection, including both rounding choices on odd-sized sources."""
    left, top, right, bottom = zip(*windows)
    x, y, r, b = max(left), max(top), min(right), min(bottom)
    return (x, y, r, b) if x < r and y < b else None


def main():
    ap = argparse.ArgumentParser(description="技单双封面。所有框均用原图左,上,右,下，右下边界不含。")
    def box(value):
        return tuple(int(v) for v in value.split(","))
    ap.add_argument("size", help="已校正方向的源尺寸，如 3840x2160")
    ap.add_argument("body", type=box, help="主体框，可直接圈入双棒与脚")
    ap.add_argument("--text", type=box, action="append", default=[], help="可移动的字框，可重复，所有组同时核对")
    ap.add_argument("--guard", type=box, action="append", default=[], help="禁遮挡区，可重复")
    layers = ap.add_mutually_exclusive_group()
    layers.add_argument("--behind", action="store_true", help="允许人物挡住全部字组，保护区仍需避开")
    layers.add_argument("--behind-text", metavar="N", type=int, action="append", default=[],
                        help="仅允许第 N 个 --text 与人物相交，编号从 1 起，可重复。保护区仍需避开")
    ap.add_argument("--pad", type=int, default=0, help="按原图等高显示像素计的四边余量")
    ap.add_argument("--sar", default="1:1", help="源像素宽高比，如 4:3")
    ap.add_argument("--integer", action="store_true", help="裁框宽高和起点只用整数源像素，严格保持显示比例")
    ap.add_argument("--center-check", action="store_true", help="另查居中直接裁切时哪些原框缺失，以及两幅共同可见范围")
    a = ap.parse_args()
    try:
        size = tuple(int(n) for n in a.size.lower().replace("×", "x").split("x"))
        sar = F(a.sar.replace(":", "/"))
        pair = []
        for output in ((1920, 1080), (1440, 1080)):
            p = plan(size, a.body, output, None, a.guard, a.pad, sar, a.behind,
                     texts=a.text, behind_text=a.behind_text, integer=a.integer)
            describe(p, a.text, a.integer)
            if a.center_check:
                pair.append(center_check(size, p, a.body, a.guard, a.text, a.pad, sar, a.integer))
        if pair and all(pair):
            common = shared_center(pair[0] + pair[1])
            print("两幅原位居中共同可见（未扣边距，源像素，右下不含）",
                  numbers(common) if common else "无")
    except (ValueError, ZeroDivisionError) as e:
        ap.error(str(e))


if __name__ == "__main__":
    main()
