"""复核一处交接。只读人工标注，不读取媒体或改工程。"""
import argparse
import json


def visible_runs(start, stop, masks):
    """从半开时段扣去乱序、重叠或超出时段的遮挡。"""
    for a, b in sorted(masks):
        if a >= stop:
            break
        if start < a:
            yield [start, a]
        start = max(start, b)
    if start < stop:
        yield [start, stop]


def review(args):
    last, ready, hit = args.action
    if ready > hit:
        raise ValueError("B 预备不能晚于首击")
    if args.cut is not None and args.source == "continuous":
        raise ValueError("continuous 指同一镜不断，--cut 仅用于独立录次 takes")
    if not args.title and (args.hide or args.min_read is not None or args.require_full):
        raise ValueError("--hide、--min-read 和 --require-full 需要 --title")
    if "heard" in args.require_full and args.heard is None:
        raise ValueError("要检查起音时能否读全，需要给复听确认的 --heard 帧号")
    if args.min_read == 0:
        raise ValueError("--min-read 须大于零")
    if any(a >= b for a, b in args.cover + args.hide):
        raise ValueError("遮挡区间须满足起点 < 终点，终点不含")

    issues, notes = [], []
    lo = last + 1
    bounds = [lo, ready] if lo <= ready else None
    if args.source == "continuous":
        notes.append("保留同镜实拍，换技无需换镜。")
    elif not bounds:
        issues.append("独立录次单刀无解。另选录次或乐句，保留两边动作。")
    else:
        notes.append(f"仅按动作可试 F{lo} 至 F{ready} 切入 B。另核支撑脚、手路、方向和素材余量。")
        if args.cut is not None:
            if args.cut < lo:
                issues.append(f"切早 {lo - args.cut} 帧，A 末手缺失。")
            if args.cut > ready:
                issues.append(f"切晚 {args.cut - ready} 帧，B 预备缺失。")
    for a, b in args.cover:
        if a < lo or b > ready:
            issues.append(f"动作遮挡 [{a},{b}) 超出交接空当。移开或撤掉遮挡。")

    events = dict(last=last, ready=ready, hit=hit)
    if args.cut is not None:
        events["cut"] = args.cut
    name, visibility = None, None
    if args.title:
        clear, first, full, end = args.title
        if not first <= full < end:
            raise ValueError("新名须满足 初现 ≤ 读全 < 失稳")
        events.update(clear=clear, first=first, full=full, exit=end)
        if clear > first:
            issues.append(f"同位新旧名重叠 {clear - first} 帧。先退净旧名或另排字位。")
        runs = list(visible_runs(full, end, args.hide))
        longest = max((b - a for a, b in runs), default=0)
        name = dict(runs=runs, longest=longest, minimum=args.min_read)
        def state(t):
            if t is None:
                return None
            if t < first:
                return "before_entry"
            if t >= end:
                return "after_hold"
            if any(a <= t < b for a, b in args.hide):
                return "hidden"
            return "entering" if t < full else "full"

        visibility = dict(hit=state(hit), heard=state(args.heard))
        for cue, label in (("hit", "首击"), ("heard", "起音")):
            if cue in args.require_full and visibility[cue] != "full":
                reason = dict(hidden="被遮挡", before_entry="还未出现", entering="还在进入",
                              after_hold="已离开稳定段")[visibility[cue]]
                issues.append(f"要求{label}时读全，但新名{reason}。")
        if "hidden" in visibility.values():
            notes.append("首击或起音所在帧被挡。若要在该帧读全，先移开遮挡，再核对最长连读。")
        if not runs:
            issues.append("整段全名被遮挡。换字位或时段。")
        elif args.min_read is not None and longest < args.min_read:
            issues.append(f"最长连读 {longest} 帧，少 {args.min_read - longest} 帧。提前停稳或移开遮挡。")
        if args.min_read is None:
            notes.append("未指定连读下限，原速小屏试读。")
        for event, label in [(first, "新名初现"), (full, "新名读全")]:
            if any(a <= event < b for a, b in args.hide):
                notes.append(f"{label} F{event} 被挡。若指定此刻报技，请改字位或时段。")
        if first < full and first <= hit < full:
            notes.append("B 首击时新名还在进入，核对是否分散注意。")
    delta = None
    if args.heard is None:
        notes.append("声音待核。")
    else:
        delta = {key: frame - args.heard for key, frame in events.items()}
        notes.append("差值为事件帧减声音所在帧。正为晚，同帧仍须复听。")
    return dict(source=args.source, events=events, heard=args.heard, minus_heard=delta,
                cut_bounds_inclusive=bounds if args.source == "takes" else None,
                clean_gap=[lo, ready] if lo < ready else None,
                shared=[ready, lo] if ready < lo else None,
                title=name, title_at=visibility, issues=issues, notes=notes)


def frame(s):
    if not s.isdecimal():
        raise argparse.ArgumentTypeError("请填非负整数")
    return int(s)


def main(argv=None):
    p = argparse.ArgumentParser(description="同一时间线从零计帧。区间左闭右开，切点两端均可试。")
    p.add_argument("--source", required=True, choices=["continuous", "takes"],
                   help="continuous 同镜连打，takes 两次独立录制")
    p.add_argument("--action", required=True, type=frame, nargs=3, metavar=("LAST", "READY", "HIT"),
                   help="A 最后必留帧、B 最早预备、B 首击")
    p.add_argument("--heard", type=frame, help="复听确认的声音所在帧，取 beats.py 的 sound_containing_frame")
    p.add_argument("--cut", type=frame, help="独立录次拟切入的 B 第一帧")
    p.add_argument("--title", type=frame, nargs=4, metavar=("CLEAR", "FIRST", "FULL", "EXIT"),
                   help="同位旧名退净、新名初现、全名稳住、开始失稳，均按未被遮挡的字层标记")
    p.add_argument("--min-read", type=frame, help="试读确定的最少连续帧数")
    p.add_argument("--require-full", choices=["hit", "heard"], action="append", default=[],
                   help="仅在用户要求此刻能读全名时启用。hit 首击，heard 起音所在帧，可重复")
    for flag, label in [("--cover", "交接处须避开动作的转场"), ("--hide", "遮住新名的时段")]:
        p.add_argument(flag, type=frame, nargs=2, action="append", default=[], metavar=("START", "END"),
                       help=label + "，可重复")
    try:
        result = review(p.parse_args(argv))
    except ValueError as exc:
        p.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
