"""Compare on-camera sound with a local source. Offsets and cue checks, no audio output."""
import argparse
import json
import math
import re
from pathlib import Path
import subprocess
try:
    import numpy as np
except ImportError:
    if __name__ != '__main__':
        raise
    np = None  # Argument help remains usable without optional modules.


def require_stereo(path, ff, stream):
    """Check the selected input before pan. Never turn mono into a fake second side."""
    cmd = [ff, '-nostdin', '-nostats', '-hide_banner', '-v', 'info', '-i', str(path.resolve()),
           '-map', f'0:a:{stream}', '-af', 'ashowinfo', '-frames:a', '1', '-f', 'null', '-']
    check = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    log = check.stderr.decode('utf8', errors='replace')
    first = [s for s in log.splitlines() if re.search(
        r'\[Parsed_ashowinfo_\d+[^\]]*\]\s+n:\s*0\s+pts:', s)]
    if (check.returncode or len(first) != 1 or
            not re.search(r'\bchannels:\s*2\s+chlayout:\s*stereo\s', first[0])):
        raise ValueError('选单边须确认相机音轨为双声道立体声。请核对 --stream 或去掉 --camera-channel')


def read(path, ff, stream, limit, *, coverage=None, role=None, channel='mix'):
    if not path.is_file():
        raise ValueError(f'找不到本地素材 / {path.name}')
    side = []
    if channel != 'mix':
        if channel not in ('left', 'right'):
            raise ValueError('请选择 mix、left 或 right')
        require_stereo(path, ff, stream)
        side = ['-af', 'pan=mono|c0=' + ('c0' if channel == 'left' else 'c1')]
    cmd = [ff, '-nostdin', '-v', 'error', '-i', str(path.resolve()), '-map', f'0:a:{stream}',
           *side, '-t', str(limit if coverage is None else limit+.01),
           '-ac', '1', '-ar', '8000', '-f', 'f32le', '-']
    x = np.frombuffer(subprocess.check_output(cmd), '<f4')
    if coverage is not None:
        # Inspect a 10 ms guard beyond the search range, never use it to vote.
        cap = round(limit*8000)
        coverage[role] = len(x) > cap
        x = x[:cap]
    if len(x) < 32000 or np.max(np.abs(x)) < 1e-6 or not np.isfinite(x).all():
        raise ValueError(f'无有效音频或不足 4 秒 / {path.name}')
    return x


def first_pts(path, ff, stream):
    """Report the relative start of the first decoded picture and selected audio.
    The audio under comparison is unpadded. A start difference is not drift.
    """
    if not path.is_file():
        raise ValueError(f'找不到本地素材 / {path.name}')
    cmd = [ff, '-nostdin', '-nostats', '-hide_banner', '-v', 'info', '-i', str(path.resolve()),
           '-map', '0:V:0', '-map', f'0:a:{stream}', '-vf', 'showinfo=checksum=0',
           '-af', 'ashowinfo', '-frames:v', '1', '-frames:a', '1', '-f', 'null', '-']
    log = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if log.returncode:
        raise ValueError('无法读首幅画面和所选相机声的时间戳。核对轨号和 FFmpeg。只有声音时不要传 --picture-zero。')
    text = log.stderr.decode('utf8', errors='replace')

    def stamp(kind):
        hits = re.findall(r'\[Parsed_' + kind + r'showinfo_\d+[^\]]*\]\s+n:\s*0\s+pts:\s*-?\d+\s+pts_time:\s*(\S+)', text)
        if len(hits) != 1:
            raise ValueError('首帧时间戳不可确认。去掉 --picture-zero 只查音轨，再人工核对起点。')
        value = float(hits[0])
        if not math.isfinite(value):
            raise ValueError('首帧时间戳无效')
        return value

    v, a = stamp(''), stamp('a')
    return dict(first_video_s=v, first_audio_s=a, video_minus_audio_s=round(v-a, 8),
                scope='first_decoded_picture_to_first_decoded_music_sample_assuming_continuous_pts')


def cue_times(cues, origin, samples):
    # --at is in picture seconds only with the explicit flag. No silent clamping.
    if origin is None:
        return cues
    audio = []
    for t in cues:
        if not math.isfinite(t) or t < 0:
            raise ValueError('以首画面起算的核对点必须是非负秒数')
        u = round(t + origin['video_minus_audio_s'], 8)
        if not 0 <= u < samples / 8000:
            raise ValueError(f'{t:g} 秒换算后不在本次读取的相机声内，请另选有声音的位置或增大 --limit')
        audio.append(u)
    return audio


def add_picture_zero(result, origin, cues):
    if origin is None:
        return
    delta = origin['video_minus_audio_s']
    result['origin'] = origin
    off = result['offset_s']
    result['picture_offset_s'] = None if off is None else round(off + delta, 6)
    if delta:
        result['diagnostics']['warnings'].append('different_stream_starts')
    for t, w in zip(cues, result.get('cue_checks', ())):
        w['cue_picture_s'] = t


def features(x):
    win = np.lib.stride_tricks.sliding_window_view(x, 512)[::80]
    blocks = []
    hann = np.hanning(512)
    for i in range(0, len(win), 2000):
        spec = np.abs(np.fft.rfft(win[i:i+2000]*hann))[:,4:180]
        blocks.append(np.log(spec.reshape(-1,44,4).mean(2)+.0001))
    d = np.diff(np.concatenate(blocks), axis=0)
    return d/(np.linalg.norm(d,axis=1,keepdims=True)+1e-7)


def rank(s, j):
    idx = int(np.argmax(s))
    peak = float(s[idx])
    z = float((peak-s.mean())/(s.std()+1e-8))
    other = s.copy()
    other[max(0,idx-25):idx+26] = -1
    return dict(camera_s=float(j/100), offset_s=float((idx-j)/100),
                z=round(z,2), gap=round(peak-float(other.max()),4))


def diagnostics(found, valid):
    # Describe all strong windows, including those outside the winning cluster.
    tied = sum(w['z'] >= 5 and w['gap'] <= .006 for w in found)
    warnings = []
    if tied:
        warnings.append('competing_peaks')
    if len(valid) < 3:
        warnings.append('few_unique_windows')
    spread = change = None
    if len(valid) >= 2:
        ms = np.array([round(w['offset_s']*1000) for w in valid])
        spread = int(np.ptp(ms))
        if len(valid) >= 4:
            change = int(np.median(ms[-2:])-np.median(ms[:2]))
        if spread >= 20:
            warnings.append('offset_variation')
            # A single jump or a back-and-forth wobble is not evidence of drift.
            steps = np.diff(ms)
            if (len(ms) >= 5 and abs(change) >= 20 and abs(change) >= .7*spread
                    and np.abs(steps).max() <= .5*spread
                    and np.abs(steps).sum() <= 1.5*spread):
                warnings.append('possible_drift')
    return dict(warnings=warnings, unique_windows=len(valid), competing_windows=tied,
                spread_ms=spread, end_minus_start_ms=change,
                scope='audio_only_speaker_delay_and_motion_unverified')


def match(cam, song, cues=()):
    x, y = features(cam), features(song)
    length = min(400, len(x)//3, len(y)//3)
    n = 1 << (len(y)+length-1).bit_length()
    starts = np.unique(np.linspace(0,len(x)-length,9,dtype=int)).tolist()
    centers = []
    for t in cues:
        if not math.isfinite(t) or not 0 <= t < len(cam)/8000:
            raise ValueError('核对点须落在本次读取的相机音轨内，以秒为单位')
        centers.append(min(len(x)-length, max(0, round(t*100)-length//2)))
    # Extra cue windows must never vote for the global candidate.
    all_starts = sorted(set(starts+centers))
    scores = {j:np.zeros(n//2+1,complex) for j in all_starts}
    for i,col in enumerate(y.T):
        ref = np.fft.rfft(col,n)
        for j in all_starts:
            scores[j] += ref*np.fft.rfft(x[j:j+length,i][::-1],n)
    for j in all_starts:
        scores[j] = np.fft.irfft(scores[j],n)[length-1:len(y)]/length
    found = []
    for j in starts:
        if np.max(scores[j]) >= .025:
            found.append(rank(scores[j],j))
    valid = [m for m in found if m['z'] >= 5 and m['gap'] > .006]

    def cluster(m):
        return [q for q in valid if abs(q['offset_s']-m['offset_s']) <= .040001]

    best = max((cluster(m) for m in valid), key=lambda ms:(len(ms),sum(m['z'] for m in ms)), default=[])
    ok = len(best) >= 3 and len(best)>len(valid)/2 and best[-1]['camera_s']-best[0]['camera_s']>=length/100
    candidate = round(float(np.median([m['offset_s'] for m in best])),4) if ok else None
    for w in found:
        w['supports_candidate'] = ok and w in best
    result = dict(status='candidate' if ok else 'review', offset_s=candidate,
                  agreement=len(best), tested=len(starts), window_s=length/100, windows=found,
                  diagnostics=diagnostics(found, valid))
    if not cues:
        return result
    checks = []
    for cue,j in zip(cues,centers):
        s = scores[j]
        leader = rank(s,j)
        item = dict(cue_camera_s=cue, window_start_s=round(j/100,2),
                    strongest_offset_s=leader['offset_s'], z=leader['z'], gap=leader['gap'],
                    status='review')
        if ok:
            item['expected_song_s'] = round(cue+candidate,4)
            # A local maximum near the prediction is not independent confirmation.
            center = j+round(candidate*100)
            if center < 0 or center >= len(s):
                item['status'] = 'outside_reference'
            else:
                left, right = max(0, center-25), min(center+26,len(s))
                idx = left+int(np.argmax(s[left:right]))
                item['nearby_delta_ms'] = round(((idx-j)/100-candidate)*1000,2)
                if max(s) >= .025 and leader['z'] >= 5 and leader['gap'] > .006:
                    if abs(leader['offset_s']-candidate) <= .040001:
                        item['status'] = 'consistent'
                    else:
                        item['status'] = 'different_peak'
        checks.append(item)
    result['cue_checks'] = checks
    if ok and any(c['status'] != 'consistent' for c in checks):
        result['diagnostics']['warnings'].append('check_cues')
    return result


def refine(cam, song, result):
    """Recheck at 8 kHz without changing the coarse fit."""
    rows=[]
    for w in result.get('windows', []):
        if not w.get('supports_candidate'):
            continue
        i=round(w['camera_s']*8000)
        n=24000
        k=i+round(result['offset_s']*8000)
        lo,hi=max(0,k-240),min(len(song)-n,k+240)
        if hi<=lo or i+n>len(cam):
            continue
        x=cam[i:i+n].astype(float)
        x-=x.mean()
        y=song[lo:hi+n].astype(float)
        cross=np.fft.irfft(np.fft.rfft(y,32768)*np.conj(np.fft.rfft(x,32768)))[:hi-lo+1]
        s=np.r_[0.,np.cumsum(y)]
        e=np.r_[0.,np.cumsum(y*y)]
        power=e[n:]-e[:-n]-(s[n:]-s[:-n])**2/n
        coeff=cross/np.sqrt(np.maximum(power*np.sum(x*x),1e-20))
        j=int(np.argmax(np.abs(coeff)))
        rows.append(dict(camera_s=w['camera_s'],offset_s=(lo+j-i)/8000,
                         correlation=round(float(coeff[j]),5),edge=j in (0,hi-lo)))
    good=[w for w in rows if not w['edge'] and abs(w['correlation'])>=.05]
    data=dict(status='review',windows=rows,rate=8000)
    if result.get('status')=='candidate' and len(good)>=max(3,len(rows)*.6):
        offsets=[w['offset_s'] for w in good]
        median=float(np.median(offsets))
        if max(offsets)-min(offsets)<=.008 and good[-1]['camera_s']-good[0]['camera_s']>=.5*(len(cam)/8000-4):
            data.update(status='candidate',offset_s=median)
            if 'origin' in result:
                data['picture_offset_s']=round(median+result['origin']['video_minus_audio_s'],7)
    return data


if __name__ == '__main__':
    a = argparse.ArgumentParser(description='歌曲秒数 = 相机声音秒数 + offset_s。只读，按 10 ms 估计。',
        epilog='candidate 只表明声音有匹配候选。检查 diagnostics.warnings、各窗偏移及核对点，另查动作。')
    a.add_argument('video',type=Path)
    a.add_argument('music',type=Path)
    a.add_argument('--ffmpeg',default='ffmpeg')
    a.add_argument('--stream',type=int,default=0,help='相机音轨编号，从 0 开始')
    a.add_argument('--camera-channel', choices=('mix','left','right'), default='mix',
                   help='只改变相机参考声的分析。默认混为单声道，确认立体声后可分别试 left 和 right，原曲不变')
    a.add_argument('--limit',type=float,default=600,help='每个输入最多读取的秒数，默认 600')
    a.add_argument('--camera-limit',type=float,help='仅限制相机分析秒数，不截短歌曲搜索范围')
    a.add_argument('--picture-zero',action='store_true',
                   help='核对首画面与首音的起点差。--at 改从首画面起算，另给 picture_offset_s。仅用于连续时间戳、尚未补偿的原片')
    a.add_argument('--at',action='append',type=float,default=[],
                   help='相机声起算的核对点，单位秒。加 --picture-zero 时从首画面起算。可重复，不改变总偏移')
    a.add_argument('--refine',action='store_true',help='另列多段 PCM 相关峰，不改变原对音结果')
    p = a.parse_args()
    if np is None:
        a.error('对音需要 NumPy。请在运行本脚本的 Python 环境里安装或修复 NumPy。')
    try:
        if p.stream < 0 or not math.isfinite(p.limit) or p.limit < 4:
            raise ValueError('音轨编号须非负，读取范围至少 4 秒')
        cut = {}
        origin = first_pts(p.video, p.ffmpeg, p.stream) if p.picture_zero else None
        cap = p.limit if p.camera_limit is None else p.camera_limit
        if not math.isfinite(cap) or cap < 4:
            raise ValueError('相机分析至少需要 4 秒')
        cam = read(p.video,p.ffmpeg,p.stream,cap,coverage=cut,role='camera',channel=p.camera_channel)
        cues = cue_times(p.at, origin, len(cam))
        song = read(p.music,p.ffmpeg,0,p.limit,coverage=cut,role='reference')
        r = match(cam,song,cues)
        add_picture_zero(r, origin, p.at)
        if p.refine:
            r['refinement']=refine(cam,song,r)
        if p.camera_channel != 'mix':
            r['camera_channel'] = p.camera_channel
            r['camera_stream'] = p.stream
        r['diagnostics']['truncated'] = cut
        if cut.get('reference'):
            r['diagnostics']['next_step']='歌曲搜索范围不完整。去掉短 --limit 或增至覆盖完整歌曲，只限制相机请用 --camera-limit。'
        for role, truncated in cut.items():
            if truncated:
                r['diagnostics']['warnings'].append(role+'_truncated')
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        a.error(str(e))
    print(json.dumps(r,ensure_ascii=False,indent=2))
