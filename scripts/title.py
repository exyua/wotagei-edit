"""One transparent title layer, built from a local font. No footage or music needed."""
import argparse
from fractions import Fraction
import json
import math
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

try:
    from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageFont
except ImportError:
    if __name__ != '__main__':
        raise
    ImageColor = None  # Parse --help before requiring Pillow.


def rgb(value):
    if ImageColor is None:
        raise argparse.ArgumentTypeError('生成字层需要 Pillow 10.1 或更新版本，请在当前 Python 环境中安装或修复。')
    color = ImageColor.getrgb(value)
    if len(color) != 3:
        raise ValueError("请用不含 Alpha 的颜色，例如 #FFEDCD")
    return color


def timing(p):
    if getattr(p, 'together', None) and (p.hold or p.motion != 'type'):
        raise ValueError('--together 仅用于 --motion type，整词请用 --hold 或 --motion still')
    if getattr(p, 'erase', False) and (p.hold or p.motion != 'type' or not p.exit or p.exit < 1):
        raise ValueError('--erase 仅配合 --motion type 和显式正整数 --exit 使用')
    if p.hold:
        p.motion = 'still'
        if p.enter or p.exit:
            raise ValueError('--hold 全程静止。要渐入或渐出，使用 --motion still')
    if p.motion != 'still' and p.frames < 3:
        raise ValueError('动效至少 3 帧，静态请用 --hold')
    if p.exit is None:
        p.exit = 0 if p.motion == 'still' else max(1, round(p.frames*.2))
    if p.enter is None:
        p.enter = (0 if p.motion == 'still'
                   else max(1, min(round(p.frames*.53), p.frames-p.exit-1)))
    if p.enter < 0 or p.exit < 0 or p.enter + p.exit >= p.frames:
        raise ValueError('进出帧数不能为负，且至少给完整字形留 1 帧')
    if not p.enter and p.motion != 'still':
        raise ValueError('动效的 --enter 至少 1 帧。只要静态字可用 --hold')
    if p.fringe and p.enter == p.exit == 0:
        raise ValueError('分色只在进出阶段出现，请指定 --enter 或 --exit')


def font_for(p, size):
    f = ImageFont.truetype(str(p.font), size, index=p.index)
    if p.weight is not None:
        try:
            axes = f.get_variation_axes()
        except (OSError, AttributeError) as e:
            raise ValueError('该字体不提供可调字重。请直接选择合适的粗体字体文件') from e
        if not axes or not axes[0]['minimum'] <= p.weight <= axes[0]['maximum']:
            raise ValueError('请检查字体的首个变化轴和字重范围')
        values = [axis['default'] for axis in axes]
        values[0] = p.weight
        f.set_variation_by_axes(values)
    return f


def glyph_signature(font, c):
    m = font.getmask(c)
    return (m.size, bytes(m))


def glyphs(text):
    """Keep every base character exactly as supplied, including CJK compatibility glyphs."""
    out = []
    for c in text:
        if ('\ufe00' <= c <= '\ufe0f' or '\U000e0100' <= c <= '\U000e01ef'
                or unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zp', 'Zl')):
            raise ValueError(f'字层逐字绘制，无法保真处理 U+{ord(c):04X}。请用支持该文本的排版软件。')
        if unicodedata.category(c).startswith('M'):
            # Compose only a real combining sequence (e.g. か + combining dakuten).
            pair = unicodedata.normalize('NFC', out[-1] + c) if out else ''
            if len(pair) != 1:
                raise ValueError(f'无法单独排出组合标记 U+{ord(c):04X}。请改用支持该文本的排版软件。')
            out[-1] = pair
        else:
            out.append(c)
    return ''.join(out)


def timing_edges(text, together=()):
    """Join the two printed halves of ｸﾞ or ﾊﾟ for timing without folding their widths."""
    edges = [j for j,c in enumerate(text)
             if not (j and c in '\uff9e\uff9f' and '\uff66' <= text[j-1] <= '\uff9d')]
    edges.append(len(text))
    if not together:
        return edges
    boundaries, hidden = set(edges), set()
    spans = []
    for group in dict.fromkeys(glyphs(s) for s in together):
        if not group.strip() or len(timing_edges(group)) < 3:
            raise ValueError('--together 至少需要两个连续的排字单位，例如「·刃·改」')
        start = text.find(group)
        if start < 0:
            raise ValueError(f'技名中找不到指定的连续文字「{group}」，请核对符号与原字')
        while start >= 0:
            end = start + len(group)
            if start not in boundaries or end not in boundaries:
                raise ValueError('--together 不能拆开假名和半角浊点或半浊点')
            spans.append((start, end))
            start = text.find(group, start + 1)
    last = 0
    for start, end in sorted(spans):
        if start < last:
            raise ValueError('--together 出现重叠，请改用能唯一定位的较长连续文字')
        hidden.update(range(start+1, end))
        last = end
    return [x for x in edges if x not in hidden]


def entry_count(motion, i, n, enter):
    """Number of resolved writing units, independent of the styling."""
    if i >= enter:
        return n
    if motion == 'type':
        count = max(1, math.ceil((i+1)*n/(enter+1)))
        return min(n-1, count) if n > 1 else 1
    return (i*n)//enter


def layout(p):
    """Place individual letters once. The locked prefix never recenters during typing."""
    W, H = p.size
    text = glyphs(p.text)
    dot_set = '·・' if getattr(p, 'solid_dots', False) and not getattr(p, 'fill', False) else ''
    dots = {i for i, c in enumerate(text) if c in dot_set}
    f0 = font_for(p, 128)
    missing = glyph_signature(f0, '\U0010ffff')
    def supports(c):
        sig = glyph_signature(f0, c)
        return c.isspace() or (sig != missing and any(sig[1]))
    absent = [c for c in dict.fromkeys(text) if not supports(c)]
    if absent:
        raise ValueError('当前字库可能缺字，请换字体检查 ' + ''.join(absent))
    codes = [c for c in '#743X%?+*862' if supports(c)]
    if p.motion in ('decode', 'scramble') and not codes:
        raise ValueError('字库缺少乱码所需的数字和符号')
    edges = timing_edges(text, getattr(p, 'together', ()))
    moving = [(j,k) for j,k in zip(edges,edges[1:]) if text[j].isalnum()]
    if p.motion == 'scramble' and not moving:
        raise ValueError('整行解码至少要有一个汉字、假名、字母或数字。纯符号请用 --motion still 或 --hold')
    pixel_size = getattr(p, 'font_px', None)
    if pixel_size is not None and not 8 <= pixel_size <= 1200:
        raise ValueError('--font-px 请填 8 至 1200 之间的整数字号')
    wanted = round(W*p.width) if pixel_size is None else 0
    base = sum(f0.getlength(c) for c in text)
    if base <= 0 or (pixel_size is None and wanted < 2):
        raise ValueError('没有可用字形或字宽过小')
    f = font_for(p, pixel_size or max(8, min(1200, round(128*wanted/base))))
    rects, advances = [], []
    pen = 0.
    for c in text:
        l, t, r, b = f.getbbox(c)
        rects.append((round(pen)+l, t, round(pen)+r, b))
        advances.append(round(pen))
        pen += f.getlength(c)
    left = min(min(r[0] for r in rects), 0)
    right = max(max(r[2] for r in rects), round(pen))
    nonblank = [r for c, r in zip(text, rects) if not c.isspace()]
    top, bottom = min(r[1] for r in nonblank), max(r[3] for r in nonblank)
    if pixel_size is not None:
        # Retain the same nominal font size across names with different lengths.
        wanted = right-left
    scale = wanted / (right-left)
    height = round(scale*(bottom-top))
    line = p.stroke if p.stroke is not None else max(1, round(H/360))
    pad = line+3
    size = (wanted+pad*2, height+pad*2)
    # Side anchors sit on the text's natural box, excluding padding and effects.
    align = getattr(p, 'align', 'center')
    origin = {'left': round(W*p.x)-pad, 'center': round(W*p.x-size[0]/2),
              'right': round(W*p.x)-wanted-pad}[align]
    # PIL default horizontal origin is "la". Keep the same writing baseline
    # across labels even when only the suffix has descenders or diacritics.
    offset_to_baseline = pad + round((f.getmetrics()[0]-top)*scale)
    origin_y = (round(H*p.y)-offset_to_baseline if getattr(p, 'baseline', False)
                else round(H*p.y-size[1]/2))
    xy = (origin, origin_y)
    if min(xy) < 0 or xy[0]+size[0] > W or xy[1]+size[1] > H or height < 2:
        edit_size = '--font-px' if pixel_size is not None else '--width'
        if getattr(p, 'check_edges', False):
            over = ''.join(side for side, gap in zip('左右上下',
                (xy[0], W-xy[0]-size[0], xy[1], H-xy[1]-size[1])) if gap < 0)
            if over:
                raise ValueError(f'排版时字框（含留边）超出{over}边，尚未生成帧。请调整 {edit_size}、--x、--y 或分行渲染')
        raise ValueError(f'字形超出画框或太小，请调整 {edit_size}、--x、--y 或分行渲染')
    xs = [round((x-left)*scale)+pad for x in advances] + [pad+wanted]
    def raster(indices):
        src = Image.new('L', (right-left, bottom-top))
        d = ImageDraw.Draw(src)
        for j in indices:
            d.text((advances[j]-left, -top), text[j], font=f, fill=255)
        m = Image.new('L', size)
        m.paste(src.resize((wanted, height), Image.Resampling.LANCZOS), (pad, pad))
        return m

    def selected(indices):
        locked = dots.intersection(indices)
        return (raster(j for j in indices if j not in locked),
                raster(sorted(locked)) if locked else None)

    def masks(count):
        return selected(range(count))

    complete, marks = masks(len(text))
    if not complete.getbbox() and not (marks and marks.getbbox()):
        raise ValueError('空白文字，检查内容和字体')

    def typed(i, separate=False):
        # Show whole glyphs, with at most one changing character after the stable prefix.
        n = len(edges)-1
        count = entry_count(p.motion, i, n, p.enter)
        j = edges[count]
        m, locked_marks = masks(j)
        if p.motion == 'decode' and count < n and not text[j].isspace():
            c = codes[(i*5+count*3) % len(codes)]
            l, t, r, b = f.getbbox(c)
            mark = Image.new('L', (r-l, b-t))
            ImageDraw.Draw(mark).text((-l, -t), c, font=f, fill=255)
            w = max(1, xs[edges[count+1]]-xs[j])
            k = min(.84*w/mark.width, .89*height/mark.height)
            mark = mark.resize((max(1, round(k*mark.width)), max(1, round(k*mark.height))),
                               Image.Resampling.LANCZOS)
            slot = (xs[j]+(w-mark.width)//2, (size[1]-mark.height)//2)
            m.paste(mark, slot)
        if separate:
            return m, locked_marks
        return ImageChops.lighter(m, locked_marks) if locked_marks else m

    def scramble(i):
        # Keep punctuation and spaces where they are. Time the change by meaningful letters.
        n = len(moving)
        if i < p.enter:
            count = entry_count(p.motion, i, n, p.enter)
        else:
            count = max(0, ((p.frames-1-i)*n-1)//max(1, p.exit-1))
        pending = moving[count:]
        live = {idx for left_i,right_i in pending for idx in range(left_i,right_i)}
        body, fixed = selected([j for j in range(len(text)) if j not in live])
        noise = Image.new('L', size)
        for j,end in pending:
            choices = [c for c in codes if c != text[j]] or codes
            c = choices[(i + 5*j + i//3) % len(choices)]
            l,t,r,b = f.getbbox(c)
            w = xs[end]-xs[j]
            if w < 2 or r <= l or b <= t:
                continue
            mark = Image.new('L', (r-l, b-t))
            ImageDraw.Draw(mark).text((-l,-t),c,font=f,fill=255)
            k = min(.78*w/mark.width, .83*height/mark.height)
            mark = mark.resize((max(1,round(k*mark.width)),max(1,round(k*mark.height))),
                               Image.Resampling.LANCZOS)
            slot = (xs[j]+(w-mark.width)//2,(size[1]-mark.height)//2)
            noise.paste(mark, slot)
        return body, fixed, noise, count

    if getattr(p, 'erase', False):
        # First absent frame, recorded in reading order. Keep the original pen
        # positions for both directions, including half-width kana and dots.
        n = len(edges)-1
        if n == 1:
            typed.erase_frames = [p.frames-1]
        else:
            # Short exits distribute units evenly rather than clearing all but one at once.
            span, steps = (p.exit, n) if p.exit < n else (p.exit-1, n-1)
            typed.erase_frames = [p.frames-p.exit + k*span//steps for k in reversed(range(n))]
        if p.erase == 'left':
            typed.erase_frames.reverse()
            typed.remaining = lambda count: selected(range(edges[n-count], len(text)))
        else:
            typed.remaining = lambda count: masks(edges[count])
    typed.scramble = scramble
    typed.marks = marks
    typed.slots = len(text)
    typed.edges = edges
    typed.box = [origin+pad, origin_y+pad, origin+pad+wanted, origin_y+pad+height]
    typed.baseline_y_px = origin_y + offset_to_baseline
    return complete, xy, line, typed


def outline(m, line, filled):
    return m if filled else ImageChops.subtract(m.filter(ImageFilter.MaxFilter(2*line+1)), m)


def note_clip(notices, frame, stage, part, x, y, size, alpha_min=128):
    """Before paste, find the first strong spill per side. No padded canvas."""
    if notices is None:
        return
    w, h = size
    if x >= 0 and y >= 0 and x+part.width <= w and y+part.height <= h:
        return
    box = part.getbbox()
    if not box:
        return
    l, t, r, b = box
    for side, x0, y0, x1, y1 in (
            ('左', l, t, min(r, -x), b), ('右', max(l, w-x), t, r, b),
            ('上', l, t, r, min(b, -y)), ('下', l, max(t, h-y), r, b)):
        key = stage, side
        if x0 >= x1 or y0 >= y1 or (key in notices and notices[key] <= frame):
            continue
        # A range of the L mask or of RGBA alpha, not hidden colour channels.
        strip = part.crop((x0, y0, x1, y1))
        if strip.mode != 'L':
            strip = strip.getchannel('A')
        if sum(strip.histogram()[alpha_min:]) >= 4:
            notices[key] = frame


def broken(mask, x, y, size, count, notices=None):
    """Irregular triangular/quad fragments of a complete word, with deterministic motion."""
    W, H = size
    rng = random.Random(23)
    cols = max(4, count*3)
    grid = [[(round(mask.width*(i+(rng.uniform(-.25,.25) if 0<i<cols else 0))/cols),
              round(mask.height*(j+(rng.uniform(-.17,.17) if 0<j<3 else 0))/3))
             for i in range(cols+1)] for j in range(4)]
    pieces = []
    for j in range(3):
        for i in range(cols):
            poly = [grid[j][i], grid[j][i+1], grid[j+1][i+1], grid[j+1][i]]
            xx, yy = zip(*poly)
            l, t, r, b = min(xx), min(yy), max(xx)+1, max(yy)+1
            q = Image.new('L', (r-l, b-t))
            ImageDraw.Draw(q).polygon([(a-l, b-t) for a,b in poly], fill=255)
            bit = ImageChops.multiply(q, mask.crop((l,t,r,b)))
            if bit.getbbox():
                pieces.append((bit, x+l, y+t, rng.uniform(-.19,.19)*W,
                               rng.uniform(.10,.44)*H*(-1 if j == 0 or (j == 1 and i%2) else 1),
                               rng.uniform(-25,25), rng.uniform(.56,1.)))
    def assemble(progress, frame=0):
        canvas = Image.new('L', size)
        for bit, bx, by, dx, dy, angle, duration in pieces:
            u = max(0, 1-progress/duration)**2
            part = bit.rotate(angle*u, Image.Resampling.BICUBIC, expand=True)
            l = round(bx+dx*u+(bit.width-part.width)/2)
            t = round(by+dy*u+(bit.height-part.height)/2)
            note_clip(notices, frame, '碎片', part, l, t, size)
            old = canvas.crop((l, t, l+part.width, t+part.height))
            canvas.paste(ImageChops.lighter(old, part), (l, t))
        return canvas
    return assemble


def paint(p, ink, body, split, opacity, notices=None, frame=0):
    """Color only the lettering. Keep interiors transparent, including under the glow."""
    if not p.glow and not split:
        result = Image.new('RGB', ink.size, p.color)
        result.putalpha(ink)
    else:
        result = Image.new('RGBA', ink.size)
        def add(mask, color, factor=1., dx=0, dy=0):
            layer = Image.new('RGB', ink.size, color)
            layer.putalpha(mask if factor == 1 else mask.point(lambda x: min(255, round(x*factor))))
            if notices is not None and (dx or dy):
                note_clip(notices, frame, '碎片分色', layer, dx, dy, ink.size)
            result.alpha_composite(layer, (dx,dy))
        if p.glow:
            for radius, boost in ((p.glow, 2.2), (max(1,p.glow/3), 1.3)):
                add(ink.filter(ImageFilter.GaussianBlur(radius)), p.glow_color or p.color, boost)
        if split:
            add(ink, '#18E7F2', .75, -split, round(split*.15))
            add(ink, '#FF3463', .80, split, -round(split*.15))
        add(ink, p.color)
        if body is not None and not p.fill:
            result.putalpha(ImageChops.multiply(result.getchannel('A'), ImageChops.invert(body)))
    if opacity < 1:
        result.putalpha(result.getchannel('A').point(lambda x: round(x*opacity)))
    return result


def build(p, notices=None, *, prepared=None):
    if prepared is None:
        timing(p)
        prepared = layout(p)
    m, (x,y), line, typed = prepared
    def lettering(body, marks):
        ink = outline(body, line, p.fill)
        return ImageChops.lighter(ink, marks) if marks else ink
    full = lettering(m, typed.marks)
    assemble = broken(full, x, y, p.size, typed.slots, notices) if p.motion == 'shards' else None
    steady = None

    def render(i):
        nonlocal steady
        clean = p.enter <= i < p.frames-p.exit
        if clean and steady is not None:
            return steady
        u = min(1, i / p.enter) if p.enter else 1
        alpha = min(1, (p.frames-1-i)/p.exit) if p.exit else 1
        if p.motion == 'still' and p.enter:
            alpha *= min(1, (i+1)/(p.enter+1))
        split = round(p.fringe * max(1-u, 1-alpha))
        if i < p.enter and assemble:
            return paint(p, assemble(u, i), None, split, alpha, notices, i)
        if getattr(p, 'erase', False) and i >= p.frames-p.exit:
            count = sum(i < end for end in typed.erase_frames)
            if not count:
                return Image.new('RGBA', p.size)
            alpha, split = 1, 0
            body, marks = typed.remaining(count)
            edge = lettering(body, marks)
        elif not clean and p.motion == 'scramble':
            body, marks, noise, count = typed.scramble(i)
            # Fade only once all actual letters have been released.
            if i >= p.frames-p.exit and count:
                alpha = 1
            code_ink = outline(noise, line, p.fill)
            code_ink = code_ink.filter(ImageFilter.GaussianBlur(min(2.5,m.height/42)))
            code_ink = code_ink.point(lambda v: round(.54*v))
            edge = ImageChops.lighter(lettering(body, marks), code_ink)
            body = ImageChops.lighter(body, noise)
        elif i < p.enter and p.motion in ('type', 'decode'):
            body, marks = typed(i, separate=True)
            edge = lettering(body, marks)
        else:
            body, edge = m, full
        if i < p.enter and p.motion == 'wipe':
            edge = edge.copy()
            at = round((1-(1-u)**2)*edge.width)
            edge.paste(0, (at, 0, edge.width, edge.height))
        extra = math.ceil(3*p.glow + abs(split))
        if extra:
            def margin(channel):
                tmp = Image.new('L', (channel.width+extra*2, channel.height+extra*2))
                tmp.paste(channel, (extra,extra))
                return tmp
            edge, body = margin(edge), margin(body)
        part = paint(p, edge, body, split, alpha)
        # Muted code glyphs have lower alpha than the final caption by design.
        threshold = 64 if p.motion == 'scramble' and not clean else 128
        note_clip(notices, i, '字层', part, x-extra, y-extra, p.size, threshold)
        frame = Image.new('RGBA', p.size)
        frame.paste(part, (x-extra,y-extra))
        if clean:
            steady = frame
        return frame
    render.baseline_y_px = typed.baseline_y_px
    return render


def placement(start, frames, reserved, blocks):
    """Subtract the union of actual obstruction intervals from a same-rate title."""
    if start < 0:
        raise ValueError('--start 从序列第 0 帧起算，不能为负')
    stop = start + frames
    covered = []
    for left, right in sorted(blocks):
        if left < 0 or left >= right:
            raise ValueError('--block 填非负序列帧，结束帧须晚于开始帧')
        left, right = max(left, start), min(right, stop)
        if left >= right:
            continue
        if covered and left <= covered[-1][1]:
            covered[-1][1] = max(right, covered[-1][1])
        else:
            covered.append([left, right])
    first, last = (start+i for i in reserved)
    cursor, clear = first, []
    for left, right in covered:
        if left >= last:
            break
        if left > cursor:
            clear.append([cursor, left])
        cursor = max(cursor, right)
    if cursor < last:
        clear.append([cursor, last])
    return dict(layer=[start, stop], reserved=[first, last], blocked=covered,
                clear_runs=clear, longest_clear_frames=max((b-a for a,b in clear), default=0),
                note="使用同帧率、未裁头、原速的序列帧，含头不含尾。只扣除填入的遮挡，分段不相加。")


def partial_name_matches(units, frames, names):
    """Find exact visible names between glyph changes, before any compositing."""
    candidates = set()
    for name in names:
        value = glyphs(name).strip()
        if not value:
            raise ValueError('--other-name 需要同片另一技的完整名称，不能只填空白')
        candidates.add(value)
    candidates.discard(''.join(row['unit'] for row in units).strip())
    cuts = {0, frames}
    for row in units:
        cuts.add(row['frame'])
        cuts.add(row.get('end_exclusive', frames))
    changes = sorted(cuts)
    found = []
    for first, stop in zip(changes, changes[1:]):
        visible = ''.join(row['unit'] for row in units
                          if row['frame'] <= first < row.get('end_exclusive', frames)).strip()
        if visible not in candidates:
            continue
        if found and found[-1]['name'] == visible and found[-1]['range'][1] == first:
            found[-1]['range'][1] = stop
        else:
            found.append(dict(name=visible, range=[first, stop]))
    return found


def landings(p, result, prepared):
    """Position a same-rate, untrimmed layer. Never stretch it to fit multiple cues."""
    local = dict(full=p.enter, end=p.frames)
    if p.exit:
        local['exit'] = p.frames-p.exit
    render = None

    def alpha_edge(event):
        nonlocal render
        # Never scan the steady plateau. Seek from the relevant edge, ignoring
        # any transparent frames between the first mark and the last mark.
        if render is None:
            render = build(p, prepared=prepared)
        first = event == 'first'
        probes = range(p.enter+1) if first else range(p.frames-1, p.frames-p.exit-2, -1)
        if p.motion == 'type' and (first or getattr(p, 'erase', False)):
            # Skip long runs of empty cells. Type changes coverage only when
            # a unit enters or exits. Include the steady frame as a fallback.
            units = result['entry_units']
            if first:
                probes = sorted({u['frame'] for u in units} | {p.enter})
            else:
                probes = sorted({u['end_exclusive']-1 for u in units}, reverse=True)
        limit = min(512, max(4, 134217728 // (p.size[0]*p.size[1])))
        for k,i in enumerate(probes):
            if k >= limit:
                raise ValueError(f'--land {event} 检查了 {limit} 帧仍未找到笔画，未推测位置。可改用 full 或 end 核对预留边界')
            if render(i).getchannel('A').getbbox():
                return i if first else i+1
        raise ValueError(f'--land {event} 未找到非透明字层')

    def event_frame(event):
        if event in local:
            return local[event]
        if event in ('exit', 'clear') and not p.exit:
            raise ValueError(f'--land {event} 需要正数退场帧，图层结束边界请用 end')
        if event in ('first','clear'):
            local[event] = alpha_edge(event)
            return local[event]
        kind, sep, raw = event.partition(':')
        selector = re.fullmatch(r'(unit|gone)(?:\[([1-9][0-9]*)\])?', kind)
        if sep and selector:
            action, number = selector.groups()
            if action == 'gone' and (p.motion != 'type' or not getattr(p, 'erase', False)):
                raise ValueError('--land gone:字 仅用于 --motion type --erase 和显式正整数 --exit')
            if p.motion != 'type':
                raise ValueError('--land unit:字 仅用于 --motion type')
            key = glyphs(raw)
            if not key.strip():
                raise ValueError(f'--land {kind}: 后面请写一个非空白字形或完整分组')
            matched = []
            for row in result['entry_units']:
                word = row['unit']
                edges = timing_edges(word)
                if key == word or any(word[a:b] == key for a,b in zip(edges,edges[1:])):
                    matched.append(row)
            if number is None and len(matched) != 1:
                raise ValueError(f'「{key}」未唯一对应一个排字单位，请核对字形或指定完整分组。'
                                 f'重复时可用 {action}[2]:{key} 指定从左数第二个匹配单位')
            index = int(number or 1)
            if index > len(matched):
                raise ValueError(f'「{key}」只匹配到 {len(matched)} 个排字单位，无法选择第 {index} 个')
            return matched[index-1]['end_exclusive' if action == 'gone' else 'frame']
        raise ValueError('--land 请用 first、full、exit、clear、end、unit:字 或 gone:字，序号从 1 起，例 gone[2]:改=218')

    start = getattr(p, 'start', None)
    source = '--start' if start is not None else 'first_land'
    anchors = []
    for spec in p.land:
        event, sep, value = spec.rpartition('=')
        if not sep or not value.isascii() or not value.isdecimal():
            raise ValueError('--land 填事件=非负序列帧号，例 full=180')
        target = int(value)
        offset = event_frame(event)
        if start is None:
            start = target-offset
            if start < 0:
                raise ValueError(f'--land {spec} 倒推出序列入点 {start}，开头缺 {-start} 帧。未裁字层或改时长')
        actual = start+offset
        anchors.append(dict(event=event, local_frame=offset, target_frame=target,
                            actual_frame=actual, delta_frames=actual-target))
        if event.startswith('gone'):
            anchors[-1].update(target_from_exit=target-start-local['exit'],
                               actual_from_exit=offset-local['exit'])
    result['landing'] = dict(start=start, fixed_by=source, anchors=anchors,
        status='conflict' if any(a['delta_frames'] for a in anchors) else 'aligned',
        note='按 --start 或首个 --land 定位。差值为实际减目标，正数表示晚。full 和 exit 指预留静止段起止，'
             '单字可能更早出现或更晚消失。first 为首个非零 Alpha，clear 为最后一处非零 Alpha 之后，'
             'end 为图层结束边界。未计合成遮挡，未改时长。')
    if any('actual_from_exit' in a for a in anchors):
        result['landing']['note'] += (' gone 为所选排字单位首次消失帧，前一帧仍排入该单位。'
            'target_from_exit 和 actual_from_exit 分别为目标和实际相对退场起点的帧差，负数在起点前，'
            '零为同帧，正数在起点后。实际消失不会早于退场起点，其他字可能仍在，整层全透另查 clear。')
    return start


def plan(p):
    """Report only scheduled layout and glyph changes. Never infer human readability."""
    timing(p)
    prepared = layout(p)
    typed = prepared[-1]
    result = dict(motion=p.motion, frames=p.frames, fps=str(p.fps),
                  box_ltrb_px=typed.box, baseline_y_px=typed.baseline_y_px,
                  full_text_range_end_exclusive=[p.enter,p.frames-p.exit],
                  clean_seconds=round(float((p.frames-p.enter-p.exit)/p.fps),4))
    if p.motion in ('type', 'decode', 'scramble'):
        text = glyphs(p.text)
        edges = typed.edges
        units = [text[a:b] for a,b in zip(edges,edges[1:])]
        n = sum(p.motion != 'scramble' or u[0].isalnum() for u in units)
        changes = []
        target = 0
        for unit in units:
            lo, hi = 0, p.enter
            if p.motion == 'scramble' and not unit[0].isalnum():
                hi = 0
            else:
                target += 1
                while lo < hi:
                    mid = (lo+hi)//2
                    if entry_count(p.motion, mid, n, p.enter) < target:
                        lo = mid+1
                    else:
                        hi = mid
            changes.append(dict(unit=unit, frame=lo))
        result['entry_units'] = changes
    if getattr(p, 'together', None):
        result['together'] = list(dict.fromkeys(p.together))
    result['note'] = ('字框含字侧留白，不含描边与光晕。局部帧从 0 起，含头不含尾。'
                      'full_text_range_end_exclusive 只算进退之间预留的整词静止区，单字可能更早出现。'
                      '逐字记录为排入原字或空格的时刻，分色可能仍在变化。可读性须看合成。')
    if getattr(p, 'erase', False):
        for row, end in zip(result['entry_units'], typed.erase_frames):
            row['end_exclusive'] = end
        result['erase'] = True
        result['erase_from'] = 'left' if p.erase == 'left' else 'right'
        result['grouped_exit'] = p.exit < len(typed.erase_frames)
        result['note'] += ('每个 end_exclusive 为该单位首次消失的局部帧，末帧全透。'
                           '退场帧数少于单位数会成组消失，单个单位保留到末帧前。')
    if p.motion == 'type':
        units = [u for u in result['entry_units'] if not u['unit'].isspace()]
        result['first_all_glyphs'] = max(u['frame'] for u in units)
        if getattr(p, 'erase', False):
            result['first_missing_glyph'] = min(u['end_exclusive'] for u in units)
        if getattr(p, 'other_name', None):
            result['partial_name_matches'] = partial_name_matches(
                result['entry_units'], p.frames, p.other_name)
            result['note'] += ('partial_name_matches 是局部帧内恰好显示为所给另一技名的区间。'
                               '忽略首尾空白，保留中间空格和标点。未模拟遮挡、近似字或实际辨读。')
    start = landings(p, result, prepared) if getattr(p, 'land', None) else getattr(p, 'start', None)
    if start is not None:
        result['timeline'] = placement(start, p.frames, result['full_text_range_end_exclusive'],
                                       getattr(p, 'block', ()))
    if 'landing' in result:
        # Locking the timing can still leave the wrong name on screen, or an
        # arm over the word. Report these independently from anchor residuals.
        tl, review = result['timeline'], []
        visible_exit = None
        for anchor in result['landing']['anchors']:
            if anchor['event'] in ('clear', 'end') or 'actual_from_exit' in anchor:
                continue
            t = anchor['actual_frame']
            if any(a <= t < b for a, b in tl['blocked']):
                if anchor['event'] == 'exit':
                    if visible_exit is None:
                        visible_exit = bool(build(p, prepared=prepared)(t-start).getchannel('A').getbbox())
                    if not visible_exit:
                        continue
                review.append(dict(reason='covered_cue', event=anchor['event'], frame=t))
        for hit in result.get('partial_name_matches', ()):
            review.append(dict(reason='other_name', name=hit['name'],
                               sequence_range=[start+v for v in hit['range']]))
        if result.get('first_all_glyphs', p.enter) < p.enter:
            review.append(dict(reason='all_glyphs_before_full', frame=start+result['first_all_glyphs']))
        if result.get('first_missing_glyph', p.frames-p.exit) > p.frames-p.exit:
            review.append(dict(reason='still_complete_at_exit', first_loss=start+result['first_missing_glyph']))
        if tl['longest_clear_frames'] < tl['reserved'][1]-tl['reserved'][0]:
            review.append(dict(reason='interrupted_hold', longest_clear_frames=tl['longest_clear_frames']))
        result['landing']['review'] = review
        result['landing']['note'] += ' aligned 只检查指定时间。另查 review 的遮挡、误显和字形变化，空列表也须看成片。'
    return result


def write(p):
    preview = getattr(p, 'plan', False)
    if getattr(p, 'other_name', None) and (not preview or p.motion != 'type' or p.hold):
        raise ValueError('--other-name 仅用于 --plan --motion type 逐字试排')
    if getattr(p, 'land', None) and not preview:
        raise ValueError('--land 仅用于 --plan，不会重排素材或改变字层')
    if getattr(p, 'block', None) and getattr(p, 'start', None) is None and not getattr(p, 'land', None):
        raise ValueError('--block 需要 --plan 加 --start 或 --land，请指定字层入点或对拍位置')
    if getattr(p, 'start', None) is not None and not preview:
        raise ValueError('--start 仅用于 --plan，不改变输出文件的入点')
    if preview and p.output is not None:
        raise ValueError('--plan 只试排，不填写输出路径')
    if not preview and (p.output is None or p.output.exists() or p.output.suffix.lower() != '.mov'):
        raise ValueError('请选择未占用的 .mov 文件名')
    if not p.text.strip() or '\n' in p.text or '\r' in p.text:
        raise ValueError('请输入一行非空文字，需要分行时请分别渲染')
    if not 0 < p.width < 1 or not 0 < p.y < 1 or not 0 < p.x < 1 or p.fps <= 0:
        raise ValueError('检查画宽占比、对齐位置和帧率')
    if min(p.size) < 2 or any(v%2 for v in p.size) or p.frames < 1 or p.index < 0:
        raise ValueError('宽高使用正偶数，帧数要为正，字体序号从 0 开始')
    if (p.stroke is not None and p.stroke < 1) or not 0 <= p.glow <= min(p.size)/4 or not 0 <= p.fringe <= min(p.size)/4:
        raise ValueError('请核对描边、辉光半径和分色位移')
    if not p.font.is_file():
        raise ValueError('请选择存在的本地字体文件')
    if preview:
        return plan(p)
    notices = {} if getattr(p, 'check_edges', False) else None
    fn = build(p, notices)
    with tempfile.TemporaryDirectory(dir=p.output.parent) as td:
        out = Path(td)/'layer.mov'
        cmd = [p.ffmpeg, '-nostdin', '-n', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba',
               '-s', '%dx%d'%tuple(p.size), '-r', str(p.fps), '-i', '-', '-an',
               '-vf', 'scale=out_color_matrix=bt709,format=yuva444p10le', '-c:v', 'prores_ks',
               '-profile:v', '4', '-alpha_bits', '16', '-colorspace', 'bt709',
               '-color_primaries', 'bt709', '-color_trc', 'bt709', str(out)]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            for i in range(p.frames):
                proc.stdin.write(fn(i).tobytes())
            proc.stdin.close()
            if proc.wait():
                raise ValueError('FFmpeg 未完成字层渲染')
        with out.open('rb') as src, p.output.open('xb') as target:
            shutil.copyfileobj(src, target, length=1024*1024)
    for (stage, side), i in (notices or {}).items():
        print(f'提示　局部第 {i} 帧（从 0 起）{stage}越过{side}边，有意出框可忽略。', file=sys.stderr)
    answer = dict(motion=p.motion, frames=p.frames, fps=str(p.fps),
                  full_text_range_end_exclusive=[p.enter,p.frames-p.exit],
                  clean_seconds=round(float((p.frames-p.enter-p.exit)/p.fps),4))
    if getattr(p, 'font_px', None) is not None or getattr(p, 'baseline', False):
        answer['baseline_y_px'] = fn.baseline_y_px
    if getattr(p, 'erase', False):
        answer['erase'] = True
        answer['erase_from'] = 'left' if p.erase == 'left' else 'right'
    return answer


def main():
    a = argparse.ArgumentParser(description='用本地字体生成独立透明字层。帧号从 0 起，默认空心聚合。')
    a.add_argument('text')
    a.add_argument('output', type=Path, nargs='?')
    a.add_argument('--plan', action='store_true', help='只检查字框、基线、完整静止区间与逐字进场帧，不写文件，不检测特效越界')
    a.add_argument('--other-name', action='append', default=[],
                   help='配 --plan --motion type，核对进退时是否短暂显示成同片另一技名，可重复')
    a.add_argument('--together', action='append', default=[],
                   help='配 --motion type，所给连续文字一起进退，例如 --together "·刃·改"。可重复，分组不能重叠')
    a.add_argument('--land', action='append', default=[], metavar='EVENT=FRAME',
                   help='仅限 --plan。first 首个非零 Alpha、full 预留整词起点、exit 退场起点、clear 完全退净、end 图层结束、unit:字 打字进场、gone:字 逐字退场时首次消失（需 --motion type --erase）。重复时用 unit[2]:字 或 gone[2]:字 从左数第 2 个匹配单位。首项定位，--start 优先，其余查差值')
    a.add_argument('--start', type=int, help='仅限 --plan。同帧率原速字层在序列中的入点帧号，从 0 起')
    a.add_argument('--block', type=int, nargs=2, action='append', default=[], metavar=('IN', 'OUT'),
                   help='配 --plan --start，扣除已知挡字的序列帧区间，可重复，含头不含尾')
    a.add_argument('--font', required=True, type=Path)
    a.add_argument('--index', type=int, default=0, help='TTC 字体序号')
    a.add_argument('--weight', type=int, help='仅用在首个变化轴为字重的可变字体')
    a.add_argument('--frames', type=int, default=10, help='字层总长，单位帧')
    mode = a.add_mutually_exclusive_group()
    mode.add_argument('--hold', action='store_true', help='全程静止')
    mode.add_argument('--motion', choices=('shards','still','type','decode','wipe','scramble'), default='shards',
                      help='依次为碎片、静字、逐字、乱码打字、横向显露、整行解码并从右退字')
    a.add_argument('--enter', type=int, help='进入占用帧数，之后是完整词')
    a.add_argument('--exit', type=int, help='退场占用帧数，0 为保留到最后')
    a.add_argument('--erase', nargs='?', choices=('left','right'), const='right',
                   help='配合 --motion type 和显式正 --exit。left 从左端先退，right 从右端先退，省略方向从右端。末帧全透，帧数不足时成组消失')
    measure = a.add_mutually_exclusive_group()
    measure.add_argument('--width', type=float, default=.7, help='字宽占画宽比例，默认 0.7')
    measure.add_argument('--font-px', type=int, help='以像素固定字体字号，不按行宽拉伸，8 至 1200')
    a.add_argument('--align', choices=('left','center','right'), default='center',
                   help='字框对齐 --x 的位置，不含描边和发光，默认 center')
    a.add_argument('--x', type=float, default=.5, help='横向对齐点占画宽比例')
    a.add_argument('--y', type=float, default=.5, help='纵向对齐点占画高比例，默认按字框中心')
    a.add_argument('--baseline', action='store_true', help='将字的基线而非字框中心对准 --y，配合固定字号换词')
    a.add_argument('--size', type=int, nargs=2, default=(1920,1080))
    a.add_argument('--fps', type=Fraction, required=True)
    shape = a.add_mutually_exclusive_group()
    shape.add_argument('--stroke', type=int, help='空心字轮廓像素数')
    shape.add_argument('--fill', action='store_true', help='改用实心字')
    a.add_argument('--solid-dots', action='store_true', help='空心字中只将 · 和 ・ 用实心原字形显示')
    a.add_argument('--color', type=rgb, default='#FFEDCD')
    a.add_argument('--glow', type=float, default=0, help='辉光半径，单位像素')
    a.add_argument('--glow-color', type=rgb)
    a.add_argument('--fringe', type=int, default=0, help='进出场时红青分色的最大像素位移')
    a.add_argument('--ffmpeg', default='ffmpeg')
    a.add_argument('--check-edges', action='store_true',
                   help='在标准错误中提示碎片或字层明显越界的首帧和方向，不改变出图')
    try:
        p = a.parse_args()
        print(json.dumps(write(p), ensure_ascii=False))
    except ZeroDivisionError:
        a.error('分数的分母不能为零，请检查帧率')
    except (ValueError, ArithmeticError, OSError, subprocess.CalledProcessError) as e:
        a.error(str(e))


if __name__ == '__main__':
    main()
