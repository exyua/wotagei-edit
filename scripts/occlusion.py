"""Flag frames where a transparent overlay touches bright pixels or marked action areas.

Inputs must be two local, same-size square-pixel CFR renders on the same grid.
No time remapping, subject recognition, modification, network or audio processing.
Requires Python 3.10+, FFmpeg and NumPy.
"""
import argparse
from bisect import bisect_left
from contextlib import contextmanager
from fractions import Fraction as F
from itertools import groupby
import json
from pathlib import Path
import re
import sys
import subprocess
import tempfile

try:
    import numpy as np
except ImportError:
    if __name__ != '__main__':
        raise
    np = None


def check_pts(log, first, count, rate, label):
    """Check presented frame numbers relative to the first decoded frame, before trim."""
    conf = re.findall(r'showinfo[^\n]*config in[^\n]*?time_base:\s*(\d+)/(\d+),\s*frame_rate:\s*(\d+)/(\d+)', log)
    frames = re.findall(r'showinfo[^\n]*?\bn:\s*(\d+)\s+pts:\s*(-?\d+)[^\n]*?\bsar:\s*(\d+)/(\d+)', log)
    prefix = int(first > 0)
    if len(conf) != 1 or len(frames) != count+prefix:
        raise ValueError(f'{label} 的时间基准或帧数无法核实，先渲染固定帧率的检查片')
    num, den, rn, rd = map(int, conf[0])
    if min(num, den, rn, rd) <= 0 or abs(F(rn, rd)-rate) > F(1,1000):
        raise ValueError(f'{label} 帧率报告为 {rn}/{rd}，与要求的 {rate} 不符')
    tick = F(num, den) * rate
    if re.search(r'color_trc:(smpte2084|arib-std-b67|log\d+)',log):
        raise ValueError(f'{label} 请先按序列的色彩管理渲染 SDR 检查片')
    zero = int(frames[0][1])
    prev = None
    for i, values in enumerate(frames[prefix:]):
        n, pts, x, y = map(int, values)
        if x and x != y:
            raise ValueError(f'{label} 不是方形像素，请先渲染到目标画幅')
        t = (pts-zero) * tick
        if n != i+prefix or abs(t-first-i) > F(1,2) or (prev is not None and abs(t-prev-1) > F(1,2)):
            raise ValueError(f'{label} 第 {first+i} 帧时距异常，检查变速、缺帧与时间戳')
        prev = t


def pgm(stream, name, index):
    """Read one lossless single-channel 8-bit FFmpeg imagepipe frame."""
    if stream.readline(16).strip() != b'P5':
        raise ValueError(f'{name} 读不到第 {index} 帧，检查入点、帧数和字层是否有真实 Alpha')
    wh = stream.readline(64).split()
    if len(wh) != 2 or stream.readline(16).strip() != b'255':
        raise ValueError(f'{name} 灰阶帧格式异常')
    w,h = map(int, wh)
    if min(w,h) <= 0 or w*h > 40_000_000:
        raise ValueError('请先渲染常规画幅检查片')
    a = stream.read(w*h)
    if len(a) != w*h:
        raise ValueError(f'{name} 第 {index} 帧未解码完整')
    return np.frombuffer(a, dtype=np.uint8).reshape(h,w)


@contextmanager
def stream(p, overlay):
    src, first, name = (p.layer,p.layer_in,'字层') if overlay else (p.background,p.start,'底片')
    # Do not synthesize opaque alpha for a flattened file. Preserve the full range of alpha.
    # Retain the first PTS for inspection only. Before FFmpeg 8, setpts
    # can replace a valid input rate with 1/0. Trim before selecting to stop early.
    vf = f'trim=end_frame={first+p.frames},'
    if first:
        vf += f"select='eq(n,0)+gte(n,{first})',showinfo=checksum=0,trim=start_frame=1,"
    else:
        vf += 'showinfo=checksum=0,'
    vf += ('alphaextract,scale=in_range=full:out_range=full,' if overlay else 'scale=out_range=full,')+'format=gray'
    cmd = [p.ffmpeg,'-nostdin','-hide_banner','-nostats','-loglevel','info','-xerror','-filter_threads','2']
    if overlay:
        cmd += ['-noauto_conversion_filters']
    cmd += ['-threads','2','-i',str(src.resolve(strict=True)),'-map','0:V:0','-an','-sn','-dn',
            '-vf',vf,'-fps_mode','passthrough','-c:v','pgm','-f','image2pipe','pipe:1']
    with tempfile.TemporaryFile() as err, subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=err) as proc:
        try:
            yield lambda i: pgm(proc.stdout,name,first+i)
            if proc.stdout.read(1) or proc.wait() != 0:
                raise ValueError(f'{name} 解码失败或输出帧数异常')
            err.seek(0)
            check_pts(err.read().decode('utf-8','replace'),first,p.frames,p.fps,name)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def intervals(values):
    out = []
    for _,g in groupby(enumerate(values),lambda x:x[1]-x[0]):
        group = [i for j,i in g]
        out.append([group[0],group[-1]+1])
    return out


def event(seq):
    if not seq:
        return dict(ranges=[],peak_frame=None,peak_pixels=0)
    i = max(seq,key=seq.get)
    return dict(ranges=intervals(seq),peak_frame=i,peak_pixels=seq[i])


class MovingGuard:
    """Test overlay alpha along manually marked boxes, never track a person."""

    def __init__(self, name, marks):
        self.name = name
        self.boxes = marks
        self.keys = sorted(marks)
        self.hits = {}
        self.solid = {}
        self.bright = {}
        self.bright_solid = {}
        self.peak = None
        self.bright_peak = None

    def validate(self, width, height):
        for t, (l, u, r, b) in self.boxes.items():
            if not (0 <= l < r <= width and 0 <= u < b <= height):
                raise ValueError(f'{self.name} 在 F{t} 的框超出底片范围，请按画面像素标注')

    def at(self, f):
        if not self.keys[0] <= f <= self.keys[-1]:
            return None
        if f in self.boxes:
            return self.boxes[f]
        idx = bisect_left(self.keys, f)
        a, b = self.keys[idx-1], self.keys[idx]
        # Interpolate four edges, always round outward for partial pixels.
        return tuple(((b-f)*i + (f-a)*j + (b-a-1 if k >= 2 else 0)) // (b-a)
                     for k, (i,j) in enumerate(zip(self.boxes[a], self.boxes[b])))

    def _peak(self, last, f, left, top, mask):
        # Read opacity from one real pixel. Do not combine separate maxima.
        value = int(mask.max())
        if last is not None and value <= last['alpha']:
            return last
        dy, dx = divmod(int(mask.argmax()), mask.shape[1])
        return dict(frame=f, x=left+dx, y=top+dy, alpha=value, key=f in self.boxes)

    def observe(self, f, ink, threshold, hot=None):
        box = self.at(f)
        if box is None:
            return
        l,t,r,b = box
        area = ink[t:b,l:r]
        if count := int(np.count_nonzero(area)):
            self.hits[f] = count
            self.peak = self._peak(self.peak, f, l, t, area)
            if solid := int(np.count_nonzero(area >= threshold)):
                self.solid[f] = solid
            if hot is None:
                return
            # hot is the intersection of bright background and non-zero alpha.
            here = hot[t:b,l:r]
            if pixels := int(np.count_nonzero(here)):
                self.bright[f] = pixels
                joint = np.where(here, area, 0)
                self.bright_peak = self._peak(self.bright_peak, f, l, t, joint)
                if heavy := int(np.count_nonzero(joint >= threshold)):
                    self.bright_solid[f] = heavy

    def report(self):
        def summarize(samples):
            return dict(**event(samples),
                        key_hits=[f for f in samples if f in self.boxes],
                        interpolated_ranges=intervals(f for f in samples if f not in self.boxes))
        return dict(name=self.name, keys=[[t,*self.boxes[t]] for t in self.keys],
                    checked=[self.keys[0], self.keys[-1]+1],
                    any_alpha=summarize(self.hits), solid=summarize(self.solid),
                    peak_alpha_point=self.peak, bright_under_alpha=summarize(self.bright),
                    bright_under_solid=summarize(self.bright_solid),
                    peak_alpha_on_bright=self.bright_peak)


class UpperGuard(MovingGuard):
    """Which parts of the outgoing real image lose opacity in a two-shot wipe?"""
    def __init__(self,name,marks):
        super().__init__(name,marks)
        self.below, self.entire_below, self.gone = {}, [], []
        self.lowered = []

    def observe(self, f, ink, threshold):
        box=self.at(f)
        if box is None:
            return
        l,t,r,b=box
        tile=ink[t:b,l:r]
        if tile.min()<255:
            self.lowered.append(f)
        count=int(np.count_nonzero(tile<threshold))
        if count:
            self.below[f]=count
            if count==tile.size:
                self.entire_below.append(f)
                if not tile.any():
                    self.gone.append(f)

    def report(self):
        return dict(name=self.name, keys=[[t,*self.boxes[t]] for t in self.keys],
                    checked=[self.keys[0],self.keys[-1]+1],
                    alpha_below_255=intervals(self.lowered),
                    below_threshold=event(self.below),
                    below_key_hits=[f for f in self.below if f in self.boxes],
                    below_interpolated=intervals(f for f in self.below if f not in self.boxes),
                    entire_box_below=intervals(self.entire_below),
                    entire_box_zero=intervals(self.gone))


def moving_guards(rows, start, end, factory=MovingGuard):
    marks = {}
    for name, f, left, top, right, bottom in rows:
        if not (name.isprintable() and name.strip()==name and 1<=len(name)<=80):
            raise ValueError('移动保护框名称用 1 至 80 个可读字符，首尾不留空格')
        values = [f,left,top,right,bottom]
        if not all(re.fullmatch(r'[0-9]{1,10}', str(x)) for x in values):
            raise ValueError('关键帧和保护框像素需用非负整数')
        t, l, u, r, b = map(int, values)
        if not start <= t < end or l >= r or u >= b:
            raise ValueError(f'{name} 的关键帧或框无效，请核对底片帧号及左上右下边界')
        boxes = marks.setdefault(name,{})
        if t in boxes:
            raise ValueError(f'{name} 在 F{t} 有重名保护框，左右手、不同人物请各自命名')
        boxes[t] = (l,u,r,b)
    return [factory(k, v) for k,v in marks.items()]


class AlphaWatch:
    """Track consecutive identical nonempty alpha planes inside a user box."""
    def __init__(self, box):
        l, t, r, b = box
        self.box = box
        self.roi = (slice(t, b), slice(l, r))
        self.visible = []
        self.runs = []

    def observe(self, f, ink, previous):
        tile = ink[self.roi]
        if not tile.any():
            return
        self.visible.append(f)
        if previous is None or not np.array_equal(tile, previous[self.roi]):
            return
        if self.runs and self.runs[-1][1] == f:
            self.runs[-1][1] += 1
        else:
            self.runs.append([f-1, f+1])

    def report(self):
        return dict(box=self.box, visible_ranges=intervals(self.visible), same_alpha_ranges=self.runs)


def near_ink(bg, ink, bright, alpha, margin):
    """Count bright pixels outside solid strokes but inside their square margin."""
    solid = ink >= alpha
    y = np.flatnonzero(solid.any(axis=1))
    if not y.size:
        return 0
    x = np.flatnonzero(solid.any(axis=0))
    h, w = bg.shape
    area = (slice(max(0, y[0]-margin), min(h, y[-1]+margin+1)),
            slice(max(0, x[0]-margin), min(w, x[-1]+margin+1)))
    targets = (bg[area] >= bright) & ~solid[area]
    if not targets.any():
        return 0
    # A box dilation by separable running sums. Clip at the image boundary.
    mask = solid[area]
    for axis in (1, 0):
        total = np.cumsum(mask, axis=axis, dtype=np.int32)
        n = mask.shape[axis]
        high = np.minimum(np.arange(n)+margin, n-1)
        local = np.take(total, high, axis=axis)
        if n > margin+1:
            local.swapaxes(0,axis)[margin+1:] -= total.swapaxes(0,axis)[:-margin-1]
        mask = local > 0
        del total, local
    return int(np.count_nonzero(targets & mask))


def analyze(p):
    margin = getattr(p, 'margin', 0)
    near = {}
    if margin < 0:
        raise ValueError('实笔画周围的检查距离不能为负数')
    if p.fps<=0 or p.frames<1 or min(p.start,p.layer_in)<0:
        raise ValueError('按固定帧率指定非负入点和正帧数')
    if not 1<=p.alpha<=255 or not 1<=p.bright<=255:
        raise ValueError('亮度与透明度阈值须在 1–255 之间')
    if not p.background.is_file() or not p.layer.is_file() or p.background.samefile(p.layer):
        raise ValueError('请选择两个不同的本地文件，分别是无字检查片和相应透明字层')
    start,end = p.start,p.start+p.frames
    for a,b,*_ in p.guard:
        if not start<=a<b<=end:
            raise ValueError('手动保护区间用底片帧号，须落在检查范围内，结束帧不含')
    size = None
    visible,bright,solid,full = {},{},{},[]
    guard = [{} for _ in p.guard]
    paths = moving_guards(getattr(p, 'guard_key', []), start, end)
    upper = moving_guards(getattr(p, 'upper_key', []), start, end, UpperGuard)
    watched = [AlphaWatch(box) for box in getattr(p, "watch", [])]
    previous = None
    with stream(p,False) as picture, stream(p,True) as layer:
        for i in range(p.frames):
            bg, ink = picture(i), layer(i)
            if size is None:
                h,w = bg.shape
                size = (w,h)
                for path in paths+upper:
                    path.validate(w,h)
                if margin > max(size):
                    raise ValueError('检查距离超过画幅，请按底片像素填写 --margin')
                for watch in watched:
                    l,t,r,b = watch.box
                    if not (0<=l<r<=w and 0<=t<b<=h):
                        raise ValueError('观察框须在成片像素范围内，左上包含，右下不含')
                for _,_,l,t,r,b in p.guard:
                    if not (0<=l<r<=w and 0<=t<b<=h):
                        raise ValueError('手动保护框须在成片像素范围内，左上包含，右下不含')
            if bg.shape!=ink.shape or bg.shape[::-1]!=size:
                raise ValueError('画幅不同。请用套好位置与缩放的同尺寸检查片和字层')
            f = i+start
            for path in upper:
                path.observe(f, ink, p.alpha)
            if watched:
                for watch in watched:
                    watch.observe(f, ink, previous)
                previous = ink
            on = ink>0
            n = int(np.count_nonzero(on))
            if not n:
                continue
            visible[f] = n
            hot = (bg>=p.bright) & on
            for path in paths:
                path.observe(f, ink, p.alpha, hot)
            if n==size[0]*size[1]:
                full.append(f)
            if (c:=int(np.count_nonzero(hot))):
                bright[f] = c
                if (d:=int(np.count_nonzero(hot & (ink>=p.alpha)))):
                    solid[f] = d
            if margin and (count:=near_ink(bg,ink,p.bright,p.alpha,margin)):
                near[f] = count
            for j,(lo,hi,l,t,r,b) in enumerate(p.guard):
                if lo<=f<hi and (c:=int(np.count_nonzero(on[t:b,l:r]))):
                    guard[j][f] = c
    if not visible and not upper:
        raise ValueError('这段字层在 8 位 Alpha 下全透明，查字层入点和帧数')
    if len(full)==p.frames and not upper:
        raise ValueError('每帧全幅都有覆盖。请核对是否误用了含底片的合成或全屏蒙版')
    notes = [dict(input=g,**event(q)) for g,q in zip(p.guard,guard)]
    out = dict(fps=str(p.fps),size=size,checked=[start,end],layer=[p.layer_in,p.layer_in+p.frames],
                bright_min=p.bright,solid_alpha_min=p.alpha,visible_ranges=intervals(visible),
                full_frame_ranges=intervals(full),bright_under_alpha=event(bright),bright_under_solid=event(solid),guards=notes,
                note='交叠结果按底片帧号，结束帧不含。先确认两边内容对齐。整幅覆盖先排查全屏罩。灯和衣服也会亮，手动框只查交叠。无命中也要回看暗手、细弧和字距。')
    if margin:
        out['bright_near_solid'] = dict(margin_xy_px=margin, **event(near),
            no_alpha_overlap_ranges=intervals(f for f in near if f not in bright))
        out['note'] += ' 实笔画向上下左右各扩指定像素，含方形角，数框内且未在实笔下的亮点。no_alpha_overlap_ranges 只列本帧没有亮点碰到任何非零 Alpha 的那些。'
    if watched:
        out['alpha_watch'] = [watch.report() for watch in watched]
        out['note'] += ' 观察框只比连续至少两格的非空 8 位 Alpha。相同不保证字已出全、颜色不变或有空读完。'
    if paths:
        out['moving_guards'] = [path.report() for path in paths]
        out['note'] += (' 移动框只查首末标记之间，包含末标记。key_hits 是手工标帧上的交叠，'
                        'interpolated_ranges 是框边线性插值得到的待查范围。每个框的 bright_under_alpha 与 '
                        'bright_under_solid 只统计框内同一像素的亮点与叠层。peak_alpha_point 查框内叠层最浓处，'
                        'peak_alpha_on_bright 只看压到亮点的部分。两者均为底片零基帧和像素，key 表示手工标帧。'
                        '亮点也可能是灯或衣服，暗手还要看 any_alpha。不会跟踪手、识别动作或判定遮挡。')
    if upper:
        out['upper_guards']=[path.report() for path in upper]
        out['upper_review']=(['empty_layer'] if not visible else
                             ['full_frame_throughout'] if len(full)==p.frames else [])
        out['note']+=(' 上层框也用底片帧号。below_threshold 统计上层框内低于阈值的像素，'
                      'entire_box_zero 指整框全透。空层或全程整幅有覆盖，请先核准实拍叠层和入点。'
                      '只查 Alpha，不判断色彩、人体轮廓、混合模式或成片是否清楚。')
    return out


def main():
    cli = argparse.ArgumentParser(description='对照无字 SDR 底片与同画幅透明层，找可能遮挡动作的帧。只读，输出 JSON。')
    cli.add_argument('background',type=Path,help='对齐序列的无字画面，固定帧率、方形像素')
    cli.add_argument('layer',type=Path,help='独立透明层视频，已含实际位置和动效')
    cli.add_argument('--fps',required=True,type=F,help='两个文件共同的固定帧率，如 24000/1001')
    cli.add_argument('--start',type=int,required=True,help='底片要检查的第一帧，文件零基帧号')
    cli.add_argument('--layer-in',type=int,default=0,help='与之对应的字层零基帧号，默认 0')
    cli.add_argument('--frames',type=int,required=True,help='检查多少帧，含字层进退')
    cli.add_argument('--bright',type=int,default=225,help='8 位灰度亮点下限，默认 225')
    cli.add_argument('--alpha',type=int,default=128,help='8 位实笔画 Alpha 下限，默认 128')
    cli.add_argument('--margin',type=int,default=0,metavar='PX',
                     help='查实笔画上下左右各 PX 像素内的亮点，含方形四角，按底片分辨率计，默认 0 不查')
    cli.add_argument('--guard',nargs=6,type=int,action='append',default=[],
                     metavar=('FROM','TO','L','T','R','B'),help='底片起止帧和左上右下像素，结束帧与右下边不含。可重复')
    cli.add_argument('--guard-key',nargs=6,action='append',default=[],
                     metavar=('NAME','FRAME','L','T','R','B'),
                     help='查框内叠层与亮点交叠的帧和像素位置。同名框之间直线插值，末帧也查。用底片整数帧号，右下边不含。可重复')
    cli.add_argument('--upper-key',nargs=6,action='append',default=[],
                     metavar=('NAME','FRAME','L','T','R','B'),
                     help='上层也有实拍人物时，查哪些帧在框内退透。仍用底片帧号，标注格式同 --guard-key')
    cli.add_argument('--watch',nargs=4,type=int,action='append',default=[],
                     metavar=('L','T','R','B'),help='观察字区连续相同的 8 位 Alpha，左上包含，右下不含。可重复')
    cli.add_argument('--ffmpeg',default='ffmpeg')
    try:
        opt = cli.parse_args()
        if np is None:
            cli.error('逐帧像素检查需要 NumPy')
        # Pipe safely to legacy Windows code pages without dropping names.
        escape=(sys.stdout.encoding or '').lower() not in ('utf-8','utf8','utf-8-sig')
        print(json.dumps(analyze(opt),ensure_ascii=escape,indent=2))
    except (ValueError,OSError,ArithmeticError) as exc:
        cli.error(str(exc))


if __name__=='__main__':
    main()

