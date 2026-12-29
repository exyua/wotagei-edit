"""Plan and check simultaneous actions in a group performance. Python 3.10+.

Frames are zero-based on ONE sequence, with the end excluded. Mark only the
actions which have to be readable. Use --seen or --blocked for what you have
actually inspected in the final composite. Track geometry never proves this.

Example: python scripts/ensemble.py --need wing 92 109 --need lead 100 128
         --seen wing 92 106 --blocked wing 106 109 --seen lead 100 128
Optional CSV header: kind,key,start,end   (kind: need, seen, blocked, effect)
Optional --expect KEY or --roster local.txt lists required keys independently.
Add --origin 01:00:00:00 --fps 25 for sequence timecode inputs and notes.
With --project, the saved sequence supplies the rate. Enter its actual origin.
No media is read or written. No project is opened unless --project is supplied.
"""
import argparse
from collections import Counter, defaultdict
import csv
from fractions import Fraction
import io
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
import zlib

KINDS = ('need', 'seen', 'blocked', 'effect')


def check(ok, message):
    if not ok:
        raise ValueError(message)


def frame(v):
    check(re.fullmatch(r'[0-9]{1,10}', str(v)), '请用序列零基整数帧，结束帧不含在内')
    return int(v)


def fps_arg(text):
    if not re.fullmatch(r'[0-9]{1,8}(?:/[0-9]{1,8})?',text):
        raise argparse.ArgumentTypeError('帧率用整数或精确分数，如 25 或 24000/1001')
    try:
        return Fraction(text)
    except (ZeroDivisionError,ValueError) as exc:
        raise argparse.ArgumentTypeError('请核对帧率的分母') from exc


def table(path):
    p = Path(path)
    check(p.suffix.lower()=='.csv' and not str(p).startswith(('//','\\\\'))
          and not p.is_symlink() and not str(p.resolve()).startswith(('//','\\\\'))
          and p.is_file(), '请选择本地 UTF-8 CSV')
    with p.open('rb') as f:
        raw=f.read(1024*1024+1)
    check(len(raw)<=1024*1024, '表格超过 1 MiB，请按曲段拆分')
    it=csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    check(next(it,[])==['kind','key','start','end'], '首行应为 kind,key,start,end')
    for row in it:
        if not row:
            continue
        check(len(row)==4, f'CSV 第 {it.line_num} 行应有四列')
        yield tuple(row)


def project_ranges(file, sequence, bodies, overlays):
    """Use saved geometry only to locate material for review."""
    import timeline
    snap=timeline.extract(timeline.read_project(file),sequence,include_transitions=True)
    u=snap['unit']
    length=(snap['video_end']+u-1)//u
    check(not set(bodies)&set(overlays), '动作轨和叠层轨要分开指定')
    sections=[]
    cuts=defaultdict(set)
    def intersecting(obj):
        return obj['start']//u, (obj['end']+u-1)//u
    for name in sorted(set(bodies+overlays)):
        check(re.fullmatch(r'V[1-9][0-9]*',name) and name in snap['tracks'],
              '请用序列中存在的视频轨，如 V1')
        rows=snap['tracks'][name]
        if name in bodies:
            check(rows,'指定的动作轨为空，请核对轨号')
        for i,c in enumerate(rows,1):
            if name in overlays:
                sections.append(('effect',f'{name}.{i}',*intersecting(c)))
            else:
                for field in ('start','end'):
                    mark,sub=divmod(c[field],u)
                    if sub:
                        sections.append(('effect',f'{name} subframe',mark,mark+1))
                    if 0<mark<length:
                        cuts[mark].add(name)
        for i,c in enumerate(snap['transition_items'].get(name,()),1):
            lo,hi=intersecting(c)
            if lo<length:
                sections.append(('effect',f'{name}.T{i}',lo,min(hi,length)))
    # This is a union of item spans on the selected tracks. A title, mask,
    # disabled clip or a baked black frame can change the final picture.
    gaps=[]
    cursor=0
    for start,end in sorted((c['start'],c['end']) for name in set(bodies)
                            for c in snap['tracks'][name]):
        if start>cursor:
            gaps.append([timeline.measure(cursor,u),timeline.measure(start,u)])
        cursor=max(cursor,end)
    if cursor<snap['video_end']:
        gaps.append([timeline.measure(cursor,u),timeline.measure(snap['video_end'],u)])
    return length,sections,cuts,gaps,Fraction(timeline.SECOND,u)


def append_span(rows,a,b,**fields):
    if rows and rows[-1]['end']==a and all(rows[-1][k]==v for k,v in fields.items()):
        rows[-1]['end']=b
    else:
        rows.append(dict(start=a,end=b,**fields))


def roster_file(path):
    """One exact key per line, independent of the annotations from the edit."""
    p=Path(path)
    check(p.suffix.lower()=='.txt' and not str(p).startswith(('//',chr(92)*2))
          and not p.is_symlink() and not str(p.resolve()).startswith(('//',chr(92)*2))
          and p.is_file(),'请提供本地 UTF-8 名单文本文件，每行一个代号')
    with p.open('rb') as src:
        raw=src.read(1048577)
    check(len(raw)<=1048576,'名单超过 1 MiB，请分段核对')
    keys=[s for s in raw.decode('utf-8-sig').splitlines() if s.strip()]
    check(keys,'名单中没有可用代号')
    return keys


def valid_key(key):
    check(isinstance(key,str) and key.strip()==key and key.isprintable() and 1<=len(key)<=80,
          '名称请用 1 至 80 个可读字符，去掉首尾空格')


def analyze(rows,total=None,cuts=None,expected=()):
    """Sweep interval endpoints. Duplicate observations do not cancel each other."""
    events=defaultdict(list)
    declared=defaultdict(set)
    ledger={}
    last_seen={}
    for key in expected:
        valid_key(key)
        check(key not in ledger,'名单里有重复代号。同名者请按队伍或位置区分')
        check(len(ledger)<4096,'要核对的名单超过 4096 项，请分段核对')
        ledger[key]=dict(required=0, seen=0, blocked=0, conflict=0, unverified=0,
                         longest_seen=None)
    first_need,last_need=float('inf'),-1
    if total is not None:
        total=frame(total)
        check(total>0,'序列总帧数应大于零')
    for idx,(kind,key,left,right) in enumerate(rows,1):
        check(idx<=4096,'标注或叠层过多，请分段检查')
        check(kind in KINDS,'kind 只接受 need、seen、blocked、effect')
        valid_key(key)
        start,end=frame(left),frame(right)
        check(start<end and (total is None or end<=total),'检查标注起止，结束帧号可等于视频总帧数')
        declared[kind].add(key)
        if kind=='need':
            first_need=min(first_need,start)
            last_need=max(last_need,end)
        events[start].append((kind,key,1))
        events[end].append((kind,key,-1))
    check(declared['need'] or ledger,'请至少标一个必须看清的动作区间或提供应出场名单')
    check(not ((declared['seen'] | declared['blocked'])-declared['need']),
          'seen 或 blocked 里有未在 need 声明的动作名，请核对拼写')
    for f in cuts or {}:
        events[f]
    active={kind:Counter() for kind in KINDS}
    joint,review,edits,notes,between=[],[],[],[],[]
    times=sorted(events)
    workload=0
    for j,a in enumerate(times):
        prior=set(active['need']) if cuts and a in cuts else None
        for kind,key,delta in events[a]:
            active[kind][key]+=delta
            if not active[kind][key]:
                del active[kind][key]
        need=set(active['need'])
        if prior is not None and (prior or need):
            edits.append(dict(frame=a,tracks=sorted(cuts[a]),subjects_before=sorted(prior),
                              subjects_after=sorted(need)))
        if j+1==len(times):
            continue
        b=times[j+1]
        workload+=len(need)+len(active['effect'])+len(active['blocked'])
        check(workload<=100000,'同时标记的组和叠层过多，请按段检查')
        duplicate=sorted(k for k,v in active['need'].items() if v>1)
        outside=sorted(set(active['blocked'])-need)
        if duplicate or outside:
            append_span(notes,a,b,overlapping_key=duplicate,blocked_outside_need=outside)
        if not need:
            # Reviewing only the composite may omit the entire masked interval.
            # Ignore unmarked titles outside the span selected for analysis.
            if first_need<a and b<last_need and active['effect']:
                append_span(between,a,b,effects=sorted(active['effect']))
            continue
        if len(need)>1:
            append_span(joint,a,b,subjects=sorted(need))
        seen=need.intersection(active['seen'])
        blocked=need.intersection(active['blocked'])
        unknown=need-seen-blocked
        if ledger:
            for key in need:
                if key not in ledger:
                    continue
                entry=ledger[key]
                status=('conflict' if key in seen and key in blocked else
                        'seen' if key in seen else 'blocked' if key in blocked else 'unverified')
                entry['required']+=b-a
                entry[status]+=b-a
                if status=='seen':
                    start,stop=last_seen.get(key,(a,a))
                    span=(start if stop==a else a,b)
                    last_seen[key]=span
                    prev=entry['longest_seen']
                    if prev is None or b-span[0]>prev[1]-prev[0]:
                        entry['longest_seen']=list(span)
        effects=sorted(active['effect'])
        if unknown or blocked or effects:
            append_span(review,a,b,required=sorted(need),unverified=sorted(unknown),
                        blocked=sorted(blocked-seen),conflict=sorted(blocked&seen),effects=effects)
    result=dict(simultaneous=joint,review=review,edit_boundaries=edits,check_annotations=notes,
                effects_between_needs=between,
                scope='按标注核对，区间右端不含。未核实不等于被挡。转场和叠层只提示回看。'
                      'effects_between_needs 提醒查两段必看标注之间的叠层，回原片确认是否漏标。'
                      'check_annotations 提醒核对同名动作重叠、受阻标记超出必看范围的情况。'
                      '空清单也不能证明源片连续、人物完整、节拍正确或声音同步。')
    if ledger:
        result['roster']=dict(
            missing_need=[key for key in ledger if not ledger[key]['required']],
            other_keys=sorted(declared['need']-ledger.keys()),
            by_key=ledger,
            note='只按代号精确核对人工标注。missing_need 是没标必看区间，不能据此认定本人缺席。'
                 '同一代号取区间并集，冲突不计入看清。longest_seen 是必看范围内连续看清的最长一段，'
                 '右端不含。不同代号可同框。名单、身体轮廓和单帧亮棒都不能证明整招看清。')
    return result


class CueClock:
    """Sequence display time and relative frame counts have different origins."""
    def __init__(self, rate, origin):
        import frames
        check(rate is not None, '用 --fps 指明序列帧率，或用 --project 读取已保存的序列')
        check(re.fullmatch(r'[0-9]{2,6}:[0-9]{2}:[0-9]{2}[:;][0-9]{2,3}',origin),
              '请填写序列第一帧的显示时码，如 01:00:00:00')
        self.rate=rate
        self.drop=';' in origin
        frames.timecode(0,rate,self.drop)
        self.zero=frames.frame(origin,rate)

    def position(self, value):
        if ':' not in str(value):
            return frame(value)
        import frames
        check(len(value)<=16 and (';' in value)==self.drop,
              '时间码和序列起点的格式不一致，请核对是否使用丢帧')
        pos=frames.frame(value,self.rate)-self.zero
        check(pos>=0, '时码早于序列起点，核对序列与素材时码')
        return frame(pos)

    def display(self, pos):
        import frames
        return frames.timecode(self.zero+pos,self.rate,self.drop)

    def notes(self, report):
        """Consolidate questions at identical spans. Never mark a clip as verified."""
        groups=defaultdict(list)
        def add(row,title,values):
            if values:
                groups[(row['start'],row['end'])].append(title+' · '+'、'.join(values))
        for row in report['simultaneous']:
            add(row,'同时看',row['subjects'])
        for row in report['review']:
            for key,title in (('conflict','标注冲突'),('blocked','看不清'),
                              ('unverified','待看'),('effects','转场或叠层')):
                add(row,title,row[key])
        for row in report['check_annotations']:
            add(row,'同名重叠',row['overlapping_key'])
            add(row,'受阻标记在范围外',row['blocked_outside_need'])
        for row in report.get('effects_between_needs',()):
            add(row,'标注之间有叠层，回原片查起收',row['effects'])
        for row in report['edit_boundaries']:
            pos=row['frame']
            old='、'.join(row['subjects_before']) or '未标'
            new='、'.join(row['subjects_after']) or '未标'
            groups[(pos,pos+1)].append('轨道边界 '+'、'.join(row['tracks'])+' · '+old+' → '+new)
        result=[]
        for (start,end),lines in sorted(groups.items()):
            result.append(dict(start=start,end_exclusive=end,duration_frames=end-start,
                               first_tc=self.display(start),last_tc=self.display(end-1),
                               notes=lines))
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter,
                              allow_abbrev=False)
    for kind,label in zip(KINDS,['必须看清','已确认看清','已确认看不清','需检查的特效或字幕']):
        p.add_argument('--'+kind,nargs=3,metavar=('KEY','START','END'),action='append',default=[],help=label+'，可重复')
    p.add_argument('--table',type=Path,help='本地 UTF-8 CSV，可和命令行标注一起用')
    p.add_argument('--expect',metavar='KEY',action='append',default=[],
                   help='要保留的组、人物或动作代号，按完整名称核对标注，可重复给不同项')
    p.add_argument('--roster',type=Path,help='可选，独立的 UTF-8 名单 .txt，每行一个唯一代号')
    p.add_argument('--total',type=int,help='序列总帧数，和 --project 二选一')
    p.add_argument('--origin',help='序列第一帧显示时码。启用时码输入及逐段回看备注，丢帧用分号')
    p.add_argument('--fps',type=fps_arg,help='配合 --origin，用整数或 24000/1001 等精确帧率。工程会自动提供帧率')
    p.add_argument('--project',type=Path,help='可选，只读支持的已存 PR 工程，检查剪口和转场')
    p.add_argument('--sequence',help='工程中的完整序列名')
    p.add_argument('--body',nargs='+',help='动作视频轨，默认 V1。仅在指定 --project 时使用')
    p.add_argument('--overlay',nargs='+',help='要核对的叠层视频轨，如 V4 V7。默认不选')
    a=p.parse_args()
    try:
        rows=[]
        if a.table:
            for row in table(a.table):
                rows.append(row)
                check(len(rows)<=4096,'最多 4096 条，请分段检查')
        rows.extend((kind,*x) for kind in KINDS for x in getattr(a,kind))
        cuts={}
        tracks=None
        if a.project:
            check(a.total is None,'使用工程时从序列读取总帧数')
            tracks={'body':a.body or ['V1'],'overlay':a.overlay or []}
            a.total,fx,cuts,gaps,rate=project_ranges(a.project,a.sequence,tracks['body'],tracks['overlay'])
            check(a.fps is None or a.fps==rate,'帧率与所选工程序列不符，请核对')
            a.fps=rate
            rows.extend(fx)
        else:
            check(a.sequence is None and not a.body and not a.overlay,'选序列或选轨需要 --project')
            check(a.origin is not None or a.fps is None,'显示时码还需指明序列的 --origin')
        if a.origin is not None:
            clock=CueClock(a.fps,a.origin)
            rows=[(kind,key,clock.position(x),clock.position(y)) for kind,key,x,y in rows]
        elif any(':' in str(v) for row in rows for v in row[2:]):
            raise ValueError('输入时码请加 --origin 和 --fps，已选工程会读取帧率')
        expected=(roster_file(a.roster) if a.roster else [])+a.expect
        data=analyze(rows,a.total,cuts,expected)
        if tracks:
            data['checked_tracks']=tracks
            data['total']=a.total
            data['body_gaps']=gaps
            data['body_note']=('所选动作轨同时没有剪辑的区间，查到视频轨最末端。'
                               '这不代表画面落黑。请回看其他轨道、成片及是否有意留白。')
        if a.origin is not None:
            data['sequence_clock']=dict(fps=str(a.fps),origin=clock.display(0),drop=clock.drop)
            data['cues']=clock.notes(data)
            data['cue_note']=('供人工回看，未向工程写入。first_tc 至 last_tc 包含两端，'
                              'end_exclusive 仍为下一帧。轨道边界查前后两侧。'
                              '仅列标注相关备注，动作轨空档另见 body_gaps。时码跨日不回零。')
        # Pipe safely to legacy Windows code pages without dropping names.
        escape=(sys.stdout.encoding or '').lower() not in ('utf-8','utf8','utf-8-sig')
        print(json.dumps(data,ensure_ascii=escape,indent=2))
    except ImportError:
        p.error('请把 frames.py 和 timeline.py 留在 scripts 同一个目录')
    except UnicodeEncodeError:
        p.error('当前终端无法显示这些文字，请在 Python 命令中加入 -X utf8')
    except (UnicodeDecodeError,csv.Error):
        p.error('请核对名单或表格的 UTF-8 编码、CSV 列数和引号')
    except ValueError as e:
        p.error(str(e))
    except (OSError,ET.ParseError,EOFError,zlib.error,OverflowError,RecursionError,LookupError):
        p.error('未能读取本地文件，请检查表格或回到 PR 核验')


if __name__=='__main__':
    main()
