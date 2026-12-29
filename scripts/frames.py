"""Timecode math and optional visual inspection of a CFR preview. Python 3.10+."""
import argparse
from fractions import Fraction
from io import BytesIO
import json
import math
from pathlib import Path
import re
import subprocess


def nearest(value):
    """Ties go to the later frame, so a constant half-frame offset stays constant."""
    return math.floor(value + Fraction(1, 2))


def frame(tc, rate):
    """Convert a non-drop or drop-frame timecode to a zero-based frame number."""
    found = re.fullmatch(r'(\d+):(\d\d):(\d\d)([:;])(\d{2,3})', tc)
    if not found:
        raise ValueError('时码格式为 HH:MM:SS:FF，丢帧时码末段前使用分号')
    h, m, s, sep, f = found.groups()
    nominal = round(rate)
    if len(f) > 2 and nominal < 100:
        raise ValueError('末段为两位帧号，不是毫秒')
    h, m, s, f = map(int, (h, m, s, f))
    if not (0 <= f < nominal and m < 60 and s < 60):
        raise ValueError('时码超出范围')
    raw = ((h * 60 + m) * 60 + s) * nominal + f
    if sep == ';':
        if rate not in (Fraction(30000, 1001), Fraction(60000, 1001)):
            raise ValueError('丢帧仅支持 30000/1001 或 60000/1001')
        skip = nominal // 15
        if m % 10 and s == 0 and f < skip:
            raise ValueError('无效的丢帧编号')
        raw -= skip * ((60 * h + m) - (60 * h + m) // 10)
    return raw


def timecode(index, rate, drop=False):
    """Format a nonnegative count of frames. Hours continue past midnight."""
    if not isinstance(index, int) or index < 0:
        raise ValueError('时码需要非负整数帧号')
    nominal = round(rate)
    if not 1 <= nominal <= 240 or rate not in (
            Fraction(nominal), Fraction(nominal * 1000, 1001)):
        raise ValueError('请填 1 至 240 的整数帧率或精确分数，如 24000/1001')
    if drop:
        if rate not in (Fraction(30000, 1001), Fraction(60000, 1001)):
            raise ValueError('丢帧仅支持 30000/1001 或 60000/1001')
        skip = nominal // 15
        # Every tenth minute is complete. Skip labels, never actual frames.
        tens, rem = divmod(index, 600 * nominal - 9 * skip)
        extra = max(0, rem - skip) // (60 * nominal - skip)
        index += (9 * tens + extra) * skip
    seconds, f = divmod(index, nominal)
    minutes, s = divmod(seconds, 60)
    h, m = divmod(minutes, 60)
    digits = max(2, len(str(nominal - 1)))
    sep = ';' if drop else ':'
    return f'{h:02d}:{m:02d}:{s:02d}{sep}{f:0{digits}d}'


def positions(start, key, end, total=None, every=False):
    left = max(0, start - 1)
    right = min(end, total - 1) if total is not None else end
    if every or right - left < 9:
        if right - left >= 36:
            raise ValueError('逐帧图最多 36 格（含前后各一帧），请分段检查')
        return list(range(left, right + 1))
    mid = (start + end) // 2
    # For a start cue, inspect the middle as well as both boundaries.
    keep = {left, start, key, mid, end-1, right}
    for x in (start+1, end-2, mid-1, mid+1, (start+mid)//2, (mid+end)//2):
        if len(keep) < 9 and left <= x <= right:
            keep.add(x)
    while len(keep) < 9:
        seq = sorted(keep)
        a, b = max(zip(seq, seq[1:]), key=lambda z: z[1]-z[0])
        keep.add((a+b)//2)
    return sorted(keep)


def sample_channels(image, ids, cols, rows, levels):
    """Measure the lossless tiles before labels or JPEG encoding. No OCR."""
    from PIL import ImageChops
    light, spread = levels
    w, h = image.width//cols, image.height//rows
    values = []
    for i, n in enumerate(ids):
        x, y = (i % cols)*w, (i//cols)*h
        r, g, b = image.crop((x,y,x+w,y+h)).split()
        hi = ImageChops.lighter(r,ImageChops.lighter(g,b))
        lo = ImageChops.darker(r,ImageChops.darker(g,b))
        delta = ImageChops.subtract(hi,lo)
        values.append(dict(frame=n, max_channel=hi.getextrema()[1],
                           max_spread=delta.getextrema()[1],
                           light_pixels=sum(hi.histogram()[light:]),
                           color_pixels=sum(delta.histogram()[spread:])))
    return dict(tile_wh=[w,h], pixels_per_tile=w*h, light_at_least=light,
                spread_at_least=spread, samples=values,
                scope='RGB8 preview before labels. Thresholds on max(R,G,B) and max-min. '
                      'Alpha on dark preview backing. Not a text, black-frame or grade verdict.')


def read_timing(log, fps):
    rates = re.findall(r'showinfo[^\n]*config in[^\n]*?frame_rate:\s*(\d+)/(\d+)', log)
    for num, den in rates:
        if int(num) and int(den) and abs(Fraction(int(num), int(den)) - fps) > Fraction(1, 1000):
            raise ValueError(f'视频报告 {num}/{den} fps，和指定的 {fps} 不符。先核实对应的序列版本')
    bases = set(re.findall(r'showinfo[^\n]*config in[^\n]*?time_base:\s*(\d+)/(\d+)', log))
    if len(bases) != 1:
        raise ValueError('无法确定唯一的视频时间基准，请检查 FFmpeg 输出和源片')
    num, den = map(int, bases.pop())
    if num <= 0 or den <= 0:
        raise ValueError('视频时间基准无效')
    ticks = Fraction(num, den) * fps
    pts = re.findall(r'showinfo[^\n]*?\bn:\s*\d+\s+pts:\s*(\S+)', log)
    return ticks, pts


def check_timing(ticks, pts, prefix, ids):
    if any(not re.fullmatch(r'-?\d+', t) for t in pts):
        raise ValueError('缺少有效的画面时间戳')
    # Compare against the first decoded picture, even when sampling far into
    # the file. pts_time in text logs can be rounded for long durations.
    pts_frames = [(int(t)-int(pts[0])) * ticks for t in pts[prefix:]]
    for t, i in zip(pts_frames, ids):
        err = t - i
        if abs(err) > Fraction(3, 4) or abs(err - (pts_frames[0] - ids[0])) > Fraction(3, 4):
            raise ValueError(f'所选画面间隔与帧率不符，第 {i} 帧按文件首幅时间戳约为 '
                             f'{float(t):.3f} 帧。检查前段缺帧、可变帧率或时间戳')


def contact(p, start, key, end, total, measures=None):
    ids = positions(start, key, end, total, p.every)
    cols = min(6, math.ceil(math.sqrt(len(ids))))
    rows = (len(ids) + cols - 1) // cols
    display = 'scale=420:-2,setsar=1,format=rgba'
    if p.detail:
        x, y, right, bottom = p.detail
        w, h = right - x, bottom - y
        if min(x, y) < 0 or min(w, h) < 1:
            raise ValueError('局部框按左、上、右、下输入，右下不含。坐标非负，宽高为正')
        if max(right, bottom) > 2**31-1 or max(w, h) > 4096 or w*h*cols*rows > 16_777_216:
            raise ValueError('局部过大，请缩小选区或分段取图')
        # Convert the whole frame before cutting. A subsampled chroma grid
        # can otherwise round a requested odd left or top down to even.
        display = f'format=rgba,crop={w}:{h}:{x}:{y}:exact=1,setsar=1'
    # Keep the first PTS for timing checks, never show an extra tile.
    # Read the input rate before setpts, which can turn it into 1/0 on FFmpeg 7.
    prefix = int(ids[0] != 0)
    probe = ([0] if prefix else []) + ids
    expr = '+'.join(f'eq(n,{i})' for i in probe)
    vf = (f"trim=end_frame={ids[-1]+1},select='{expr}',showinfo=checksum=0,"
          f"trim=start_frame={prefix},setpts=PTS-STARTPTS,"
          f"{display},tile={cols}x{rows}:nb_frames={len(ids)}:color=black,"
          "split[base][top];[base]format=rgb24,lutrgb=r=12:g=20:b=30[bg];"
          "[bg][top]overlay=alpha=straight:format=rgb:shortest=1")
    png = p.sheet is None or p.sheet.suffix.lower() == '.png'
    # Hold one sheet in memory. Do not publish partially decoded or mistimed frames.
    cmd = [p.ffmpeg, '-nostdin', '-hide_banner', '-nostats', '-loglevel', 'info',
           '-i', str(p.video.resolve()), '-map', '0:V:0', '-an', '-sn', '-vf', vf,
           '-frames:v', '1', '-c:v', 'png' if png or p.labels or measures is not None else 'mjpeg',
           '-q:v', '2', '-f', 'image2pipe', 'pipe:1']
    r = subprocess.run(cmd, capture_output=True)
    log = r.stderr.decode('utf-8', 'replace')
    if r.returncode:
        raise ValueError('FFmpeg 未能取帧\n' + '\n'.join(log.splitlines()[-6:]))
    ticks, pts = read_timing(log, p.fps)
    if len(pts) != len(probe):
        if total is None and len(pts) == len(probe)-1 and ids[-1] == end and ids[-2] == end-1:
            return contact(p, start, key, end, end, measures)
        raise ValueError(f'需要 {len(ids)} 帧，实际识别 {max(0,len(pts)-prefix)} 帧。请核对总帧数、素材和 FFmpeg 版本')
    if not r.stdout:
        raise ValueError('没有生成检查画面')
    if p.detail:
        # crop moves an out-of-bounds rectangle into view. Reject that
        # silent relocation, including when only the right edge is outside.
        sizes = re.findall(r'showinfo[^\n]*?\bn:\s*\d+[^\n]*?\bs:(\d+)x(\d+)\b', log)
        if len(sizes) != len(pts) or len(set(sizes)) != 1:
            raise ValueError('无法确认统一的解码尺寸，局部图未输出')
        sw, sh = map(int, sizes[0])
        if right > sw or bottom > sh:
            raise ValueError(f'局部框超出解码画面 {sw}×{sh}，右下边最多填 {sw} {sh}')
    check_timing(ticks, pts, prefix, ids)
    return save_sheet(p, ids, start, key, end, cols, rows, png, r.stdout, measures)


def save_sheet(p, ids, start, key, end, cols, rows, png, data, measures=None):
    if p.labels or measures is not None:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as e:
            raise ValueError('--labels 与 --measure-rgb 需要 Pillow 10.1 或更新版本') from e
        src = Image.open(BytesIO(data)).convert('RGB')
        if measures is not None:
            measures.update(sample_channels(src, ids, cols, rows, p.measure_rgb))
            measures['native_detail'] = bool(p.detail)
        if p.sheet is None:
            return ids
    if p.labels:
        w, h = src.width//cols, src.height//rows
        font = ImageFont.load_default(size=16)
        cell = max(w, math.ceil(font.getlength(f'{ids[-1]:04d}   BEFORE'))+22)
        dst = Image.new('RGB', (cell*cols, (h+27)*rows), '#11151b')
        d = ImageDraw.Draw(dst)
        for i, n in enumerate(ids):
            x, y = (i % cols)*w, (i//cols)*h
            left, top = (i%cols)*cell, (i//cols)*(h+27)
            dst.paste(src.crop((x, y, x+w, y+h)), (left + (cell-w)//2, top))
            kind = 'BEFORE' if n < start else 'AFTER' if n >= end else 'CUE' if n == key else ''
            color = '#ffb969' if n == key else '#a2e4eb' if kind else '#e2e7ea'
            d.text((left+9, top+h+3), f'{n:04d}   {kind}', fill=color, font=font)
        stream = BytesIO()
        dst.save(stream, format='PNG' if png else 'JPEG', quality=94, subsampling=0)
        data = stream.getvalue()
    elif measures is not None and not png:
        stream = BytesIO()
        src.save(stream, format='JPEG', quality=94, subsampling=0)
        data = stream.getvalue()
    with p.sheet.open('xb') as out:
        out.write(data)
    return ids


def main():
    a = argparse.ArgumentParser(description='零基帧号，end_exclusive 是效果结束后第一帧。')
    a.add_argument('timecode')
    a.add_argument('--fps', required=True, type=Fraction)
    a.add_argument('--length', type=int, required=True)
    a.add_argument('--anchor', choices=['start', 'peak'], default='peak')
    a.add_argument('--origin', help='序列起始时码')
    a.add_argument('--total', type=int, help='可选，序列总帧数')
    a.add_argument('--video', type=Path)
    a.add_argument('--sheet', type=Path)
    a.add_argument('--every', action='store_true', help='逐帧检查一个短动作，含两端至多 36 格')
    a.add_argument('--detail', metavar=('X', 'Y', 'R', 'B'), nargs=4, type=int,
                   help='原尺寸局部，解码画面的左、上、右、下像素边界，右下不含')
    a.add_argument('--labels', action='store_true', help='在检查图下标明帧号，需 Pillow 10.1+')
    a.add_argument('--measure-rgb', type=int, nargs=2, metavar=('LIGHT','SPREAD'),
                   help='逐个抽中画格数 RGB 最大值、最大减最小值分别达到指定阈值的像素。1 到 255，需 Pillow 10.1+')
    a.add_argument('--ffmpeg', default='ffmpeg')
    p = a.parse_args()
    try:
        if p.fps <= 0 or p.length < 1:
            raise ValueError('帧率和长度必须为正')
        if p.origin and (';' in p.timecode) != (';' in p.origin):
            raise ValueError('起点与目标时码格式不一致')
        key = frame(p.timecode, p.fps) - (frame(p.origin, p.fps) if p.origin else 0)
        start = key - (p.length//2 if p.anchor == 'peak' else 0)
        end = start + p.length
        if start < 0 or (p.total is not None and end > p.total):
            raise ValueError('效果超出时间线，请调整起点或长度')
        if p.measure_rgb and not all(1 <= n <= 255 for n in p.measure_rgb):
            raise ValueError('--measure-rgb 两项都填 1 至 255 的整数')
        if (p.video or p.sheet or p.labels or p.every or p.detail or p.measure_rgb) and (
                not p.video or (not p.sheet and (not p.measure_rgb or p.labels))):
            raise ValueError('取图需 --video 和 --sheet。仅测 --measure-rgb 时可省略 --sheet 和 --labels')
        result = dict(start=start, anchor=key, end_exclusive=end, length=p.length,
                      anchor_seconds=round(float(key/p.fps), 6), duration=round(float(p.length/p.fps), 6))
        if p.video:
            if not p.video.is_file():
                raise ValueError('找不到本地预览视频')
            if p.sheet and (p.sheet.suffix.lower() not in ('.jpg', '.jpeg', '.png') or p.sheet.exists()):
                raise ValueError('请给出未占用的 JPG 或 PNG 文件名')
            metrics = {} if p.measure_rgb else None
            ids = contact(p, start, key, end, p.total, metrics)
            if p.sheet:
                result['sheet_frames'] = ids
            if metrics:
                result['preview_rgb'] = metrics
            if p.detail:
                result['detail_xyxy'] = p.detail
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, ArithmeticError) as e:
        a.error(str(e))


if __name__ == '__main__':
    main()
