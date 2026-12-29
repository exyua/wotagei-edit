"""Read-only list of cuts in a supported, saved Premiere project. Python 3.10+.
Only the explicit .prproj is opened. No Adobe connection or external media reads.
Track membership cannot prove visibility, playback speed, source sync or audibility.
"""
import argparse
from fractions import Fraction
from bisect import bisect_right
import gzip
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
import zlib

SECOND = 254016000000
CAP = 64 * 1024 * 1024


def check(condition, note='工程结构不在已测范围，请在 PR 内核对'):
    if not condition:
        raise ValueError(note)


class Builder(ET.TreeBuilder):
    def doctype(self, *args):
        raise ValueError('不读取带 DTD 的文件')


def read_project(arg):
    p = Path(arg)
    check(p.suffix.lower()=='.prproj' and '://' not in str(arg)
          and not str(p).startswith(('//','\\\\')), '请选择本地保存的 .prproj')
    check(p.is_file() and not p.is_symlink() and not str(p.resolve()).startswith(('//','\\\\')),
          '找不到本地工程文件')
    stamp = lambda: (p.stat().st_size, p.stat().st_mtime_ns)
    before = stamp()
    check(0 < before[0] <= CAP, '文件为空或超过 64 MiB 的检查范围')
    with p.open('rb') as f:
        header = f.read(2)
        f.seek(0)
        if header == b'\x1f\x8b':
            with gzip.GzipFile(fileobj=f, mode='rb') as stream:
                data = stream.read(CAP+1)
        else:
            data = f.read(CAP+1)
    check(stamp()==before and 0 < len(data) <= CAP, '保存期间有改动，或解压后超过 64 MiB')
    root = ET.fromstring(data, parser=ET.XMLParser(target=Builder()))
    check(root.tag=='PremiereData' and root.get('Version')=='3', '未验证的工程结构，改用 PR 内回读')
    return root


def resolve_map(root):
    table = {}
    for el in root:
        for key in ('ObjectID', 'ObjectUID'):
            name = el.get(key)
            if name is not None:
                check((key, name) not in table, '重复的对象引用')
                table[key, name] = el
    def resolve(link):
        check(link is not None, '缺少片段关联')
        keys = [(dst,link.get(src)) for src,dst in [('ObjectRef','ObjectID'),('ObjectURef','ObjectUID')]
                if src in link.attrib]
        check(len(keys)==1 and keys[0] in table, '无法解析轨道引用')
        return table[keys[0]]
    return resolve


def sequences(root):
    return [e for e in root.findall('Sequence') if e.find('TrackGroups') is not None]


def num(t, default=None):
    if t is None and default is not None:
        return default
    check(t is not None and re.fullmatch('-?[0-9]{1,19}',t), '遇到未支持的时值')
    n = int(t)
    check(abs(n) < 1 << 62, '缺少有效入出点')
    return n


def record(link, kind, resolve):
    item = resolve(link)
    check(item.tag == kind+'ClipTrackItem')
    row = item.find('ClipTrackItem')
    check(row is not None)
    sub = resolve(row.find('SubClip'))
    clipobj = resolve(sub.find('Clip'))
    clip = clipobj.find('Clip')
    check(clip is not None and clipobj.tag == kind+'Clip')
    first = num(row.findtext('TrackItem/Start'),0)
    last = num(row.findtext('TrackItem/End'))
    check(0 <= first < last, '片段区间无效')
    start = num(clip.findtext('InPoint'),0)
    stop = num(clip.findtext('OutPoint'))
    source = resolve(clip.find('Source'))
    check(source.tag==kind+'MediaSource','有嵌套或特殊源，改用 PR 检查此序列')
    media = resolve(source.find('MediaSource/Media'))
    check(media.tag=='Media')
    # Premiere can save a former path and a relinked path in the same record.
    # Compare both as strings. Do not resolve, open or emit the actual paths.
    paths = tuple((media.findtext(k) or '').replace('\\','/')
                  for k in ('FilePath','ActualMediaFilePath','RelativePath'))
    key = next((x for x in paths if x), None)
    check(key, '缺少文件引用，无法比较媒体')
    label = re.split(r'[\\/]', key)[-1].split('?')[0][:125]
    unit = None
    if kind == 'Video':
        stream = resolve(media.find('VideoStream'))
        check(stream.tag=='VideoStream')
        unit = num(stream.findtext('FrameRate'))
        check(0 < unit <= SECOND*10, '未读到可用视频时间基准')
    return dict(start=first,end=last,ip=start,op=stop,unit=unit,label=label,
                ref=key,paths=paths,equal_span=(stop-start==last-first))


def conflicting(c):
    """Two different path fields require a check of the actual link in PR."""
    return len(set(filter(None, c.get('paths', ())[:2]))) > 1


def transition_record(link, kind, resolve):
    """Saved transition bounds. Handles are not visible source frames by default."""
    item = resolve(link)
    check(item.tag == kind+'TransitionTrackItem', '转场结构未验证，请在 PR 内核对')
    row = item.find('TransitionTrackItem')
    check(row is not None and row.find('TrackItem') is not None, '转场没有可读的区间')
    start = num(row.findtext('TrackItem/Start'), 0)
    end = num(row.findtext('TrackItem/End'))
    check(0 <= start < end, '转场区间无效，请在 PR 内核对')
    def flag(name):
        v = row.findtext(name)
        check(v in (None, 'true', 'false'), '转场方向未验证，请在 PR 内核对')
        return None if v is None else v == 'true'
    effect = row.findtext('MatchName') or row.findtext('DisplayName')
    return dict(start=start, end=end, effect=effect, label=row.findtext('DisplayName'),
                alignment=row.findtext('Alignment'), outgoing=flag('HasOutgoingClip'),
                incoming=flag('HasIncomingClip'))


def extract(root, choice=None, include_transitions=False):
    selected = [s for s in sequences(root) if choice is None or s.findtext('Name')==choice]
    check(len(selected)==1,'需要唯一序列。先用 --list 核对，再用 --sequence 指定完整名称')
    resolve = resolve_map(root)
    groups = {}
    for el in selected[0].findall('TrackGroups/TrackGroup/Second'):
        group = resolve(el)
        if group.tag in ('VideoTrackGroup','AudioTrackGroup'):
            check(group.tag not in groups)
            groups[group.tag] = group
        else:
            check(group.tag == 'DataTrackGroup')
    check('VideoTrackGroup' in groups)
    unit = num(groups['VideoTrackGroup'].findtext('TrackGroup/FrameRate'))
    check(0 < unit <= SECOND*10)
    tracks, transitions, ranges = {}, {}, {}
    for group, g in groups.items():
        kind = group[:5]
        for ref in g.findall('TrackGroup/Tracks/Track'):
            index = num(ref.get('Index'))
            name = kind[0]+str(index+1)
            check(0 <= index < 2048 and name not in tracks)
            track = resolve(ref)
            check(track.tag==kind+'ClipTrack' and track.find('ClipTrack/ClipItems') is not None)
            check(num(track.findtext('ClipTrack/Track/Index'),0)==index,'轨道序号不一致')
            container = track.find('ClipTrack/ClipItems/TrackItems')
            entries = [] if container is None else list(container)
            check(all(el.tag=='TrackItem' for el in entries))
            items = [record(el,kind,resolve) for el in entries]
            tracks[name] = sorted(items,key=lambda c:(c['start'],c['end']))
            fx = track.findall('ClipTrack/TransitionItems/TrackItems/*')
            if fx:
                transitions[name] = len(fx)
                if include_transitions:
                    items = [transition_record(el,kind,resolve) for el in fx]
                    ranges[name] = sorted(items,key=lambda c:(c['start'],c['end']))
    last = max((c['end'] for k,items in tracks.items() if k.startswith('V') for c in items), default=0)
    check(last>0, '没有可读的视频剪辑')
    rect=groups['VideoTrackGroup'].findtext('FrameRect')
    check(rect is None or re.fullmatch(r'-?\d{1,9}(?:,-?\d{1,9}){3}',rect), '未识别的帧尺寸')
    result = dict(unit=unit, video_end=last, rect=rect,
                  tracks=tracks, transitions=transitions)
    if include_transitions:
        result['transition_items'] = ranges
    return result


def measure(ticks, scale):
    q, r = divmod(ticks,scale)
    return str(Fraction(ticks,scale)) if r else q


def music(snap, key):
    check(re.fullmatch(r'A[1-9]\d*',key) and key in snap['tracks'], '请指定存在的音乐轨，如 A1')
    items = snap['tracks'][key]
    issues = []
    def add(t, what):
        issues.append([measure(t,snap['unit']),what])
    if not items:
        add(0,'empty_track')
    for i, d in enumerate(items):
        if conflicting(d):
            add(d['start'],'verify_media_link_in_PR')
        if not d['equal_span']:
            add(d['start'],'duration_differs')
        prev_end = items[i-1]['end'] if i else 0
        if d['start']!=prev_end:
            add(min(d['start'],prev_end),'gap' if d['start']>prev_end else 'overlap')
        if i:
            prev = items[i-1]
            if d['ref']!=prev['ref'] or d.get('paths')!=prev.get('paths'):
                add(d['start'],'reference_changes')
            elif d['ip']!=prev['op']:
                add(d['start'],'source_jump')
    if items and items[-1]['end']!=snap['video_end']:
        add(items[-1]['end'],'music_and_video_ends_differ')
    if key in snap['transitions']:
        add(0,'check_audio_transitions_in_PR')
    return dict(track=key,cuts_to_check=issues,
                other_audio_tracks=[k for k,v in snap['tracks'].items() if k.startswith('A') and k!=key and v])


def comparison(old,new):
    changed, same, links = [], [], []
    for track in sorted(old['tracks'].keys()|new['tracks'].keys()):
        cols = ('start','end','ip','op','ref','paths','unit')
        a,b = old['tracks'].get(track), new['tracks'].get(track)
        if a is None or b is None:
            changed.append([track,'track_added' if a is None else 'track_removed'])
            continue
        diff = []
        if len(a)!=len(b):
            diff.append('count')
        for col in cols:
            if [r.get(col) for r in a]!=[r.get(col) for r in b]:
                diff.append(col)
        if any(conflicting(r) for rows in (a,b) for r in rows):
            links.append(track)
        if old['transitions'].get(track)!=new['transitions'].get(track):
            diff.append('transition_count')
        if 'transition_items' in old and 'transition_items' in new:
            p,q=(doc['transition_items'].get(track,[]) for doc in (old,new))
            if [(x['start'],x['end']) for x in p]!=[(x['start'],x['end']) for x in q]:
                diff.append('transition_ranges')
            for col in ('effect','alignment','outgoing','incoming'):
                if [x[col] for x in p]!=[x[col] for x in q]:
                    diff.append('transition_'+col)
        if diff:
            changed.append([track,diff])
        elif a and track not in links:
            same.append(track)
    return dict(sequence_rate_same=old['unit']==new['unit'],
                frame_rect_same=None if not old['rect'] or not new['rect'] else old['rect']==new['rect'],
                video_end_ticks_same=old['video_end']==new['video_end'],
                matching_cut_fields=same,changed=changed,verify_media_links_in_PR=links)


def simple_timing(c, scale):
    """Only direct video with nonnegative whole-frame timing, assumed 1x forward."""
    return (c['unit']==scale and c['equal_span'] and c['ip']>=0
            and all(c[k] % scale==0 for k in ('ip','op','start','end')))


def frame_rows(snap, f, names):
    unit=snap['unit']
    pos=f*unit
    if not 0<=pos<snap['video_end']:
        return dict(frame=f,outside_video=True)
    layers = []
    for key, rows in snap['tracks'].items():
        for i,c in enumerate(rows):
            if c['start']<=pos<c['end']:
                entry = {'id':key+'.'+str(i+1)}
                if names:
                    entry['file']=c['label']
                if conflicting(c):
                    entry['verify_media_link_in_PR']=True
                elif simple_timing(c, unit):
                    entry['if_constant_forward']=(pos-c['start']+c['ip'])//unit
                layers.append(entry)
    result = dict(frame=f,clips=layers)
    if 'transition_items' in snap:
        result['touching_transitions'] = [
            key+'.T'+str(i+1)
            for key,events in snap['transition_items'].items()
            for i,c in enumerate(events) if c['start']<pos+unit and c['end']>pos]
    return result


def transition_table(snap,names=False):
    out = {}
    for key,rows in snap['transition_items'].items():
        out[key]=[]
        for i,c in enumerate(rows):
            obj=dict(id=key+'.T'+str(i+1),
                     timeline=[measure(c[k],snap['unit']) for k in ('start','end')],
                     outgoing=c['outgoing'],incoming=c['incoming'])
            if names:
                obj['effect']=(c['label'] or c['effect'] or '')[:125].strip()
            out[key].append(obj)
    return out


def inspect_positions(snap, at, watch, old, align):
    """All inputs are relative to each sequence start. Old frame = new frame + shift."""
    unit=snap['unit']
    end=(snap['video_end']+unit-1)//unit
    points=set(at)
    check(all(0<=n<end for n in points),'检查帧超出视频范围，输入相对于序列开头的零基帧号')
    pairs=[(snap,0)]
    if align is not None:
        check(old is not None and (at or watch),'--align 需要旧版及 --at 或 --watch')
        check(unit==old['unit'],'两版帧率不同，请分开定位并按时间与原片复核采样')
        o,n=align
        check(0<=n<end and 0<=o*unit<old['video_end'],'旧版或新版锚点不在视频范围内')
        pairs.append((old,o-n))
        # A specified action can fall inside a long take, away from any cut.
        points.add(n)
    for lo,hi in watch:
        check(0<=lo<hi<=end,'--watch 需要有效的半开区间，结束可等于视频总帧数')
        edges={lo,hi}
        for doc,delta in pairs:
            for key, rows in doc['tracks'].items():
                for c in rows:
                    for mark in (c['start'],c['end']):
                        # Include both sides of a cut, even at a subframe audio edit.
                        pos=(mark+unit-1)//unit-delta
                        if lo<=pos<=hi:
                            edges.add(pos)
            for rows in doc.get('transition_items',{}).values():
                for c in rows:
                    # Include a frame touched by even a subframe transition.
                    for pos in (c['start']//unit-delta,(c['end']+unit-1)//unit-delta):
                        if lo<=pos<=hi:
                            edges.add(pos)
        for cut in edges:
            points.update(n for n in (cut-1,cut) if 0<=n<end)
    check(len(points)<=500,'检查点超过 500 个，请缩短所查区间')
    return sorted(points)



def locate_source(old, new, track, frame, names=False):
    """Find the same direct file frame on one track. Assumes 1x forward motion."""
    check(old is not None,'--locate 需要 --before 或 --before-sequence')
    check(old['unit']==new['unit'],'两版帧率不同，请按时间与原片分别核对')
    check(re.fullmatch(r'V[1-9]\d*',track) and track in old['tracks'], '请指定旧版已有的视频轨，如 V1')
    scale=old['unit']
    pos=frame*scale
    check(0<=pos<old['video_end'],'--locate 旧帧超出视频范围')
    prior=[(i,d) for i,d in enumerate(old['tracks'][track]) if d['start']<=pos<d['end']]
    result=dict(track=track,old_frame=frame,candidates=[],skipped=[])
    def stop(reason):
        return dict(result,status=reason)
    if len(prior)!=1:
        return stop('old_gap' if not prior else 'old_overlap')
    i,source=prior[0]
    if names:result['file']=source['label']
    result['old_clip']=track+'.'+str(i+1)
    if conflicting(source):
        return stop('old_link_needs_PR')
    if not simple_timing(source, scale):
        return stop('old_timing_needs_PR')
    # Comparing strings is intentional. Never resolve or open the referenced media.
    if not re.match(r'^(?:[A-Za-z]:/|/(?!/))',source['ref']):
        return stop('relative_or_network_reference')
    target=pos-source['start']+source['ip']
    result['source_frame_if_constant_forward']=target//scale
    if track not in new['tracks']:
        return stop('track_missing')
    items=new['tracks'][track]
    # Half-open coverage, including fully nested overlaps and shared boundaries.
    starts=sorted(x['start'] for x in items)
    ends=sorted(x['end'] for x in items)
    for j,c in enumerate(items):
        if c['ref']!=source['ref']:
            continue
        key=track+'.'+str(j+1)
        if conflicting(c) or c.get('paths')!=source.get('paths'):
            result.setdefault('check_links',[]).append(key)
            continue
        if not simple_timing(c, scale):
            result['skipped'].append(key)
            continue
        if c['ip']<=target<c['op']:
            at=(c['start']+target-c['ip'])//scale
            candidate=dict(id=key,frame=at,shift=at-frame)
            if bisect_right(starts,at*scale)-bisect_right(ends,at*scale)>1:
                candidate['overlap_on_track']=True
            result['candidates'].append(candidate)
    count=len(result['candidates'])
    if result.get('check_links'):
        return stop('partial_check_links_in_PR')
    if result['skipped']:
        return stop('partial_check_timing_in_PR')
    if any(r.get('overlap_on_track') for r in result['candidates']):
        return stop('check_overlap_in_PR')
    return stop('multiple_candidates' if count>1 else 'one_candidate' if count else 'no_direct_match_on_track')


def protect_range(old,new,key,lo,hi):
    """Read-only local revision check on one unchanged sequence clock.

    Return subintervals where recorded geometry differs, including clips
    re-trimmed across an edge and PR transitions spilling in from outside.
    """
    check(old is not None,'--protect 需要旧版，指定 --before 或 --before-sequence')
    u=old['unit']
    check(u==new['unit'],'比较保护范围要求两版帧率相同')
    check('transition_items' in old and 'transition_items' in new,'请同时读取转场区间')
    check(re.fullmatch(r'[AV][1-9][0-9]*',key) and any(key in d['tracks'] for d in (old,new)),
          '保护范围请指定至少一版存在的音视频轨')
    check(0<=lo<hi,'范围为序列相对帧，右端不含')
    a,b=lo*u,hi*u
    events={a:[],b:[]}
    cuts=[set(),set()]
    transitions=[[],[]]
    limit=0
    issues=[]
    for side,d in enumerate((old,new)):
        if key not in d['tracks']:
            issues.append('missing_track_before' if not side else 'missing_track_after')
        limit=max(limit,d['video_end'])
        if d['video_end']<b:
            issues.append('past_video_before' if not side else 'past_video_after')
        for i,r in enumerate(d['tracks'].get(key,[])):
            l,h=r['start'],r['end']
            limit=max(limit,h)
            if h<=a or l>=b:
                continue
            for t in (l,h):
                if a<t<b: cuts[side].add(t)
            events.setdefault(max(l,a),[]).append((side,i,r))
            events.setdefault(min(h,b),[]).append((side,i,None))
        for r in d['transition_items'].get(key,[]):
            l,h=r['start'],r['end']
            if l<b and h>a:
                transitions[side].append((l,h,r.get('effect'),r.get('alignment'),
                                          r.get('outgoing'),r.get('incoming')))
    check(a<limit and b<=limit+u-1,'保护范围超过两版可比长度，请核对序列帧号')
    check(len(events)<=40000,'区间内剪口过多，请分段核对')
    if old['rect']!=new['rect']:issues.append('frame_rect_differs')
    if old['video_end']!=new['video_end']:issues.append('video_end_differs')
    if transitions[0]!=transitions[1]:issues.append('transition_fields_differ')
    states=[{},{}]
    affected=[]
    def status(q,r):
        if len(q)>1 or len(r)>1:
            return 'track_overlap'
        if not q or not r:
            if not q and not r:return 'both_empty'
            return 'added' if r else 'removed'
        x,y=next(iter(q.values())),next(iter(r.values()))
        if x['ref']!=y['ref']:
            return 'reference_changed'
        if x.get('paths')!=y.get('paths'):
            return 'reference_fields_changed'
        if conflicting(x) or conflicting(y):
            return 'conflicting_reference'
        if not re.match(r'^(?:[A-Za-z]:/|/(?!/))',x['ref']):
            return 'unverified_reference'
        if x['unit']!=y['unit']:
            return 'source_rate_changed'
        fields=('start','end','ip','op')
        same=all(x[k]==y[k] for k in fields)
        direct=(all(simple_timing(v,u) for v in (x,y)) if key.startswith('V')
                else all(v['equal_span'] and v['ip']>=0 for v in (x,y)))
        if not direct:
            return 'timing_unverified' if same else 'timing_fields_changed'
        if x['ip']-x['start']!=y['ip']-y['start']:
            return 'source_position_changed'
        if not same:return 'trim_changed_same_position_at_1x'
        return 'fields_match'
    positions=sorted(events)
    for l,h in zip(positions,positions[1:]):
        for side,i,row in events[l]:
            if row is None:del states[side][i]
            else:states[side][i]=row
        current=status(*states)
        if current=='fields_match':
            continue
        if affected and affected[-1]['status']==current and affected[-1]['end']==l:
            affected[-1]['end']=h
        else:
            affected.append(dict(start=l,end=h,status=current))
    for r in affected:
        for k in ('start','end'):r[k]=measure(r[k],u)
    spans=lambda xs:[[measure(r[0],u),measure(r[1],u)] for r in xs]
    return dict(track=key,checked=[lo,hi],check_intervals=affected,
                removed_edges=[measure(x,u) for x in sorted(cuts[0]-cuts[1])],
                added_edges=[measure(x,u) for x in sorted(cuts[1]-cuts[0])],
                before_transitions=spans(transitions[0]),after_transitions=spans(transitions[1]),
                review=issues)


def report(snap, at=(), names=False, music_track=None, old=None, watch=(), align=None, locate=(), protect=()):
    unit=snap['unit']
    view = dict(fps=str(Fraction(SECOND,unit)),frame_rect=snap['rect'],
                last_video_end_exclusive=measure(snap['video_end'],unit),
                tracks={},transition_counts=snap['transitions'],inspect=[])
    for key, rows in snap['tracks'].items():
        if rows:
            view['tracks'][key]=[]
        for i,c in enumerate(rows):
            step = c['unit'] or unit
            cue = dict(id=key+'.'+str(i+1),timeline=[measure(c[k],unit) for k in ('start','end')],
                       source=[measure(c[k],step) for k in ('ip','op')],equal_span=c['equal_span'])
            if c['unit']:
                cue['source_fps']=str(Fraction(SECOND,c['unit']))
            if conflicting(c):
                cue['verify_media_link_in_PR']=True
            if names:
                cue['file']=c['label']
            view['tracks'][key].append(cue)
    if protect:
        check(len(protect)<=80,'一次最多 80 个轨道范围')
        check(not align or align[0]==align[1], '保护检查应选两版零点相同的序列，不可同时移动对齐点')
        view['protected']=[protect_range(old,snap,k,num(str(a)),num(str(b))) for k,a,b in protect]
        view['protected_note']=('仅核对所选轨的剪辑字段和相交的转场条目。要求两版零点相同。'
            '区间右端不含，剪口只列区间内部。trim_changed_same_position_at_1x 指外部边界有变化，'
            '框内在常速正放假设下仍指向相同位置。相同引用不保证文件、效果、音量或画面相同。'
            '未核变速、反放或时间重映射。两条路径不一致时要在 PR 核实链接。不会锁轨或写工程。')
    if locate:
        check(len(locate)<=100,'一次最多回查 100 个旧版帧')
        view['locate']=[locate_source(old,snap,k,num(str(n)),names) for k,n in locate]
        view['locate_note']='假定常速正放，只在同一轨匹配相同绝对文件引用。结果均需人工确认。无匹配请查其他轨、合成或换源。多处匹配请听看前后动作与乐句。'
    for f in inspect_positions(snap,at,watch,old,align):
        row=frame_rows(snap,f,names)
        if align is not None:
            row['before']=frame_rows(old,f+align[0]-align[1],names)
        view['inspect'].append(row)
    if old is not None and (at or watch):
        if align is not None:
            view['before_current_anchors']=list(align)
            view['alignment_note']='人工指定锚点，假设区间内恒定帧差。请在区间两端重新核对音源和动作。'
        else:
            view['alignment_note']='只查当前帧。逐帧对照前，用 --align 旧帧 新帧 指定同一时刻，不能只靠相同序列帧号。'
    if music_track:
        view['music_geometry']=music(snap,music_track)
    if old:
        view['compared_cut_fields']=comparison(old,snap)
    if 'transition_items' in snap:
        view['transition_items']=transition_table(snap,names)
        if old and 'transition_items' in old:
            view['before_transition_items']=transition_table(old,names)
        view['transition_note']=('各表使用各自序列的零基帧号和半开区间。touching_transitions 列出与此帧相交的 PR 转场条目。'
                                 '不含独立叠层或已烘焙的效果。仅比较已存的区间、类型、对齐和两侧有无剪辑，'
                                 '未验参数、关键帧、插件可用性、实际遮挡或声音。')
    view['scope']='只读已存剪点。半开区间，从序列零帧算。视频源用媒体帧，音频入出按序列帧等值。假设常速正放的映射仅到引用文件。未验重映射、开关、遮挡、实际素材、效果或声音。'
    return view


def main():
    parser=argparse.ArgumentParser(description='只读已保存的本地 PR 工程。核对剪点，不能证明画面可见或声音同步。')
    parser.add_argument('project')
    parser.add_argument('--list',action='store_true',help='只列出序列名称')
    parser.add_argument('--sequence',help='选取完整序列名')
    parser.add_argument('--names',action='store_true',help='显示本地素材文件名')
    parser.add_argument('--transitions',action='store_true',help='列出 PR 转场条目区间，--watch 同时查转场边界，--names 显示效果名称')
    parser.add_argument('--at',type=int,nargs='+',default=[],help='列出指定零基序列帧上的所有剪辑')
    parser.add_argument('--watch',action='append',nargs=2,default=[],type=int,metavar=('FROM','END'),
                        help='取半开区间两端与内部各轨剪点前后帧，可重复。片内动画和遮挡仍需看画面')
    parser.add_argument('--align',nargs=2,type=int,metavar=('OLD','NEW'),help='手动给出两版同一时刻的帧号，同时列出该帧，仅等帧率、恒定帧差')
    parser.add_argument('--locate',action='append',nargs=2,metavar=('VTRACK','OLD_FRAME'),default=[],
                        help='从旧版的指定视频轨和帧号找新版同轨同源候选，可重复。只看等帧率直引，假设常速正放')
    parser.add_argument('--protect',nargs=3,metavar=('TRACK','FROM','END'),action='append',default=[],
                        help='对照两版同一时间范围的指定轨和转场，结束帧不含，可重复。只读，不会锁轨')
    parser.add_argument('--music',help='检查一条连续歌曲轨的入出点，如 A1')
    parser.add_argument('--before',help='比较另一保存版本的剪点')
    parser.add_argument('--before-sequence',help='旧版序列名，默认与 --sequence 相同。可只给此项比较同工程两版')
    a=parser.parse_args()
    try:
        if a.protect:
            check(not a.list and (a.before or a.before_sequence),'--protect 需给出旧版，不能和 --list 同用')
            a.transitions=True
        root=read_project(a.project)
        if a.list:
            check(not (a.at or a.music or a.before or a.before_sequence or a.sequence or a.names or a.watch or a.align or a.locate),
                  '--list 只列名称，请与其他选项分开使用')
            result={'sequences':[s.findtext('Name') for s in sequences(root)]}
        else:
            current=extract(root,a.sequence,include_transitions=a.transitions)
            original=None
            if a.before or a.before_sequence:
                src=read_project(a.before) if a.before else root
                original=extract(src,a.before_sequence or a.sequence,include_transitions=a.transitions)
            result=report(current,a.at,a.names,a.music,original,a.watch,a.align,a.locate,a.protect)
        # Pipe safely to legacy Windows code pages without dropping names.
        escape=(sys.stdout.encoding or '').lower() not in ('utf-8','utf8','utf-8-sig')
        print(json.dumps(result,ensure_ascii=escape,indent=2))
    except ValueError as e:
        parser.error(str(e) if type(e) is ValueError else '无效字符或数值')
    except (ET.ParseError, OSError, EOFError, zlib.error, OverflowError, RecursionError, LookupError):
        parser.error('无法读取本地工程，请确认已保存并在 PR 内核对')


if __name__=='__main__':
    main()
