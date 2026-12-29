"""Plan disjoint sheets. Render only with an explicit new output directory."""
import argparse
from fractions import Fraction
import json
import math
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory

import frames


def regions(total, focus):
    """Include a guard picture on each side. Absorb gaps too short for a sheet."""
    dense = []
    for a, b in sorted(focus):
        if not 0 <= a < b <= total:
            raise ValueError('重点区间必须满足 0 <= IN < OUT <= total')
        lo = 0 if a <= 3 else a-1
        hi = total if b >= total-3 else b+1
        if dense and lo <= dense[-1][1]+2:
            dense[-1][1] = max(hi, dense[-1][1])
        else:
            dense.append([lo, hi])
    cursor = 0
    for lo, hi in dense:
        if cursor < lo:
            yield cursor, lo, False
        yield lo, hi, True
        cursor = hi
    if cursor < total:
        yield cursor, total, False


def plan(total, fps, span, focus, video=None):
    if total < 1 or span < 6:
        raise ValueError('总帧数至少 1，稀疏分段长度至少 6 帧')
    frames.timecode(0, fps)
    sheets, samples = [], []
    for lo, hi, every in regions(total, focus):
        limit = 36 if every else span
        count = (hi-lo+limit-1)//limit
        if count+len(sheets) > 10000:
            raise ValueError('计划超过一万张，请增大 --span 或缩短重点区间')
        # Balance chunks so a final 1-2 frames never need their own interior sheet.
        for j in range(count):
            left = lo + (hi-lo)*j//count
            right = lo + (hi-lo)*(j+1)//count
            # frames.py itself samples one picture before and after its interval.
            start = left + int(left > 0)
            end = right - int(right < total)
            ids = frames.positions(start, start, end, total, every)
            samples.extend(ids)
            tc = frames.timecode(start, fps)
            row = dict(range=[left,right], every=every, timecode=tc, length=end-start,
                       sheet_frames=ids)
            if video is not None:
                row['argv'] = [sys.executable, str(Path(frames.__file__).resolve()), tc,
                    '--fps', str(fps), '--anchor', 'start', '--total', str(total),
                    '--length', str(end-start), '--video', str(Path(video).resolve()),
                    '--sheet', f'check_{left:06d}_{right:06d}.png', '--labels']
                if every:
                    row['argv'].append('--every')
            sheets.append(row)
    return dict(total=total, fps=str(fps), span=span, focus=focus,
                sample_count=len(samples), samples=samples, sheets=sheets,
                note='零基、含头不含尾。重点两侧各留一帧，邻近不足三帧的空隙并入逐帧区。'
                     '其余分段最多九格。range 含边界抽样帧，length 已扣除脚本自动补的前后帧。'
                     '只列计划，未读视频。argv 可交 subprocess.run 执行，需同帧率 CFR、FFmpeg、'
                     'Pillow 10.1+ 和未占用的输出文件名。CUE 仅为每张图的定位帧。')


def combined(p, result, directory):
    """Decode the ordered union once. Verify each page against source frame zero."""
    ids, sheets = result['samples'], result['sheets']
    fps = Fraction(p.fps)
    count = len(sheets)
    expr = '+'.join(f'eq(n,{i})' for i in ids)
    graph = [f"[0:V:0]trim=end_frame={ids[-1]+1},select='{expr}',showinfo=checksum=0,"
             f"scale=420:-2,setsar=1,format=rgba,split={count}" +
             ''.join(f'[s{k}]' for k in range(count))]
    outputs, pages = [], []
    offset = 0
    for k, sheet in enumerate(sheets):
        page = sheet['sheet_frames']
        cols = min(6, math.ceil(math.sqrt(len(page))))
        rows = (len(page)+cols-1)//cols
        stop = offset + len(page)
        graph.append(f'[s{k}]trim=start_frame={offset}:end_frame={stop},setpts=PTS-STARTPTS,'
                     f'tile={cols}x{rows}:nb_frames={len(page)}:color=black,split[b{k}][t{k}];'
                     f'[b{k}]format=rgb24,lutrgb=r=12:g=20:b=30[g{k}];'
                     f'[g{k}][t{k}]overlay=alpha=straight:format=rgb:shortest=1[o{k}]')
        raw = directory / f'raw{k}.png'
        outputs.extend(['-map', f'[o{k}]', '-frames:v','1','-threads','1','-c:v','png',
                        '-f','image2','-update','1',str(raw)])
        pages.append((sheet,raw,cols,rows,offset,stop))
        offset = stop
    cmd = [p.ffmpeg, '-nostdin','-nostats','-hide_banner','-n','-threads','3',
           '-i',str(Path(p.video).resolve()),'-filter_complex_threads','2',
           '-filter_complex',';'.join(graph), *outputs]
    task = subprocess.run(cmd, capture_output=True)
    if task.returncode:
        raise ValueError(task.stderr.decode('utf8','replace')[-600:])
    ticks, pts = frames.read_timing(task.stderr.decode('utf8','replace'), fps)
    if len(pts) != len(ids) or ids[0] != 0:
        raise ValueError('合并取图帧数或原点不符')
    for sheet, raw, cols, rows, start, stop in pages:
        page = sheet['sheet_frames']
        stamps = ([pts[0]] if start else []) + pts[start:stop]
        frames.check_timing(ticks, stamps, int(start != 0), page)
        cue = frames.frame(sheet['timecode'],fps)
        args = sheet['argv']
        path = directory / Path(args[args.index('--sheet')+1]).name
        opts = argparse.Namespace(labels=True, sheet=path)
        frames.save_sheet(opts,page,cue,cue,cue+sheet['length'],cols,rows,True,raw.read_bytes())


def main():
    parser = argparse.ArgumentParser(description='按帧规划全片稀疏图与重点逐帧图，默认只列计划。')
    parser.add_argument('--total', type=int, required=True, help='全片帧数')
    parser.add_argument('--fps', required=True, help='整数或精确分数，如 60000/1001')
    parser.add_argument('--span', type=int, default=120, help='稀疏区每张图最多跨多少帧，默认 120')
    parser.add_argument('--focus', type=int, nargs=2, metavar=('IN','OUT'), action='append',
                        default=[], help='重点区间，零基、含头不含尾，可重复')
    parser.add_argument('--video', help='本地恒定帧率视频，默认只列参数')
    parser.add_argument('--out-dir', type=Path, help='指定未占用目录才执行取图，生成清单')
    parser.add_argument('--ffmpeg', default='ffmpeg', help='取图时使用的 FFmpeg')
    p = parser.parse_args()
    try:
        result = plan(p.total, Fraction(p.fps), p.span, p.focus, p.video)
        if p.out_dir:
            if not p.video or not Path(p.video).is_file():
                raise ValueError('取图需要本地 --video')
            p.out_dir.mkdir()
            sheets = result['sheets']
            for sheet in sheets:
                cmd = sheet['argv']
                cmd[1:1] = ['-B','-X','utf8']
                cmd[cmd.index('--sheet')+1] = str((p.out_dir/cmd[cmd.index('--sheet')+1]).resolve())
                cmd.extend(['--ffmpeg',p.ffmpeg])
            # Bound filter graph size and memory. Failed runs only leave temporary pages.
            result['mode'] = 'individual'
            if 2 <= len(sheets) <= 20 and len(result['samples']) <= 360:
                with TemporaryDirectory(dir=p.out_dir) as tmp:
                    try:
                        combined(p,result,Path(tmp))
                    except (ValueError, OSError, ArithmeticError) as exc:
                        result['fallback'] = str(exc)[-600:]
                    else:
                        for sheet in sheets:
                            cmd = sheet['argv']
                            path = Path(cmd[cmd.index('--sheet')+1])
                            with path.open('xb') as dest:
                                dest.write((Path(tmp)/path.name).read_bytes())
                        result['mode'] = 'combined'
            for sheet in sheets if result['mode'] == 'individual' else []:
                cmd = sheet['argv']
                task = subprocess.run(cmd, capture_output=True, encoding='utf8',errors='replace')
                if task.returncode:
                    raise ValueError(task.stderr[-800:])
                if json.loads(task.stdout).get('sheet_frames') != sheet['sheet_frames']:
                    raise ValueError('实际帧号与计划不同，请核对时基')
            result['note']='抽帧完成，帧号已逐图核对。仍须检查原速实拍。'
            dest=p.out_dir/'sheets.json'
            dest.write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
            result=dict(manifest=str(dest.resolve()),sheets=len(result['sheets']),sample_count=result['sample_count'])
    except (ValueError, ArithmeticError, OSError) as e:
        parser.error(str(e))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
