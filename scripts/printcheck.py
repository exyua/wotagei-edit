"""Compare short windows of one local working WAV and its delivery MP4.

Audio only, both files expected to start at sequence zero. No media outputs.
delta_ms = (matching position in WAV) - (tested position in MP4).
Optional --same-mix-levels compares local left/right changes for the same mix.
Use --quiet-context to report surrounding evidence without passing silent cuts.
No adjustment or playback recommendation. Python 3.10+, NumPy, FFmpeg.
"""
import argparse
from fractions import Fraction
import json
import re
from pathlib import Path
import subprocess

try:
    import numpy as np
except ImportError:
    if __name__ != '__main__':
        raise
    np = None  # Argument help remains usable without optional modules.

RATE = 8000
SIZE = RATE // 5                   # 200 ms
EXCLUDE = RATE // 50               # report strongest rival outside +/-20 ms
FLOOR = 10 ** (-55 / 20)           # RMS, relative to sample magnitude 1


def read(path,kind,ffmpeg,limit):
    path = Path(path)
    if (path.suffix.lower() != '.'+kind or '://' in str(path)
            or str(path).startswith(('//','\\\\'))
            or str(path.resolve()).startswith(('//','\\\\')) or not path.is_file()):
        raise ValueError('select a local .'+kind+' file')
    command = [ffmpeg,'-nostdin','-v','error','-xerror','-protocol_whitelist','file,pipe',
               '-f','mov' if kind=='mp4' else 'wav','-i',str(path.resolve()),
               '-map','0:a:0','-vn','-sn','-dn','-t',str(limit+1),
               '-ac','1','-af','aresample=8000:first_pts=0','-ar','8000','-f','f32le','pipe:1']
    raw = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         check=True, timeout=max(45,limit)).stdout
    x = np.frombuffer(raw,dtype='<f4')
    if not len(x) or len(x)>RATE*limit or not np.isfinite(x).all():
        raise ValueError('empty, invalid, or over --limit; check both files')
    return x


def parse_rate(value):
    # Accept the common nominal label without accumulating rounded-fps error.
    label=str(value).strip()
    if not re.fullmatch(r'[0-9]{1,9}(?:[./][0-9]{1,9})?',label):
        raise ValueError('use a number or a numerator/denominator for --fps')
    rate_labels={'23.976':'24000/1001', '29.97':'30000/1001', '59.94':'60000/1001'}
    fps=Fraction(rate_labels.get(label,label))
    if not 0<fps<=1000:
        raise ValueError('check fps')
    return fps


def search(wav):
    # Keep the full search, including repeated choruses. Each FFT owns a
    # disjoint set of candidate *starts* plus SIZE-1 samples of right context.
    # Only the valid part of the circular convolution is used.
    y=np.asarray(wav,dtype=np.float64)
    size=min(1<<18,1<<(len(y)-1).bit_length())
    batch=size-SIZE+1
    count=len(y)-SIZE+1
    spectra=[]
    for lo in range(0,max(0,count),max(1,batch)):
        chunk=y[lo:lo+size]
        sy=np.r_[0.,np.cumsum(chunk)]
        yy=np.r_[0.,np.cumsum(chunk*chunk)]
        var=yy[SIZE:]-yy[:-SIZE]-(sy[SIZE:]-sy[:-SIZE])**2/SIZE
        good=var>SIZE*FLOOR**2
        if not np.any(good):
            continue
        norm=np.zeros(len(var))
        norm[good]=1/np.sqrt(var[good])
        spectra.append((lo,np.fft.rfft(chunk,size),norm))
    if not spectra:
        return lambda block:dict(status='low_reference')
    def probe(block):
        a=block.astype(np.float64)
        a-=a.mean()
        energy=float(a@a)
        if energy<=SIZE*FLOOR**2:
            return dict(status='low_delivery')
        query=np.fft.rfft(a[::-1],size)/np.sqrt(energy)
        scores=np.full(count,-1.)
        for lo,spec,norm in spectra:
            num=np.fft.irfft(spec*query,size)[SIZE-1:SIZE-1+len(norm)]
            scores[lo:lo+len(norm)]=np.where(norm>0,num*norm,-1.)
        k=int(np.argmax(scores))
        peak=float(scores[k])
        if not -1.00001<=peak<=1.00001:
            return dict(status='numeric_review')
        score=dict(peak=round(peak,5))
        scores[max(0,k-EXCLUDE):k+EXCLUDE+1]=-1
        other=float(np.max(scores))
        if other>-1:
            score['runner']=round(other,5)
        if peak<.85:
            return dict(status='weak',**score)
        if other==-1 or peak-other<.08:
            return dict(status='ambiguous',**score)
        # A 200 ms peak can hide a short interruption at the cut. Test ten
        # adjacent 20 ms blocks AT that candidate, without choosing new lags.
        aa=a.reshape(10,-1)
        bb=y[k:k+SIZE].reshape(10,-1)
        aa=aa-aa.mean(axis=1,keepdims=True)
        bb=bb-bb.mean(axis=1,keepdims=True)
        xx=np.mean(aa*aa,axis=1)
        yy=np.mean(bb*bb,axis=1)
        if np.minimum(xx,yy).min()<=FLOOR**2:
            return dict(status='local_low',**score)
        weakest=float(np.min(np.mean(aa*bb,axis=1)/np.sqrt(xx*yy)))
        score['local_min']=round(weakest,5)
        if weakest<.80:
            return dict(status='local_review',**score)
        return dict(status='candidate',sample=k,**score)
    return probe


def quiet_context(wav,mp4,tick,window):
    """Report low signal in either file. Never infer a lag inside a pause."""
    a,b=tick-SIZE//2,tick+SIZE//2
    if a<0 or b>min(len(wav),len(mp4)):
        return None
    low=[np.std(y[a:b],dtype=np.float64)<=FLOOR for y in (wav,mp4)]
    if not any(low):
        return None
    if not all(low):
        return dict(status='one_side_quiet',quiet='wav' if low[0] else 'mp4')
    ctx=dict(status='both_quiet')
    for side,sign in (('before',-1),('after',1)):
        for n in (2,5,10):
            win=window(a+sign*n*SIZE)
            if win['status']=='candidate':
                ctx[side]=win
                break
    return ctx


def audit(wav,mp4,fps,at,*,quiet=False):
    fps=parse_rate(fps)
    if any(x.ndim!=1 or not len(x) or not np.isfinite(x).all() for x in [wav,mp4]):
        raise ValueError('invalid audio')
    if not at or any(type(f) is not int or f<0 for f in at):
        raise ValueError('use zero-based frame numbers')
    probe=search(wav) if len(wav)>=SIZE else None
    length=min(len(wav),len(mp4))
    cache={}
    def window(start):
        if start in cache:
            return cache[start]
        row=dict(start_ms=start/8)
        if start<0 or start+SIZE>length:
            return dict(row,status='short_coverage')
        info=probe(mp4[start:start+SIZE])
        if 'sample' in info:
            k=info.pop('sample')
            info['delta_ms']=(k-start)/8
        cache[start]=dict(row,**info)
        return cache[start]
    results=[]
    for f in sorted(set(at)):
        tick=int(f*RATE/fps+Fraction(1,2))
        if tick>=length:
            results.append(dict(frame=f,status='outside_common_audio'))
            continue
        rows=[window(tick-offset) for offset in (SIZE,SIZE//2,0)]
        deltas=[r['delta_ms'] for r in rows if 'delta_ms' in r]
        if len(deltas)<3:
            status='review'
        elif max(deltas)-min(deltas)>1:
            status='position_changes'
        elif any(abs(t)>.5 for t in deltas):
            status='offset_candidate'
        else:
            status='near_zero_candidate'
        check=dict(frame=f,status=status,left=rows[0],cross=rows[1],right=rows[2])
        if quiet and status=='review':
            context=quiet_context(wav,mp4,tick,window)
            if context:
                check['quiet_context']=context
        results.append(check)
    return dict(fps=str(fps),rate_hz=RATE,window_ms=200,
                wav_samples=len(wav),mp4_samples=len(mp4),extra_mp4_ms=(len(mp4)-len(wav))/8,
                checks=results,scope="仅对同源工作 WAV 与 MP4 的首条音频进行局部位置比较。差值为 WAV 候选位置减 MP4 所查位置。未检查动作落点、音量或声道平衡。")


def stereo_spans(ticks):
    """Merge requested 10 ms blocks. Include one sample per side for phase."""
    spans=[]
    for t in sorted(set(ticks)):
        if t<9601:
            continue
        left=(t-9601)//480
        right=(t+9600)//480
        if spans and left<=spans[-1][1]+1:
            spans[-1][1]=max(right,spans[-1][1])
        else:
            spans.append([left,right])
    return spans


def read_stereo(path,kind,ffmpeg,limit,ticks=None):
    """Optional check for the same mix, not arbitrary multichannel input."""
    path=Path(path).resolve()
    # The ordinary read() checked the two local input paths and duration.
    common=[ffmpeg,'-nostdin','-hide_banner','-xerror','-protocol_whitelist','file,pipe',
            '-f', 'mov' if kind=='mp4' else 'wav','-i',str(path),
            '-map','0:a:0','-vn','-sn','-dn']
    meta=subprocess.run(common+['-t','0.02','-af','ashowinfo','-f','null','-'],
                        check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=45)
    log=meta.stderr.decode('utf-8','ignore')
    before=log.split('Stream mapping:')[0]
    streams=re.findall(r'(?m)^[ \t]*Stream #0:\d+[^\n]*?\bAudio:',before)
    data=re.search(r'Parsed_ashowinfo_[^\n]+channels:(\d+) chlayout:(\S+) rate:(\d+)',log)
    if len(streams)!=1 or not data or data.groups()!=('2','stereo','48000'):
        return None
    # Match sequence zero before selecting any samples. Counting fixed-size
    # blocks avoids seeking into AAC packets and reintroducing encoder delay.
    filt='aresample=48000:first_pts=0'
    if ticks is not None:
        spans=stereo_spans(ticks)
        if not spans:
            return {}
        terms=[f'between(n,{a},{b})' for a,b in spans]
        filt+=",asetnsamples=n=480:p=0,aselect='" + '+'.join(terms)+"'"
    run=subprocess.run(common+['-v','error','-t',str(limit+1),'-af',filt,
                               '-ac','2','-ar','48000','-f','f32le','pipe:1'],
                       stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                       check=True,timeout=max(45,limit))
    buf=np.frombuffer(run.stdout,dtype='<f4')
    if not len(buf) or len(buf)%2 or len(buf)>limit*96000 or not np.isfinite(buf).all():
        return None
    data=buf.reshape(-1,2)
    if ticks is None:
        return data
    cursor=0
    slices={}
    for a,b in spans:
        for t in ticks:
            if a*480<=t-9601 and t+9600<(b+1)*480:
                mid=cursor+t-a*480
                if mid+9601<=len(data):
                    slices[t]=data[mid-9601:mid+9601]
        cursor+=(b+1-a)*480
    # The last decoded frame may contain fewer than 480 samples.
    if not 0<=cursor-len(data)<480:
        return None
    return slices


def db(x):
    return 20*np.log10(np.maximum(x,1e-10))


def position(row):
    return row.get('status')=='near_zero_candidate' and all(
        row[k].get('status')=='candidate' and row[k].get('delta_ms')==0
        for k in ('left','cross','right'))


def stereo_window(x,y,tick,ms):
    n=ms*48
    if tick<n or tick+n>min(len(x),len(y)) or ms%4: return 'short'
    def window(z):
        w=z[tick-n:tick+n].reshape(2,4,n//4,2).astype('f8')
        return w-w.mean(2,keepdims=True)
    a,b=window(x),window(y)
    ra,rb=(np.sqrt((w*w).mean(2)) for w in (a,b))
    floor=float(db(np.minimum(ra,rb).min()))
    if not np.isfinite(floor) or floor < -50: return 'floor'
    xa=a/ra[:,:,None,:]
    xb=b/rb[:,:,None,:]
    cos=(xa*xb).mean(2)
    cross=(xa*xb[:,:,:,::-1]).mean(2)
    same=max(abs((w[:,:,:,0]*w[:,:,:,1]).mean(2)).max() for w in (xa,xb))
    gains=db(rb/ra)
    spread=float(np.ptp(gains,axis=1).max())
    level=db(np.sqrt((rb*rb).sum(1)/(ra*ra).sum(1)))
    step=level[1]-level[0]
    # A softly limited signal can have a high cosine. Compare the source's
    # loudest tenth with all other samples per side, per channel.
    mask=abs(a)>np.quantile(abs(a),.90,axis=(1,2),keepdims=True)
    def slope(m):
        den=(m*a*a).sum((1,2))
        return db((m*a*b).sum((1,2))/np.maximum(den,1e-12))
    curve=float(abs(slope(mask)-slope(~mask)).max())
    return dict(curve=curve,level=level,step=step,floor=floor,cos=float(cos.min()),
                swap=float((cross-cos).max()),same=float(same),spread=spread)


def stereo_tick(fps,row):
    return int(row['frame']*48000/fps+Fraction(1,2))


def relative_levels(x,y,fps,row):
    """Same-mix assertion required. A single audio stream does not prove it."""
    if not position(row):
        return 'position'
    t=stereo_tick(fps,row)
    if isinstance(x,dict) and isinstance(y,dict):
        if t not in x or t not in y:
            return 'short'
        x,y,t=x[t],y[t],9601
    if x is None or y is None or any(z.ndim!=2 or z.shape[1]!=2 for z in (x,y)):
        return 'layout'
    short,long=(stereo_window(x,y,t,ms) for ms in (40,200))
    for s in short,long:
        if type(s)==str: return s
        if s['same']>=.995: return 'channels_similar'
        # For correlated but unequal channels a swap can preserve a near-perfect
        # same-side match. Abstain whenever the opposite channel fits better.
        if s['swap']>0: return 'channel_order'
        if s['cos']<.99: return 'shape'
        if s['spread']>.6: return 'varying'
        if s['curve']>.2: return 'level_dependent'
    if abs(long['level']-short['level']).max()>.4:
        return 'timescale'
    # A single 48 kHz sample can evade the 8 kHz position test.
    def coherence(z):
        a=x[t-9600:t+9600].astype(np.float64)
        b=y[t-9600+z:t+9600+z].astype(np.float64)
        a=a-a.mean(0)
        b=b-b.mean(0)
        return (a*b).sum(0)/np.sqrt((a*a).sum(0)*(b*b).sum(0))
    if t<=9600 or t+9600>=min(len(x),len(y)): return 'short'
    if np.any(np.maximum(coherence(-1),coherence(1))>=coherence(0)):
        return 'local_offset'
    return dict(status='estimate',before=long['level'][0].round(3).tolist(),
                after=long['level'][1].round(3).tolist(),
                change=long['step'].round(3).tolist())


def add_levels(result,x,y):
    fps=Fraction(result['fps'])
    for row in result['checks']:
        info=relative_levels(x,y,fps,row)
        row['levels_db']=dict(status='review',reason=info) if isinstance(info,str) else info
    result['scope']=('仅比较同源工作 WAV 和 MP4 的局部位置与相对电平。delta_ms 为 WAV 候选位置减 MP4 所查位置。'
                     'levels_db 仅在用户确认两者为同一混音时使用，按左、右声道排列。before、after 为成片相对工作文件的差，'
                     'change 为后减前。未判断动作落点、推子、整片响度或混音质量。')
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('wav',type=Path)
    p.add_argument('mp4',type=Path)
    p.add_argument('--fps',required=True,help='sequence rate, e.g. 25 or 24000/1001')
    p.add_argument('--at',type=int,nargs='+',action='extend',required=True,
                   help='zero-based timeline frames at cuts')
    p.add_argument('--same-mix-levels',action='store_true',
                   help='assert same mix and compare channel levels at exact candidate matches (48 kHz stereo)')
    p.add_argument('--ffmpeg',default='ffmpeg')
    p.add_argument('--limit',type=int,default=120,help='seconds per file, 1..900')
    p.add_argument('--quiet-context',action='store_true',help='report low-signal windows and check nearby audio. A quiet cut remains unverified')
    a=p.parse_args()
    if np is None:
        p.error('比对混音需要 NumPy。请在运行本脚本的 Python 环境里安装或修复 NumPy。')
    try:
        rate=parse_rate(a.fps)
        if not 1<=a.limit<=900 or min(a.at)<0 or max(a.at)>a.limit*rate or len(a.at)>24:
            p.error('use up to 24 cut frames in range, --limit 1..900 s')
        wav=read(a.wav,'wav',a.ffmpeg,a.limit)
        mp4=read(a.mp4,'mp4',a.ffmpeg,a.limit)
        result=audit(wav,mp4,rate,a.at,quiet=a.quiet_context)
        if a.same_mix_levels:
            x=y=None
            ticks=[stereo_tick(rate,r) for r in result['checks'] if position(r)]
            if ticks:
                x=read_stereo(a.wav,'wav',a.ffmpeg,a.limit,ticks)
                y=read_stereo(a.mp4,'mp4',a.ffmpeg,a.limit,ticks)
            add_levels(result,x,y)
        if a.quiet_context:
            result['quiet_note']=('检查点居中的 200 毫秒单声道波形去直流后低于检测门限时，标记哪一侧信号低。'
                                  '两边均低时仅在前后 0.4、1、2 秒处另找候选。周边匹配不能证明停顿内的同步。')
        print(json.dumps(result,ensure_ascii=True,allow_nan=False,separators=(',',':')))
    except (OSError,subprocess.SubprocessError):
        p.error('check local files, FFmpeg and first audio stream')
    except (ValueError,ArithmeticError,MemoryError) as e:
        p.error(str(e) or 'audio or time range not supported')


if __name__=='__main__':
    main()
