"""Independent whole-song PCM search for short continuous takes. No media output."""
import argparse
import json
import math
from pathlib import Path
import subprocess


def search(cam, song):
    import numpy as np
    sr = 8000
    win = 4 * sr
    if len(cam) < 3 * win or len(song) < len(cam):
        return dict(status='review', offset_s=None, windows=[],
                    diagnostics=dict(warnings=['insufficient_coverage']))
    # Only valid starts are scored. Circular FFT tails cannot wrap into these samples.
    n = 1 << (len(song)-1).bit_length()
    # First differences suppress room rumble. Avoid a synthetic step at either start.
    y = np.diff(np.asarray(song, dtype=float), prepend=float(song[0]))
    cam = np.diff(np.asarray(cam, dtype=float), prepend=float(cam[0]))
    fft = np.fft.rfft(y, n)
    sums = np.r_[0., np.cumsum(y)]
    power = np.r_[0., np.cumsum(y*y)]
    energy = power[win:] - power[:-win] - (sums[win:] - sums[:-win])**2/win
    norm = np.sqrt(np.maximum(energy, 1e-12))
    count = min(9, len(cam)//win)
    windows = []
    for i in np.linspace(0, len(cam)-win, count, dtype=int):
        x = cam[i:i+win].astype(float)
        x -= x.mean()
        c = np.fft.irfft(fft * np.conj(np.fft.rfft(x, n)), n)[:len(norm)]
        c /= norm * max(np.sqrt(np.sum(x*x)), 1e-9)
        c[energy < win*1e-12] = 0
        j = int(np.argmax(np.abs(c)))
        peak = float(c[j])
        c[max(0,j-800):j+801] = 0
        gap = abs(peak)-float(np.max(np.abs(c)))
        windows.append(dict(camera_s=int(i)/sr, offset_s=(j-int(i))/sr,
                            correlation=round(peak,5), gap=round(gap,5),
                            reliable=abs(peak)>=.075 and gap>=max(.025,.18*abs(peak))))
    good = [w for w in windows if w['reliable']]
    warnings = []
    if len(good)<max(3, math.ceil(.75*count)) or not windows[0]['reliable'] or not windows[-1]['reliable']:
        warnings.append('weak_or_competing_peaks')
    if not any(.3 <= (w['camera_s']+2)*sr/len(cam) <= .7 for w in good):
        warnings.append('weak_middle')
    offsets = [w['offset_s'] for w in good]
    spread = round(float(np.ptp(offsets))*1000,3) if good else None
    median = float(np.median(offsets)) if good else None
    if good:
        if spread > 8 or abs(offsets[-1]-offsets[0]) > .005001:
            warnings.append('variation_or_drift')
        if median < 0 or median*sr+len(cam) > len(song):
            warnings.append('take_not_covered')
        # Adjacent lobes of a high-pass correlation can have opposite signs.
        if spread > 1 and len({w['correlation']>0 for w in good}) != 1:
            warnings.append('inconsistent_polarity')
    return dict(status='review' if warnings else 'candidate', offset_s=None if warnings else median,
                windows=windows, diagnostics=dict(warnings=warnings, spread_ms=spread,
                unique_windows=len(good),scope='audio_only_check_motion_and_speaker_delay'))


def main():
    a = argparse.ArgumentParser(description='Search complete reference for a continuous take starting at camera audio zero.')
    a.add_argument('video',type=Path)
    a.add_argument('music',type=Path)
    a.add_argument('--seconds',type=float,required=True,help='camera audio seconds from start, 12 to 120')
    a.add_argument('--picture-zero',action='store_true')
    a.add_argument('--stream',type=int,default=0)
    a.add_argument('--camera-channel',choices=['mix','left','right'],default='mix')
    a.add_argument('--ffmpeg',default='ffmpeg')
    p=a.parse_args()
    if not 12<=p.seconds<=120 or p.stream<0:
        a.error('Use sync.py for long, very short or discontinuous takes. Stream must be nonnegative.')
    try:
        import sync
        origin=sync.first_pts(p.video,p.ffmpeg,p.stream) if p.picture_zero else None
        cam=sync.read(p.video,p.ffmpeg,p.stream,p.seconds,channel=p.camera_channel)
        cut={}
        song=sync.read(p.music,p.ffmpeg,0,600,coverage=cut,role='reference')
        if cut['reference'] or len(cam)<round(p.seconds*8000)-1:
            result=dict(status='review',offset_s=None,windows=[],
                        diagnostics=dict(warnings=['reference_truncated_or_camera_short']))
        else:
            result=search(cam,song)
        sync.add_picture_zero(result,origin,[])
        result.update(camera_channel=p.camera_channel,camera_stream=p.stream,seconds=p.seconds)
        if origin and result['picture_offset_s'] is not None:
            t=result['picture_offset_s']
            if t < 0 or t+p.seconds>len(song)/8000:
                result.update(status='review',offset_s=None,picture_offset_s=None)
                result['diagnostics']['warnings'].append('picture_not_covered')
    except (ImportError,OSError,ValueError,subprocess.CalledProcessError) as ex:
        a.error(str(ex))
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    main()
