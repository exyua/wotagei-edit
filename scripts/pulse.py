"""Inspect local rhythmic repetition in a bounded passage, without editing audio.

Compares several pulse rates BEFORE looking at any supplied count. No first
beat, phrase boundary, sync offset or cut is inferred. Windows are relative to
the sequence origin. A continuous soundtrack may begin at --music-in seconds.
"""
import argparse
from fractions import Fraction as F
import json
import math
from pathlib import Path
import subprocess
import sys

from beats import position
from frames import frame, timecode
try:
    import numpy as np
except ImportError:
    np = None

SR = 8000
HZ = 400
HOP = SR // HZ
FFT = 256
LOW, HIGH = 58, 232


def check(test, reason):
    if not test:
        raise ValueError(reason)


def decode(path, ff, stream, start, length):
    check(str(path) and not str(path).startswith(('//','\\\\')) and path.is_file()
          and not str(path.resolve()).startswith(('//','\\\\')), '只读取本地音视频文件')
    check(stream >= 0, '音轨编号从零起算')
    # Seek on output. Do not use the duration in a container header as coverage.
    args=[ff,'-nostdin','-hide_banner','-loglevel','error','-protocol_whitelist','file,pipe',
          '-i',str(path.resolve()),'-map',f'0:a:{stream}','-vn','-sn','-dn',
          '-ss',f'{float(start):.9f}','-t',f'{float(length):.9f}',
          '-ac','1','-ar',str(SR),'-f','f32le','pipe:1']
    p=subprocess.run(args,capture_output=True,timeout=140)
    check(not p.returncode,'FFmpeg 未能读取音轨，请核对文件与 --stream')
    x=np.frombuffer(p.stdout,dtype='<f4')
    check(abs(len(x)-round(length*SR))<=4, '音频没有覆盖整个指定区间，请核对入点、时基与时长')
    return x


def features(x):
    """Three amplitude bands and an onset trace. Keep memory bounded."""
    check(np.isfinite(x).all(),'音频含非有限值')
    if np.max(np.abs(x)) < 1e-5:
        return {}
    w=np.lib.stride_tricks.sliding_window_view(x,FFT)[::HOP]
    hann=np.hanning(FFT)
    traces=np.empty((4,len(w)),dtype=np.float64)
    ranges=[(1,5),(5,21),(21,119)]
    for j in range(0,len(w),512):
        left=max(0,j-6)
        spec=np.abs(np.fft.rfft(w[left:j+512]*hann,axis=1))
        k=j-left
        for m,(a,b) in enumerate(ranges):
            traces[m,j:j+512]=spec[k:,a:b].sum(axis=1)
        change=spec[6:,3:119]-spec[:-6,3:119]
        if j==0:
            traces[3,:6]=0
        traces[3,max(j,6):j+512]=np.maximum(change,0).sum(axis=1)
    bands={}
    ceiling=np.max(traces[:3])
    for label,values in zip(('low','mid','high','attack'),traces):
        q10,q90,q99=np.percentile(values,(10,90,99))
        if q99<ceiling*.002 or q99-q10<q99*.055:
            continue
        # Soft compression and slow trend removal reduce sensitivity to fades.
        scale=max(q90*.1,q99*.03,1e-12)
        y=np.log1p(np.minimum(values,q99*1.8)/scale)
        taps=2*(HZ//2)+1
        padded=np.pad(y,taps//2,mode='reflect')
        y=y-np.convolve(padded,np.ones(taps)/taps,mode='valid')
        if np.dot(y,y)>1e-8:
            bands[label]=y
    return bands


def rank(bands, seconds):
    if not bands:
        return []
    data=np.stack(list(bands.values()))
    m=data.shape[1]
    # Rate peaks must be local maxima. Search a little outside the stated
    # range so an out-of-range tempo cannot stick to the nearest boundary.
    n=1<<(2*m-1).bit_length()
    z=np.fft.rfft(data,n,axis=1)
    acf=np.fft.irfft(z.real*z.real+z.imag*z.imag,n,axis=1)[:,:m]
    acf/=np.maximum(acf[:,:1],1e-12)
    lags=np.arange(math.floor(60*HZ/HIGH)-2,math.ceil(60*HZ/LOW)+3)
    # Favor the first return. Longer multiples can support it, never replace it.
    raw=acf[:,lags]
    score=(.65*raw+.24*acf[:,lags*2]+.11*acf[:,lags*3])
    strength=np.mean(score,axis=0)
    candidates=[]
    for i in range(1,len(lags)-1):
        u,v,w=map(float,strength[i-1:i+2])
        if not (v>=u and v>w and v>.055):
            continue
        d=lags[i]+.5*(u-w)/(u-2*v+w)
        bpm=60*HZ/d
        if not LOW <= bpm <= HIGH or seconds*HZ/d<4.0:
            continue
        support=[k for k,s in zip(bands,raw[:,i]) if s>=.12]
        if not support:
            continue
        candidates.append(dict(bpm=round(float(bpm),3), interval_ms=round(float(d*1000/HZ),3),
                               score=round(v,4), bands=support))
    picks=[]
    for c in sorted(candidates,key=lambda a:-a['score']):
        if all(abs(c['bpm']/p['bpm']-1)>.025 for p in picks):
            picks.append(c)
            if len(picks)==6:break
    return picks


def passage(x):
    sec=len(x)/SR
    result=rank(features(x),sec)
    return dict(seconds=round(sec,5),candidates=result)


def analyze(x, fps, count=None, window_length=None):
    check(np is not None, '分析需安装 NumPy')
    span=F(len(x),SR) if window_length is None else F(window_length)
    check(x.ndim==1 and 4<=span<=90 and abs(len(x)-round(span*SR))<=4,
          '请取 4 至 90 秒的连续段落')
    check(fps>0 and (count is None or (type(count) is int and 1<=count<=1024)),
          '请核对序列帧率和实际数拍数量')
    full=passage(x)
    items=full['candidates']
    flags=[]
    sections=[]
    if not items or items[0]['score']<.14 or len(items[0]['bands'])<2:
        flags.append('weak_repetition')
    if span>=8:
        for block in (x[:len(x)//2],x[len(x)//2:]):
            sections.append(passage(block))
        for part in sections:
            front=part['candidates']
            if not items or not front or front[0]['score']<.105 or len(front[0]['bands'])<2:
                flags.append('weak_subsection')
            elif abs(front[0]['bpm']/items[0]['bpm']-1)>.015:
                flags.append('subsection_disagreement')
    else:
        flags.append('short_window')
    if items:
        strong=items[0]
        if any(p['score']>=.8*strong['score'] for p in items[1:]):
            flags.append('competing_peaks')
        if any(min(abs(p['bpm']/strong['bpm']-u)/u for u in (.5,2))<.018 and
               p['score']>=.45*strong['score'] for p in items[1:]):
            flags.append('half_double')
    report=dict(full=full,first_last=sections,
                scope='Repetition estimates only. Verify beat level, first gesture, music cue and next phrase separately.')
    if count is not None:
        duration=float(span)
        diffs=[]
        for c in items:
            predicted=count*60/c['bpm']
            diffs.append(dict(bpm=c['bpm'], expected_frames=round(predicted*float(fps),3),
                              observed_minus_expected_frames=round((duration-predicted)*float(fps),3)))
        # Account for rounding at *both* frame boundaries. This catches a
        # wrong count without making a weaker candidate win by construction.
        if not any(abs(d['observed_minus_expected_frames'])<=1 for d in diffs):
            flags.append('count_unconfirmed')
        elif abs(diffs[0]['observed_minus_expected_frames'])>1:
            flags.append('check_beat_level')
        report['count_check']=dict(count=count, implied_bpm=round(60*count/duration,3),
                                   observed_frames=round(float(span*fps),5),
                                   candidates_in_original_order=diffs, used_for_ranking=False)
    report.update(status='review' if flags else 'candidate',warnings=sorted(set(flags)))
    return report


def main():
    p=argparse.ArgumentParser(description='检查本地音源的节拍候选与手数拍数，仅供回听。')
    p.add_argument('media',type=Path)
    p.add_argument('--fps',type=F,required=True,help='序列的精确帧率')
    p.add_argument('--window',nargs=2,metavar=('IN','OUT'),required=True,
                   help='连续 4 至 90 秒，序列帧号、时码或 10.25s，结束点不含')
    p.add_argument('--count',type=int,help='可选，从第 1 拍算到下一句第 1 拍前，例如 32')
    p.add_argument('--origin',help='可选，序列显示起始时码')
    p.add_argument('--music-in',type=F,default=F(0),help='序列零点对应的音源秒数。已裁成品用零')
    p.add_argument('--stream',type=int,default=0)
    p.add_argument('--ffmpeg',default='ffmpeg')
    a=p.parse_args()
    try:
        check(np is not None,'分析需安装 NumPy')
        timecode(0,a.fps)
        if a.origin:frame(a.origin,a.fps)
        lo,hi=(position(q,a.fps,a.origin)/a.fps for q in a.window)
        check(lo>=0 and a.music_in>=0 and 4<=hi-lo<=90,'给出非负入点和 4 至 90 秒的连续区间')
        x=decode(a.media,a.ffmpeg,a.stream,lo+a.music_in,hi-lo)
        out=analyze(x,a.fps,a.count,hi-lo)
        out.update(fps=str(a.fps), sequence_seconds=[float(lo),float(hi)],
                   file_seconds=[float(lo+a.music_in),float(hi+a.music_in)])
        print(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError,ArithmeticError,OSError,subprocess.TimeoutExpired) as e:
        p.error(str(e))


if __name__=='__main__':
    main()
