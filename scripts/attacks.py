"""Local onset candidates near supplied times only. No beat or instrument inference."""
import argparse
from collections import Counter
from fractions import Fraction as F
import json
import math
from pathlib import Path
import shutil
import subprocess
import wave

from beats import position
from frames import frame, nearest, timecode

try:
    import numpy as np
except ImportError:
    np = None


def require(ok, message):
    if not ok:
        raise ValueError(message)


def local(text):
    # Check before filesystem access, including UNC and Windows device paths.
    def check(s):
        s = str(s).replace("\\", "/")
        require(s and not s.startswith("//") and "://" not in s and ":" not in s[2:],
                "只读取本地文件，不能使用网址或网络共享路径")
    check(text)
    path = Path(text).resolve()
    check(path)
    require(path.is_file(), "请指定已存在的本地文件")
    return path


def read_pcm(path, start, stop):
    with wave.open(str(path), "rb") as src:
        sr, ch, size = src.getframerate(), src.getnchannels(), src.getsampwidth()
        require(8000 <= sr <= 192000 and 1 <= ch <= 8 and size in (1, 2, 3, 4),
                "请用 8–192 kHz、1–8 声道的整数 PCM WAV，或指定 --ffmpeg")
        first = math.floor(start * sr)
        require(first < src.getnframes(), "目标超出音频")
        src.setpos(first)
        raw = src.readframes(math.ceil(stop * sr) - first)
    require(len(raw) % (size * ch) == 0, "PCM 音频数据不完整")
    if size == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = (b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16)
        v = (v ^ 8388608) - 8388608
    elif size == 1:
        v = np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128
    else:
        v = np.frombuffer(raw, dtype="<i" + str(size))
    return v.reshape(-1, ch) / float(1 << (8*size-1)), sr, first


def read_ffmpeg(path, exe, stream, start, stop):
    # Restrict inputs to ordinary media demuxers, never playlists or URLs.
    formats = {".mov":"mov", ".mp4":"mov", ".m4a":"mov", ".m4v":"mov",
               ".mkv":"matroska", ".webm":"matroska", ".avi":"avi",
               ".wav":"wav", ".mp3":"mp3", ".flac":"flac", ".aac":"aac", ".ogg":"ogg"}
    fmt = formats.get(path.suffix.lower())
    require(fmt, "仅支持常见本地音视频容器，不能读取播放列表")
    sr = 24000
    first, end = math.floor(start*sr), math.ceil(stop*sr)
    # Seek relative to the container. A delayed stream can start after this
    # window begins. Preserve that gap in the analysis buffer instead of
    # labelling its first decoded sample as the start of the requested window.
    cmd = [str(exe), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "file", "-f", fmt, "-ss", f"{first/sr:.9f}",
           "-i", str(path), "-map", f"0:a:{stream}", "-vn", "-sn", "-dn",
           "-af", f"aresample={sr}:async=1:first_pts=0",
           "-t", f"{(end-first)/sr:.9f}", "-ac", "2", "-ar", str(sr), "-f", "f32le", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, timeout=40)
    require(not p.returncode and len(p.stdout) % 8 == 0, "FFmpeg 未能读取片段，请核对文件、音轨或入点")
    return np.frombuffer(p.stdout, dtype="<f4").reshape(-1, 2).astype(float), sr, first


def peaks(x, sr, band):
    """Compare power before/after each 1 ms step. Sum channel powers, never waveforms."""
    require(np.isfinite(x).all(), "音频含非有限值")
    if len(x) < .008*sr:
        return []
    # Suppress weak leakage around file edges, especially a steady tone's
    # reflection in an otherwise empty band. DC is not an attack.
    x = x - np.mean(x, axis=0)
    if np.max(np.abs(x)) < 1e-5:
        return []
    span = round(.002*sr)
    power = np.r_[0., np.cumsum(np.mean(x*x, axis=1))]
    floor = .008 * np.sqrt(np.max(power[span:]-power[:-span]) / span)
    # Reflect edges, then use smooth frequency transitions to reduce ringing.
    pad = round(.04*sr)
    n = len(x) + 2*pad
    freq = np.fft.rfftfreq(n, 1/sr)
    def lowpass(hz):
        return .5 + .5*np.cos(np.pi*np.clip((freq/hz-.75)*2, 0, 1))
    a, b, c, d = (lowpass(k) for k in (32, 220, 2000, 10000))
    spec = np.fft.rfft(np.pad(x, ((pad,pad),(0,0)), mode="reflect"), axis=0)
    hits = []
    centers = np.arange(0, len(x), max(1, round(sr/1000)))
    for name, filt, width in (("low", b-a, 14), ("mid", c-b, 5), ("high", d-c, 3)):
        if band not in ("all", name):
            continue
        y = np.fft.irfft(spec*filt[:, None], n=n, axis=0)[pad:pad+len(x)]
        energy = np.mean(y*y, axis=1)
        k = round(sr*width/1000)
        idx = centers[(centers >= k) & (centers+k <= len(x))]
        if len(idx) < 3:
            continue
        # Triangular weights give the samples nearest the split priority.
        # Flat windows can place the same short click several ms too early.
        total = np.r_[0., np.cumsum(energy)]
        area = np.r_[0., np.cumsum(total)]
        norm = 2/(k*(k+1))
        rms = np.sqrt(np.maximum(0, (area[idx+k+1]-area[idx+1]-k*total[idx])*norm))
        prev = np.sqrt(np.maximum(0, (k*total[idx]-area[idx]+area[idx-k])*norm))
        rise = rms-prev
        noise = np.median(np.abs(rise))
        limit = max(1e-5, floor, noise*6, .06*float(rms.max()))
        mask = (rise > limit) & (rms > 1.65*prev)
        mask[1:-1] &= (rise[1:-1] >= rise[:-2]) & (rise[1:-1] > rise[2:])
        mask[[0,-1]] = False
        accepted = []
        for j in np.flatnonzero(mask)[np.argsort(-rise[mask])]:
            sample = int(idx[j])
            if all(abs(sample-t) >= 2*k for t in accepted):
                hits.append((sample, float(rise[j]), name))
                accepted.append(sample)
    return hits


def analyze(x, sr, first, target, radius, fps, music_in, band, total=None):
    center = (target + music_in)*sr - first
    require(0 <= center < len(x), "目标时刻超出可读音频")
    edge = (min(center, len(x)-center) < (radius+F(16,1000))*sr or
            target < radius or (total is not None and (target+radius)*fps >= total))
    groups = []
    for sample, strength, name in sorted(peaks(x,sr,band), key=lambda h: -h[1]):
        t = F(first+sample,sr)-music_in
        if abs(sample-center) > radius*sr or t < 0 or (total is not None and t*fps >= total):
            continue
        same = next((g for g in groups if abs(g[0]-sample) <= .004*sr), None)
        if same is None:
            groups.append((sample, strength, [name]))
        else:
            same[2].append(name)
    candidates = []
    for sample, strength, names in sorted(groups):
        file_s = F(first+sample, sr)
        t = file_s - music_in
        delta = t-target
        candidates.append(dict(timeline_s=round(float(t),8), file_s=round(float(file_s),8),
                               timeline_exact=f"{t}s",
                               frame=nearest(t*fps), containing_frame=int(t*fps),
                               delta_ms=round(float(delta*1000),4),
                               delta_frames=round(float(delta*fps),6), bands=sorted(set(names)),
                               rise_rms=round(strength,7)))
        # At a picture boundary a single analysis step may change which
        # picture contains this candidate. Never move the candidate itself.
        edge_frame = nearest(t*fps)
        offset = t - F(edge_frame)/fps
        if (edge_frame > 0 and (total is None or edge_frame < total)
                and abs(offset)*sr <= max(1, round(sr/1000))):
            candidates[-1]["near_boundary"] = dict(
                picture_frames=[edge_frame-1, edge_frame],
                offset_ms=round(float(offset*1000),6),
                note="离相邻画面的边界不超过一个扫描步长。回看两帧并复听，步长不是误差上限。")
    counts = Counter(c["frame"] for c in candidates)
    contained = Counter(c["containing_frame"] for c in candidates)
    item = dict(target_s=round(float(target),8), target_frame=nearest(target*fps),
                analysis_hz=sr, target_containing_frame=int(target*fps),
                status="review" if candidates else "no_clear_peak", edge_window=edge,
                same_interval=[f for f,n in contained.items() if n>1],
                same_frame=[f for f,n in counts.items() if n>1 and f!=total], candidates=candidates)
    if total is not None and (total in counts or item["target_frame"] == total):
        item["end_boundary"] = dict(frame=total, last_picture_frame=total-1,
                                    note="参考时刻或候选取整到了结束边界，这一格没有画面。")
    return item


def main():
    p = argparse.ArgumentParser(description="只找指定时刻附近的起音候选，供人工复听。")
    p.add_argument("media", help="本地整数 PCM WAV。视频或其他格式请指定 --ffmpeg")
    p.add_argument("--fps", type=F, required=True, help="序列帧率，例如 24000/1001")
    p.add_argument("--target", action="append", required=True, help="帧号、分数帧、时码或 3.25s，可重复")
    p.add_argument("--radius-ms", type=int, default=120, help="目标前后各查 10–500 毫秒")
    p.add_argument("--band", choices=("all","low","mid","high"), default="all")
    p.add_argument("--origin", help="序列起始时码，只影响时码输入")
    p.add_argument("--music-in", type=F, default=F(0), help="序列零点对应的文件秒数")
    p.add_argument("--total", type=int, help="可选的序列总帧数，排除序列以外的候选并提示取整到片尾的情况")
    p.add_argument("--stream", type=int, default=0, help="音频流编号，从零起")
    p.add_argument("--ffmpeg", help="显式指定本地 ffmpeg 可执行文件或 ffmpeg 命令")
    try:
        args = p.parse_args()
        require(np is not None, "请安装 NumPy")
        timecode(0, args.fps)
        if args.origin:
            frame(args.origin, args.fps)
        require(args.music_in>=0 and args.stream>=0 and 10<=args.radius_ms<=500 and len(args.target)<=16,
                "入点和音轨编号不能为负，每次最多 16 个目标，半径 10–500 毫秒")
        path = local(args.media)
        if args.ffmpeg:
            exe = shutil.which("ffmpeg") if args.ffmpeg == "ffmpeg" else args.ffmpeg
            require(exe, "请指定本地 FFmpeg")
            exe = local(exe)
        else:
            require(path.suffix.lower()==".wav" and args.stream==0, "非 WAV 或其他音轨请指定 --ffmpeg")
        radius = F(args.radius_ms,1000)
        targets = []
        for key in args.target:
            pos = position(key,args.fps,args.origin) if ":" in key or key.endswith("s") else F(key)
            require(pos>=0 and (args.total is None or pos<args.total), "目标必须在序列范围内，结束点不含")
            target = pos/args.fps
            mid = target+args.music_in
            margin = radius+F(50,1000)
            start, stop = max(F(0),mid-margin), mid+margin
            data = (read_ffmpeg(path,exe,args.stream,start,stop) if args.ffmpeg
                    else read_pcm(path,start,stop))
            item = analyze(*data,target,radius,args.fps,args.music_in,args.band,args.total)
            targets.append(dict(input=key, **item))
        report = dict(fps=str(args.fps), music_in=str(args.music_in), radius_ms=args.radius_ms,
                      total=args.total,
                      band=args.band, stream=args.stream, targets=targets,
                      note="请回听前后，核对实际重音和动作。正差表示候选较晚。same_frame 指同一最近帧首，"
                           "same_interval 指同一帧区间。"
                           "无明显峰不代表空拍。边缘窗口可能漏检，渐强或密集起音可能合并。"
                           "只标频段能量上升，不判断乐器或拍位。")
        print(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError, ArithmeticError, OSError, EOFError, wave.Error, subprocess.TimeoutExpired) as e:
        p.error(str(e) or "无法解析音频，请核对文件或指定 --ffmpeg")


if __name__ == "__main__":
    main()
