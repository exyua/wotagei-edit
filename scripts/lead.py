"""Plan a pre-action title from a verified first movement, independently of the still source."""
from fractions import Fraction
import argparse
import json
from frames import frame, nearest

def source_ranges(start, ranges):
    return {key:[start+left,start+right] for key,(left,right) in ranges.items()}


def inspect_opening(start, ranges, requested, earliest, establish=0):
    """Flag actual overlaps, then try sliding the uninterrupted graphics block earlier.

    Requested ranges are absolute source frames, end exclusive.  No changes to
    audio, the original plan, the fade, or the strike are made here.
    """
    source = source_ranges(start, ranges)
    effect = ['title','hold','refocus']
    start_fx = source['title'][0]
    end_fx = source['refocus'][1]
    duration = end_fx-start_fx
    fade_end = source['fade'][1]
    protected = sorted(requested)
    conflicts = []
    for item in ['before_in','fade']+effect:
        i,j = [0,start] if item=='before_in' else source[item]
        for lo,hi in protected:
            left,right = max(i,lo),min(j,hi)
            if left>=right: continue
            row = {'part':item, 'source':[left,right],
                   'timeline':None if item=='before_in' else [left-start,right-start]}
            conflicts.append(row)
    out = dict(protected_source=protected, conflicts=conflicts,
               status='clear', earlier_option=None)
    if not conflicts:
        return out

    # Search for the latest earlier contiguous interval of the same length.
    # Examining the intervals from the right works even for nested marks.
    end = end_fx
    for lo,hi in reversed(protected):
        if lo<end and hi>end-duration:
            end=lo
    begin = end-duration
    # Protected action can coincide with clean setup, never with fade or graphics.
    first_title = fade_end + establish
    if begin < first_title or any(r['part'] in ('before_in','fade') for r in conflicts):
        out['status']='no_slot'
        out['additional_headroom_frames']=max(0, first_title-begin, fade_end-protected[0][0])
        out['available_before_source_in']=start-earliest
        out['note']=('当前入点和渐入下，预留正常露人后没有完整空档。先查实拍和可用音乐，勿挪动发力点。'
                     if establish else '当前入点和渐入下没有完整空档。先查实拍和可用音乐，必要时让人继续动，或缩短装饰。')
    else:
        by=end_fx-end
        replacement = {'fade':ranges['fade'], 'setup':[fade_end-start,begin-start]}
        for part in effect:
            replacement[part] = [v-by for v in ranges[part]]
        replacement['ready'] = [end-start,ranges['ready'][1]]
        out['status']='review_earlier'
        out['earlier_option'] = dict(advance_frames=by, timeline_ranges_end_exclusive=replacement,
                                     source_ranges_end_exclusive=source_ranges(start,replacement))
        out['note']='这只是避开已标动作的试排。回看新时停和回焦下的实拍，确认没有遮到另一段动作。'
    return out


def main():
    p=argparse.ArgumentParser(description="从第一下发力倒推开场。输入为同帧率原片的零基帧号或相对时码。")
    p.add_argument("--fps",type=Fraction,required=True)
    p.add_argument("--strike",required=True,help="第一下连续发力的起点")
    p.add_argument("--still",required=True,help="定格画面取自哪帧，与放置位置独立")
    p.add_argument("--earliest",default="0",help="最早可用原片帧")
    p.add_argument("--total",type=int,help="原片总帧数")
    p.add_argument("--protect",nargs=2,action="append",default=[],metavar=("FIRST","LAST"),
                   help="必须保留干净实拍的源首帧、末帧（含），可重复。只试排，不更改原计划")
    p.add_argument("--music-in",type=Fraction,help="歌曲入点，单位秒，与 --offset 配合")
    p.add_argument("--offset",type=Fraction,help="原曲秒数减去相机秒数，取自现场声对音")
    p.add_argument("--anchor",help="已确认的主段对拍帧，报告需要前置的时长")
    p.add_argument("--establish",type=int,default=0,metavar="N",
                   help="渐入结束后、出字前至少正常露人的帧数，默认 0。锁定歌曲入点时只用已有空档")
    for key,n in (("fade",15),("title",10),("hold",8),("refocus",2),("ready",5)):
        p.add_argument("--"+key,type=int,help=f"时长帧数，默认按 25 fps 的 {n} 帧换算")
    a=p.parse_args()
    if a.fps<=0:p.error("帧率必须为正")
    if a.establish<0:p.error("--establish 不能为负")
    def pos(x):
        try:
            k=int(x) if x.isdecimal() else frame(x,a.fps)
        except ValueError as e:p.error(str(e))
        if a.total is not None and k>=a.total:p.error("源帧超出素材")
        return k
    strike,still,min_frame=map(pos,(a.strike,a.still,a.earliest))
    lengths={}
    for name,ref in (("fade",15),("title",10),("hold",8),("refocus",2),("ready",5)):
        n=getattr(a,name)
        if n is None:n=max(1,nearest(a.fps*ref/25))
        if n<0 or (name=="hold" and n==0):p.error("时长不能为负，定格至少一帧")
        lengths[name]=n
    # Without a locked music in-point, borrow the requested time before the
    # opening. Otherwise count the existing setup once, never move the sync.
    start=strike-sum(lengths.values())-a.establish
    setup=a.establish
    if (a.music_in is None)!=(a.offset is None):p.error("--music-in 和 --offset 必须配套")
    if a.music_in is not None:
        if a.music_in<0:p.error("歌曲入点不能为负")
        source=nearest((a.music_in-a.offset)*a.fps)
        if source>start and a.establish:
            p.error(f"预留 --establish {a.establish} 帧后，固定同步入点缺少 {source-start} 帧。请检查可缩短的入场效果。")
        if source>start:p.error(f"同步入点缺少 {source-start} 帧，检查更早的原曲入点或缩短字效")
        setup+=start-source
        start=source
    if a.music_in is not None or a.establish:
        lengths={"fade":lengths.pop("fade"),"setup":setup,**lengths}
    if start<min_frame:p.error(f"起手前少 {min_frame-start} 帧。缩短入场或用独立前导镜头，保留完整起手。")
    ranges={}
    cursor=0
    for key,n in lengths.items():
        ranges[key]=[cursor,cursor+n]
        cursor+=n
    result=dict(source_in=start,still_source=still,source_strike=strike,
                timeline_ranges_end_exclusive=ranges,timeline_strike=cursor)
    result["source_ranges_end_exclusive"]=source_ranges(start,ranges)
    if a.establish:
        result["establish_min_frames"]=a.establish
    if a.protect:
        spans=[]
        for left,right in a.protect:
            lo,hi=pos(left),pos(right)
            if hi<lo:p.error("--protect 末帧不能早于首帧")
            spans.append([lo,hi+1])
        result["protection"]=inspect_opening(start,ranges,spans,min_frame,a.establish)
    if a.anchor is not None:
        anchor=pos(a.anchor)
        if anchor<start:p.error("对拍帧早于画面入点")
        result.update(timeline_anchor=anchor-start,lead_seconds=round(float((anchor-start)/a.fps),6))
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=="__main__":main()
