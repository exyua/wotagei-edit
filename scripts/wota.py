"""Fast, deterministic execution layer for wotagei-edit.

This module never replaces the existing analysis/editing scripts. It packages
their proven pieces into a short, cache-aware path for single-camera album
openings and exposes inspection, rendering, verification and timing helpers.
All decisions are derived from the supplied media; no song-specific values
are embedded.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess as sp
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


def even(x: float) -> int:
    return int(round(float(x) / 2.0)) * 2


def clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, v))


def jdump(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def file_stamp(path: Path) -> dict:
    st = path.stat()
    stamp = {"path": str(path.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    if st.st_size <= 8 * 1024**2:
        stamp["sha256"] = sha256_file(path)
    return stamp


def find_tool_file() -> Path | None:
    for candidate in (Path.cwd() / "本机工具.txt", ROOT / "本机工具.txt"):
        if candidate.is_file():
            return candidate
    return None


def tool_settings(explicit_ffmpeg: str | None = None, explicit_font: str | None = None) -> tuple[str, str]:
    text = ""
    tool_file = find_tool_file()
    if tool_file:
        text = tool_file.read_text(encoding="utf-8-sig", errors="replace")
    ffmpeg = explicit_ffmpeg or os.environ.get("WOTA_FFMPEG")
    if not ffmpeg:
        m = re.search(r"^\s*FFmpeg\s+(.+?\.exe)\s*$", text, re.M | re.I)
        if m:
            ffmpeg = m.group(1).strip().strip('"')
    if not ffmpeg:
        ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not Path(ffmpeg).is_file():
        raise SystemExit("找不到 FFmpeg：传入 --ffmpeg、设置 WOTA_FFMPEG，或在 本机工具.txt 写明 FFmpeg 路径")
    font = explicit_font or os.environ.get("WOTA_FONT")
    if not font:
        m = re.search(r"([A-Za-z]:[/\\][^\r\n]+?\.(?:ttf|ttc|otf))", text, re.I)
        if m:
            font = m.group(1).strip().strip('"')
    if not font:
        font = "C:/Windows/Fonts/yumindb.ttf"
    if font and not Path(font).is_file() and explicit_font != "":
        raise SystemExit(f"找不到字体文件：{font}（传入 --font 指定日文字体）")
    return str(Path(ffmpeg)), str(font)


def run_capture(args, timeout: int = 300) -> sp.CompletedProcess:
    return sp.run([str(a) for a in args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def raw_bytes(ffmpeg: str, args, timeout: int = 300) -> bytes:
    return sp.check_output([ffmpeg, "-v", "error", "-nostdin", *map(str, args)], timeout=timeout)


def probe_media(ffmpeg: str, video: Path, music: Path) -> dict:
    if not video.is_file():
        raise SystemExit(f"找不到视频：{video}")
    if not music.is_file():
        raise SystemExit(f"找不到歌曲：{music}")
    vlog = run_capture([ffmpeg, "-hide_banner", "-i", str(video)]).stderr
    mlog = run_capture([ffmpeg, "-hide_banner", "-i", str(music)]).stderr
    vline = next((x for x in vlog.splitlines() if "Video:" in x), "")
    m = re.search(r"\b(\d{3,5})x(\d{3,5})\b", vline)
    if not m:
        raise SystemExit("无法读取视频分辨率")
    W, H = int(m.group(1)), int(m.group(2))
    fps_m = re.search(r"(\d+(?:\.\d+)?)\s+fps", vline)
    fps = float(fps_m.group(1)) if fps_m else 0.0
    if abs(fps - 25.0) > 0.001:
        raise SystemExit(f"此快速路径要求 25 fps SDR 素材；实测 {fps:g} fps，请走常规分层流程")
    if re.search(r"smpte2084|arib-std-b67|bt2020", vline, re.I):
        raise SystemExit("检测到 HDR/广色域输入；请走常规色彩流程")
    if re.search(r"rotation of (?!-?0\.00 degrees)|rotate\s*:\s*[1-9]", vlog, re.I):
        raise SystemExit("素材含旋转标记，请先核实方向并使用常规流程")
    if abs(W / H - 16 / 9) > 0.02:
        raise SystemExit(f"此快速路径要求 16:9 横屏；实测 {W}x{H}，请走常规构图流程")
    dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", vlog)
    vdur = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3)) if dur_m else 0.0
    mdur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", mlog)
    mdur = int(mdur_m.group(1)) * 3600 + int(mdur_m.group(2)) * 60 + float(mdur_m.group(3)) if mdur_m else 0.0

    def tag(name: str) -> str | None:
        tm = re.search(rf"^\s*{re.escape(name)}\s*:\s*(.+?)\s*$", mlog, re.M)
        return tm.group(1).strip() if tm else None

    cover_m = re.search(r"Video: .*?\b(\d{3,5})x(\d{3,5})\b", mlog)
    return {
        "width": W, "height": H, "fps": 25.0,
        "video_duration_s": round(vdur, 3), "music_duration_s": round(mdur, 3),
        "video_frames_available": int(math.floor(vdur * 25 + 1e-6)),
        "title": tag("TITLE") or video.stem, "artist": tag("ARTIST") or "",
        "cover": [int(cover_m.group(1)), int(cover_m.group(2))] if cover_m else None,
    }


def validate_format(ffmpeg: str, video: Path, music: Path, frames: int) -> dict:
    meta = probe_media(ffmpeg, video, music)
    if frames < 100 or frames > 3000:
        raise SystemExit("frames 需在 100–3000 之间（4–120 秒 @25 fps）")
    if frames > meta["video_frames_available"]:
        raise SystemExit(f"视频只有 {meta['video_frames_available']} 帧，不足 {frames} 帧")
    if meta["music_duration_s"] > 600:
        raise SystemExit("歌曲超过 600 秒，请用 sync.py 指定完整搜索范围")
    if frames / 25.0 > meta["music_duration_s"]:
        raise SystemExit("歌曲短于请求时长")
    return meta


def run_audio_sync(video: Path, music: Path, ffmpeg: str, frames: int) -> dict:
    import sync as syncmod
    import fast_offset

    camera_limit = frames / 25.0
    origin = syncmod.first_pts(video, ffmpeg, 0)
    coverage: dict = {}
    cam = syncmod.read(video, ffmpeg, 0, camera_limit, coverage=coverage, role="camera")
    song = syncmod.read(music, ffmpeg, 0, 600, coverage=coverage, role="reference")
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sync = pool.submit(syncmod.match, cam, song)
        f_fast = pool.submit(fast_offset.search, cam, song)
        coarse = f_sync.result()
        fast = f_fast.result()
    syncmod.add_picture_zero(coarse, origin, [])
    coarse["refinement"] = syncmod.refine(cam, song, coarse)
    if fast.get("offset_s") is not None:
        syncmod.add_picture_zero(fast, origin, [])

    sync_off = coarse.get("picture_offset_s")
    ref = coarse.get("refinement", {})
    ref_off = ref.get("picture_offset_s")
    fast_off = fast.get("picture_offset_s") if fast.get("offset_s") is not None else None
    coarse_ok = coarse.get("status") == "candidate" and sync_off is not None
    ref_ok = ref.get("status") == "candidate" and ref_off is not None
    fast_ok = fast.get("status") == "candidate" and fast_off is not None
    vals = []
    if ref_ok:
        vals.append(float(ref_off))
    if fast_ok:
        vals.append(float(fast_off))
    if not vals and coarse_ok:
        vals.append(float(sync_off))
    warnings: list[str] = []
    if not coarse_ok:
        warnings.append("sync_coarse_review")
    if not ref_ok:
        warnings.append("refinement_review")
    if not fast_ok:
        warnings.extend("fast_offset:" + str(w) for w in fast.get("diagnostics", {}).get("warnings", []))
    if vals:
        offset = float(np.median(vals))
        spread_ms = round((max(vals) - min(vals)) * 1000, 3) if len(vals) > 1 else None
        if len(vals) > 1 and max(vals) - min(vals) > 0.020:
            warnings.append("offset_disagreement")
        if len(vals) < 2 and not coarse_ok:
            warnings.append("single_offset_source")
    else:
        offset = None
        spread_ms = None
    status = "candidate" if vals and not any(w in ("sync_coarse_review", "refinement_review", "offset_disagreement") for w in warnings) and (ref_ok or fast_ok) else "review"
    if ref_ok and fast_ok and "offset_disagreement" not in warnings:
        status = "candidate"
    summary = {
        "status": status,
        "offset_s": None if offset is None else round(offset, 6),
        "offset_render_s": None if offset is None else round(offset, 3),
        "spread_ms": spread_ms,
        "sources": {"coarse": sync_off, "refinement": ref_off, "fast_offset": fast_off},
        "warnings": sorted(set(warnings)),
        "coverage": coverage,
        "raw": {"sync": coarse, "fast_offset": fast},
    }
    return summary


def decode_all(ffmpeg: str, video: Path, frames: int) -> tuple[np.ndarray, float]:
    t0 = time.monotonic()
    decoded = sp.run([ffmpeg, "-hide_banner", "-nostdin",
        "-i", str(video), "-map", "0:v:0", "-an", "-vf", "scale=480:270:flags=bilinear,showinfo=checksum=0",
        "-fps_mode", "passthrough", "-frames:v", str(frames), "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ], timeout=240, capture_output=True, check=True)
    raw = decoded.stdout
    pts = [float(v) for v in re.findall(rb"pts_time:\s*([-+\d.eE]+)", decoded.stderr)]
    if len(pts) < frames or any(abs(t - pts[0] - i/25) > .001 for i,t in enumerate(pts[:frames])):
        raise SystemExit("帧时间戳不符合恒定 25 fps，请用常规流程")
    expected = frames * 270 * 480 * 3
    if len(raw) != expected:
        raise SystemExit(f"缩略解码不足：{len(raw)}/{expected} 字节")
    return np.frombuffer(raw, np.uint8).reshape(frames, 270, 480, 3), time.monotonic() - t0


def _draw_label(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font, fill=(255, 255, 255, 255)) -> None:
    draw.text((x, y), text, font=font, fill=fill, stroke_width=2, stroke_fill=(0, 0, 0, 255))


def _label_font(size: int = 15):
    for p in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeuib.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            pass
    return ImageFont.load_default()


def analyze_and_plan_visual(a: np.ndarray, meta: dict, frames: int, plan_base: dict) -> tuple[dict, dict]:
    """Derive opening timing, subject clearance and crop candidates from frames."""
    small = a[:, ::2, ::2]
    n, sh, sw = small.shape[0], small.shape[1], small.shape[2]
    R = small[..., 0].astype(np.int16)
    G = small[..., 1].astype(np.int16)
    B = small[..., 2].astype(np.int16)
    orange = (R > 110) & (R > G + 35) & (R > B + 50) & (G < 190)
    orange[:, :, : int(sw * 0.08)] = False
    orange[:, :, int(sw * 0.92):] = False
    area = orange.reshape(n, -1).mean(axis=1)
    topy = np.full(n, -1, dtype=np.int16)
    for i in range(n):
        yy, xx = np.where(orange[i])
        if len(yy) > 20:
            topy[i] = int(np.percentile(yy, 2))
    bright = (R > 160) & (G > 70) & (R > G + 25) & (B < 150)
    bright[:, :, : int(sw * 0.12)] = False
    bright[:, :, int(sw * 0.88):] = False
    upper = bright.copy()
    upper[:, :, : int(sw * 0.25)] = False
    upper[:, :, int(sw * 0.75):] = False
    upper[:, : int(sh * 0.28), :] = False
    upper[:, int(sh * 0.62):, :] = False

    base_area = float(np.median(area[: min(30, n)]))
    area_thr = max(base_area * 5.0, 0.008)
    ignite = None
    for i in range(10, int(n * 0.75) - 1):
        if area[i] > area_thr and area[i + 1] > area_thr:
            ignite = i
            break
    warnings: list[str] = []
    raise_frame = None
    if ignite is None:
        warnings.append("no_clear_ignition")
        cut = clamp(int(round(n * 0.125)), 6, max(6, n - 26))
    else:
        lo, hi = ignite, min(n - 1, ignite + 30)
        cand = [(int(topy[i]), i) for i in range(lo, hi + 1) if topy[i] >= 0]
        if cand:
            min_y = min(y for y, _ in cand)
            first_min = next(i for y, i in cand if y == min_y)
            drop_ok = topy[ignite] >= 0 and min_y <= topy[ignite] * 0.94
            if drop_ok:
                cut = first_min
                raise_frame = first_min
            else:
                warnings.append("raise_not_detected")
                cut = min(n - 1, ignite + 4)
        else:
            warnings.append("raise_mask_empty")
            cut = min(n - 1, ignite + 4)
    cut = clamp(cut, 6, n - 26)
    intro = cut if cut <= 28 else min(cut, max(24, min(96, cut - 4)))
    intro = clamp(intro, 1, cut)
    W, H = meta["width"], meta["height"]
    top_action_src = int(int(topy[topy >= 0].min()) * H / sh) if np.any(topy >= 0) else 0

    ww = even(W)
    wh = even(round(ww * 7 / 16))
    if wh > H:
        wh = even(H)
        ww = even(round(wh * 16 / 7))
    wx = even((W - ww) / 2)
    wy = even((H - wh) / 2)
    if top_action_src and top_action_src - 24 < wy:
        wy = max(0, even(top_action_src - 24))
    wy = clamp(wy, 0, H - wh)

    cw = even(round(W * 2 / 3))
    ch = even(round(cw * 7 / 16))
    if ch > H:
        ch = even(H)
        cw = even(round(ch * 16 / 7))
    xlo, xhi = max(0, cut - 2), min(n - 1, cut + 1)
    xs = []
    for i in range(xlo, xhi + 1):
        yy, xx = np.where(upper[i])
        if len(xx) > 15:
            xs.extend([int(np.percentile(xx, 5)), int(np.percentile(xx, 95))])
    subject_cx_src = (min(xs) + max(xs)) / 2.0 * W / sw if xs else W / 2.0
    target_cx = 1440.0
    cx = clamp(even(subject_cx_src - target_cx * cw / 1920.0), 0, W - cw)
    bottom_margin = even(0.07 * wh)
    cy = even((wy + wh - bottom_margin) - ch)
    close_slice = topy[: cut + 1][topy[: cut + 1] >= 0]
    if close_slice.size:
        close_top = int(int(close_slice.min()) * H / sh)
        if close_top - 20 < cy:
            cy = max(0, even(close_top - 20))
    cy = clamp(cy, 0, H - ch)
    subject_out_x = round((subject_cx_src - cx) * 1920.0 / cw)
    if subject_out_x < 1040:
        warnings.append("close_subject_near_or_under_album")
    if top_action_src and top_action_src < wy + 12:
        warnings.append("arc_near_wide_top")

    opening_luma = float(a[: max(1, intro)].mean())
    gamma_close = 1.12 if opening_luma < 55 else 1.0
    peak_lo, peak_hi = min(n - 31, cut + 15), max(cut + 15, n - 31)
    if peak_hi > peak_lo:
        peak_frame = int(peak_lo + np.argmax(area[peak_lo: peak_hi + 1]))
    else:
        peak_frame = min(n - 1, cut + 20)
    plan = dict(plan_base)
    plan.update({
        "cut": int(cut), "intro": int(intro), "flash": True,
        "close": [int(cw), int(ch), int(cx), int(cy)],
        "wide": [int(ww), int(wh), int(wx), int(wy)],
        "gamma": [float(gamma_close), 1.0],
        "warnings": list(dict.fromkeys(list(plan_base.get("warnings", [])) + warnings)),
    })
    signals = {
        "ignite_frame": None if ignite is None else int(ignite),
        "raise_frame": None if raise_frame is None else int(raise_frame),
        "cut": int(cut), "intro": int(intro), "opening_luma": round(opening_luma, 2),
        "top_action_y_src": int(top_action_src), "subject_center_x_src": round(subject_cx_src, 1),
        "subject_center_x_out": int(subject_out_x), "album_overlay_ends_x": 960, "peak_frame": int(peak_frame),
    }
    return plan, signals


def build_plan_sheet(a: np.ndarray, plan: dict, signals: dict, work: Path) -> Path:
    n = a.shape[0]
    cut, intro = int(plan["cut"]), int(plan["intro"])
    font = _label_font(15)
    font_small = _label_font(13)
    cw, ch = 480, 270
    rows = 7
    sheet = Image.new("RGB", (cw * 4, ch * rows), (10, 10, 12))
    draw = ImageDraw.Draw(sheet, "RGBA")
    overview = sorted(set(int(round(i * (n - 1) / 11.0)) for i in range(12)))
    while len(overview) < 12:
        overview.append((overview[-1] + 1) % n)
    for j, idx in enumerate(overview[:12]):
        x, y = (j % 4) * cw, (j // 4) * ch
        sheet.paste(Image.fromarray(a[idx]), (x, y))
        _draw_label(draw, x + 5, y + 4, f"f{idx}", font)
    opening = [clamp(cut - 7 + j, 0, n - 1) for j in range(8)]
    for j, idx in enumerate(opening):
        x, y = (j % 4) * cw, (3 + j // 4) * ch
        sheet.paste(Image.fromarray(a[idx]), (x, y))
        if idx == cut:
            draw.rectangle((x + 2, y + 2, x + cw - 3, y + ch - 3), outline=(255, 220, 40, 255), width=5)
            _draw_label(draw, x + 5, y + 4, f"f{idx} CUT -> wide / flash", font, (255, 235, 80, 255))
        elif idx == cut - 1:
            draw.rectangle((x + 2, y + 2, x + cw - 3, y + ch - 3), outline=(255, 150, 50, 255), width=3)
            _draw_label(draw, x + 5, y + 4, f"f{idx} last close / flash start", font_small, (255, 190, 100, 255))
        else:
            _draw_label(draw, x + 5, y + 4, f"f{idx}", font)
    src_w, src_h = int(plan["width"]), int(plan["height"])
    close_frames = [0, intro // 2, max(0, cut - 6), cut - 1]
    wide_frames = [cut, min(n - 1, cut + 4), max(0, signals["peak_frame"]), max(0, n - 30)]
    cells = [("close", f) for f in close_frames] + [("wide", f) for f in wide_frames]
    for j, (kind, idx) in enumerate(cells):
        x, y = (j % 4) * cw, (5 + j // 4) * ch
        w0, h0, x0, y0 = plan["close"] if kind == "close" else plan["wide"]
        im = Image.fromarray(a[idx])
        crop = im.crop((x0 * im.width / src_w, y0 * im.height / src_h,
                        (x0 + w0) * im.width / src_w, (y0 + h0) * im.height / src_h)).resize((480, 210), Image.Resampling.LANCZOS)
        cell = Image.new("RGB", (cw, ch), (0, 0, 0))
        cell.paste(crop, (0, 30))
        cd = ImageDraw.Draw(cell, "RGBA")
        if kind == "close":
            cd.rectangle((0, 30, 240, 240), fill=(3, 8, 16, 110), outline=(255, 220, 90, 190), width=2)
            _draw_label(cd, 5, 32, "album overlay left 960", font_small, (255, 235, 150, 255))
            _draw_label(cd, 5, 3, f"CLOSE f{idx}  {w0}x{h0}+{x0}+{y0}", font_small)
        else:
            _draw_label(cd, 5, 3, f"WIDE f{idx}  {w0}x{h0}+{x0}+{y0}", font_small)
        sheet.paste(cell, (x, y))
    out = work / "plan.jpg"
    # Two 16:9 sheets keep each cell large enough for visual review without
    # extra crop/zoom commands from the operator.
    sheet.crop((0, 0, cw * 4, ch * 5)).save(out, quality=92)
    sheet.crop((0, ch * 5, cw * 4, ch * 7)).save(work / "plan_crops.jpg", quality=92)
    return out


def lrc_cues(lrc: Path, offset: float, frames: int, fps: float = 25.0, carry: bool = False, lrc_shift: float = 0.0) -> list[list]:
    import album_layers
    ns = SimpleNamespace(lrc=Path(lrc), lrc_shift=Fraction(str(lrc_shift)), offset=Fraction(str(offset)),
                         fps=Fraction(str(fps)), frames=frames, carry=carry, japanese_only=False)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        raw = album_layers.words(ns)
    return [[int(a_), int(b_), s] for a_, b_, s in raw]


def cmd_prepare(args) -> int:
    t_start = time.monotonic()
    ffmpeg, font = tool_settings(args.ffmpeg, args.font)
    paths = [args.video, args.music, args.lrc]
    if args.media_dir is not None:
        if any(paths) or not args.media_dir.is_dir():
            raise SystemExit("指定一个素材目录，或明确提供视频、歌曲、LRC 三个路径")
        media = [f for f in args.media_dir.iterdir() if f.is_file() and not f.is_symlink()]
        paths = []
        for kind, suffixes in (("视频", ".mp4 .mov .mkv .m4v .mxf .avi .mts .m2ts .webm"),
                               ("歌曲", ".flac .wav .m4a .mp3 .ogg .aac .opus .aiff .wma"),
                               ("歌词", ".lrc")):
            found = [f for f in media if f.suffix.lower() in suffixes.split()]
            if len(found) != 1:
                raise SystemExit(f"{kind}候选 {len(found)} 个，请明确传入三个文件路径")
            paths.append(found[0])
    if not all(paths):
        raise SystemExit("需要视频、歌曲、LRC 或 --media-dir")
    video, music, lrc = map(Path, paths)
    if not lrc.is_file():
        raise SystemExit(f"找不到 LRC：{lrc}")
    meta = validate_format(ffmpeg, video, music, args.frames)
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_frames = pool.submit(decode_all, ffmpeg, video, args.frames)
        f_sync = pool.submit(run_audio_sync, video, music, ffmpeg, args.frames)
        a, decode_s = f_frames.result()
        sync_data = f_sync.result()
    jdump(work / "sync.json", sync_data)
    if sync_data["offset_s"] is None:
        raise SystemExit("对音失败：未取得可靠入点，请查看 work/sync.json 并按 fast.md#对音复核 处理")
    offset = float(sync_data["offset_render_s"])
    title = args.title if args.title is not None else meta["title"]
    artist = args.artist if args.artist is not None else meta["artist"]
    base = {
        "schema": 1, "fps": 25.0, "frames": args.frames, "width": meta["width"], "height": meta["height"],
        "video": str(video), "music": str(music), "lrc": str(lrc),
        "font": font, "ffmpeg": ffmpeg, "work": str(work), "out": args.out,
        "sheet": str(work / "plan.jpg"), "crop_sheet": str(work / "plan_crops.jpg"),
        "title": title, "artist": artist, "offset": offset, "offset_raw": sync_data["offset_s"],
        "sync": {k: sync_data[k] for k in ("status", "offset_s", "offset_render_s", "spread_ms", "sources", "warnings")},
        "size": args.size, "tracking": args.tracking, "carry": bool(args.carry), "spin": 74.0,
        "lrc_shift": 0.0, "warnings": list(sync_data["warnings"]),
    }
    plan, signals = analyze_and_plan_visual(a, meta, args.frames, base)
    try:
        cues = lrc_cues(lrc, offset, args.frames, 25.0, bool(args.carry), 0.0)
    except Exception as exc:
        raise SystemExit(f"LRC 解析失败：{exc}")
    plan["cues"] = cues
    plan["signals"] = signals
    if not cues:
        plan["warnings"].append("no_lyrics_in_range")
    if any(not re.search(r"[ぁ-んァ-ヺ]", c[2]) for c in cues):
        plan["warnings"].append("non_japanese_lyric_rows")
    jdump(work / "plan.json", plan)
    prepare_s = time.monotonic() - t_start
    metrics = {"prepare_s": round(prepare_s, 3), "decode_s": round(decode_s, 3), "generated_at": now_iso(), "work": str(work)}
    jdump(work / "metrics.json", metrics)
    sheet = None if args.no_sheet else build_plan_sheet(a, plan, signals, work)
    prepare_s = time.monotonic() - t_start
    metrics["prepare_s"] = round(prepare_s, 3)
    metrics["sheet_s"] = round(prepare_s - metrics["decode_s"], 3)
    jdump(work / "metrics.json", metrics)
    print(f"PLAN {work/'plan.json'} | sheets {sheet or '(skipped)'} + {work/'plan_crops.jpg'}")
    print(f"sync={sync_data['status']} offset={offset:.3f}s spread={sync_data['spread_ms']}ms; ignite={signals['ignite_frame']} cut={plan['cut']} intro={plan['intro']} raise={signals['raise_frame']}")
    print(f"close={plan['close']} wide={plan['wide']} gamma={plan['gamma']} subject_x~{signals['subject_center_x_out']} (album ends 960)")
    print(f"lyrics={len(cues)} cues; title={title!r}; artist={artist!r}; prepare={prepare_s:.2f}s (decode {decode_s:.2f}s)")
    if plan["warnings"]:
        print("WARN " + ", ".join(plan["warnings"]))
    print(f"source={meta['width']}x{meta['height']} 25fps frames={args.frames} | {video.name} / {music.name} / {lrc.name}")
    print(f"NEXT 同批看两张计划图，通过后 render --plan {work/'plan.json'}；指定外部审计时加 --audit 路径。")
    return 0


def _layer_sig(plan: dict) -> tuple[str, dict]:
    keys = {
        "engine": sha256_file(SCRIPTS / "album_layers.py"), "encoder": file_stamp(Path(plan["ffmpeg"])),
        "music": file_stamp(Path(plan["music"])), "lrc": file_stamp(Path(plan["lrc"])), "font": file_stamp(Path(plan["font"])),
        "title": plan["title"], "artist": plan["artist"], "fps": plan["fps"], "frames": plan["frames"],
        "intro": plan["intro"], "offset": plan["offset"], "size": plan["size"], "tracking": plan["tracking"],
        "carry": plan["carry"], "spin": plan.get("spin", 74.0), "lrc_shift": plan.get("lrc_shift", 0.0),
    }
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False, sort_keys=True).encode()).hexdigest(), keys


def _render_sig(plan: dict) -> tuple[str, dict]:
    keys = {
        "engine": sha256_file(Path(__file__)), "layer_key": _layer_sig(plan)[0],
        "inputs": {k: file_stamp(Path(plan[k])) for k in ("video", "music", "lrc", "font")},
        "ffmpeg": str(Path(plan["ffmpeg"]).resolve()), "frames": plan["frames"], "fps": plan["fps"],
        "title": plan["title"], "artist": plan["artist"], "offset": plan["offset"], "cut": plan["cut"],
        "intro": plan["intro"], "close": plan["close"], "wide": plan["wide"], "gamma": plan["gamma"],
        "flash": bool(plan.get("flash", True)), "size": plan["size"], "tracking": plan["tracking"],
        "carry": bool(plan.get("carry", False)), "spin": plan.get("spin", 74.0), "lrc_shift": plan.get("lrc_shift", 0.0),
        "encode": {"vcodec": "libx264", "preset": "veryfast", "crf": 16, "threads": 8, "pix_fmt": "yuv420p",
                   "acodec": "aac", "ab": "320k", "ar": 48000, "ac": 2},
    }
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False, sort_keys=True).encode()).hexdigest(), keys


def hashes(folder, names):
    return {name: sha256_file(folder/name) for name in names if (folder/name).is_file()}


LAYER_FILES = ("album.mov", "lyrics.mov", "layers.json")
QA_FILES = ("review.jpg", "overview.jpg", "transition.jpg", "audit.json", "verification.json", "verification.txt")


def layers_ok(folder):
    stamp = folder/"hashes.json"
    return (stamp.is_file() and all((folder/n).is_file() for n in LAYER_FILES)
            and json.loads(stamp.read_text("utf8")) == hashes(folder, LAYER_FILES))


def ensure_layers(plan: dict, out: Path) -> tuple[bool, float, str]:
    sig, _ = _layer_sig(plan)
    layers = out / "layers"
    sig_file = layers / "signature.txt"
    if layers.is_symlink() or (layers.exists() and (not sig_file.is_file() or any(
            f.name not in {"album.mov","lyrics.mov","layers.json","signature.txt","hashes.json"}
            or not f.is_file() or f.is_symlink() for f in layers.iterdir()))):
        raise SystemExit("图层目录含未知文件，请使用新的 --out 目录")
    if layers_ok(layers) and all((layers / f).is_file() for f in ("album.mov", "lyrics.mov", "layers.json", "signature.txt")) and sig_file.read_text(encoding="utf-8").strip() == sig:
        return True, 0.0, sig
    tmp = out / "layers.tmp"
    if tmp.exists():
        raise SystemExit("layers.tmp 已存在，请核对后换用空目录")
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    cmd = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "album_layers.py"),
           plan["music"], plan["lrc"], str(tmp), plan["font"], "--title", plan["title"], "--artist", plan["artist"],
           "--fps", "25", "--frames", str(plan["frames"]), "--intro", str(plan["intro"]), "--offset", str(plan["offset"]),
           "--size", str(plan["size"]), "--tracking", str(plan["tracking"]), "--spin", str(plan.get("spin", 74)),
           "--lrc-shift", str(plan.get("lrc_shift", 0)), "--ffmpeg", plan["ffmpeg"]]
    if plan.get("carry"):
        cmd.append("--carry")
    res = run_capture(cmd, timeout=300)
    if res.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SystemExit(f"透明层生成失败：\n{res.stdout}\n{res.stderr}")
    if layers.exists():
        shutil.rmtree(layers)
    jdump(tmp/"hashes.json", hashes(tmp, LAYER_FILES))
    tmp.rename(layers)
    (layers / "signature.txt").write_text(sig, encoding="utf-8")
    return False, time.monotonic() - t0, sig


def make_graph(plan: dict) -> str:
    n, c = int(plan["frames"]), int(plan["cut"])
    gc, gw = plan["gamma"]

    def crop(rect, g):
        return "crop=" + ":".join(map(str, rect)) + f",scale=1920:840:flags=lanczos,setsar=1,format=yuv420p,eq=gamma={g}"

    flash = ""
    if plan.get("flash", True):
        flash = "".join(f",drawbox=color=0xFFCC8A@{v}:t=fill:enable='eq(n,{c + i - 1})'" for i, v in enumerate([.13, .44, .26, .12, .05]))
    return (
        f"[0:v]trim=end_frame={n},setpts=PTS-STARTPTS,split[h][b];"
        f"[h]trim=end_frame={c},{crop(plan['close'], gc)}[z];"
        f"[b]trim=start_frame={c},setpts=PTS-STARTPTS,{crop(plan['wide'], gw)}[w];"
        "[z][w]concat=n=2[v];[v][2:v]overlay=eof_action=pass:repeatlast=0"
        f"{flash},pad=1920:1080:0:120[m];[m][3:v]overlay=0:960:eof_action=pass:repeatlast=0,fade=t=out:s={n - 20}:n=19[out];"
        f"[1:a:0]atrim=start={plan['offset']}:duration={n / 25.0},asetpts=PTS-STARTPTS,aresample=48000,afade=t=out:st={(n - 20) / 25.0}:d=0.8[a]"
    )


def run_audit(ffmpeg: str, audit: Path, out: Path, cut: int, offset: float) -> tuple[bool, float, dict]:
    t0 = time.monotonic()
    res = run_capture([sys.executable, "-B", "-X", "utf8", str(audit.resolve()), ffmpeg,
                       str((out / "final.mp4").resolve()), str(cut), str(offset)], timeout=300)
    secs = time.monotonic() - t0
    (out / "audit.log").write_text((res.stdout or "") + ("\n--- STDERR ---\n" + res.stderr if res.stderr else ""), encoding="utf-8")
    data = {}
    if (out / "audit.json").is_file():
        try:
            data = json.loads((out / "audit.json").read_text(encoding="utf-8"))
        except Exception:
            data = {}
    return res.returncode == 0, secs, {"data": data, "exit": res.returncode, "stdout": res.stdout.strip(), "stderr": res.stderr.strip()}


def make_qa_sheets(ffmpeg: str, final: Path, out: Path, plan: dict) -> float:
    t0 = time.monotonic()
    n, cut, intro = int(plan["frames"]), int(plan["cut"]), int(plan["intro"])
    cue_frames = [(a + b) // 2 for a, b, *_ in plan.get("cues", [])]
    overview = sorted(set([0, intro // 3, intro * 2 // 3, intro - 1, *cue_frames,
                           *range(cut, n, max(1, (n - cut) // 8)), n - 20, n - 10, n - 1]))
    overview = [i for i in overview if 0 <= i < n]
    transition = [i for i in range(cut - 6, cut + 10) if 0 <= i < n]
    review = sorted(set([*overview[::max(1,len(overview)//12)], cut-1, cut, cut+1, n-1]))
    wanted = sorted(set(overview + transition + review))
    sel = "+".join(f"eq(n\\,{i})" for i in wanted)
    raw = raw_bytes(ffmpeg, ["-i", final, "-map", "0:v:0", "-an", "-vf", f"select={sel},scale=480:270",
                             "-fps_mode", "passthrough", "-frames:v", len(wanted), "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    arr = np.frombuffer(raw, np.uint8)
    if arr.size != len(wanted) * 270 * 480 * 3:
        raise SystemExit("成片复核抽帧不足")
    arr = arr.reshape(-1, 270, 480, 3)
    fs = {idx: arr[k] for k, idx in enumerate(wanted)}
    font = _label_font(14)
    # Read the encoded lower bar at native resolution, once per sampled cue.
    cue_ids = sorted(set(i for i in cue_frames if 0 <= i < n))
    if len(cue_ids) > 10:
        cue_ids = [cue_ids[i] for i in np.linspace(0, len(cue_ids)-1, 10, dtype=int)]
    if cue_ids:
        choose = "+".join(f"eq(n\\,{i})" for i in cue_ids)
        strips = raw_bytes(ffmpeg, ["-i", final, "-an", "-vf", f"select={choose},crop=1920:120:0:960",
                                  "-fps_mode", "passthrough", "-frames:v", len(cue_ids),
                                  "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
        bars = Image.frombytes("RGB", (1920,120*len(cue_ids)), strips)
    for name, ids in (("review", review), ("overview", overview), ("transition", transition)):
        rows = (len(ids) + 3) // 4
        sheet = Image.new("RGB", (1920, 270 * rows), (0, 0, 0))
        d = ImageDraw.Draw(sheet)
        for j, idx in enumerate(ids):
            x, y = (j % 4) * 480, (j // 4) * 270
            sheet.paste(Image.fromarray(fs[idx]), (x, y))
            d.text((x + 4, y + 3), str(idx), font=font, fill="white", stroke_width=2, stroke_fill="black")
        if name == "overview" and cue_ids:
            extended = Image.new("RGB", (1920, sheet.height + bars.height))
            extended.paste(sheet)
            extended.paste(bars, (0, sheet.height))
            sheet = extended
        sheet.save(out / (name + ".jpg"), quality=92)
    return time.monotonic() - t0


def supplemental_verify(ffmpeg: str, final: Path, out: Path, plan: dict) -> dict:
    n = int(plan["frames"])
    log = run_capture([ffmpeg, "-hide_banner", "-i", str(final)]).stderr
    dur = f"00:{n // 1500:02d}:{(n % 1500) / 25:05.2f}"
    required = ["1920x1080", "25 fps", "48000 Hz", "stereo", "h264", "aac", "yuv420p", dur]
    missing = [x for x in required if x not in log]
    stream_summary = {}
    for line in log.splitlines():
        s = line.strip()
        if s.startswith("Duration:"):
            stream_summary["duration"] = s
        elif "Video:" in s:
            stream_summary["video"] = s
        elif "Audio:" in s:
            stream_summary["audio"] = s
    g = np.frombuffer(raw_bytes(ffmpeg, ["-i", final, "-an", "-vf", "scale=160:90,format=gray",
                                      "-fps_mode", "passthrough", "-f", "rawvideo", "-"]), np.uint8)
    gray = g.reshape(-1, 90, 160) if g.size % (90 * 160) == 0 else np.empty((0, 90, 160), np.uint8)
    fade_luma = [round(float(gray[i].mean()), 3) for i in range(max(0, len(gray) - 25), len(gray))]
    topbar = gray[:, :10, :] if len(gray) else gray
    topbar_mean = round(float(topbar.mean()), 3) if topbar.size else None
    audio_raw = np.frombuffer(raw_bytes(ffmpeg, ["-i", final, "-map", "0:a:0", "-f", "f32le", "-"]), "<f4")
    audio = audio_raw.reshape(-1, 2) if audio_raw.size % 2 == 0 else audio_raw.reshape(-1, 1)
    fade_start = (n - 20) / 25.0

    def rms(arr: np.ndarray, a: float, b: float) -> float | None:
        seg = arr[int(a * 48000): int(b * 48000)]
        return round(float(np.sqrt(np.mean(seg.astype(np.float64) ** 2))), 6) if len(seg) else None

    bands = {
        "first_0.5s": (0.0, 0.5), "middle": (n / 50 - .25, n / 50 + .25),
        f"fade_{fade_start:.1f}_{fade_start + .3:.1f}s": (fade_start, fade_start + .3),
        f"fade_{fade_start + .3:.1f}_{fade_start + .6:.1f}s": (fade_start + .3, fade_start + .6),
        f"fade_{fade_start + .6:.1f}_{fade_start + .8:.1f}s": (fade_start + .6, fade_start + .8),
    }
    audio_rms = {k: rms(audio, a, b) for k, (a, b) in bands.items()}
    try:
        src_raw = np.frombuffer(raw_bytes(ffmpeg, ["-ss", str(plan["offset"]), "-i", plan["music"], "-t", str(n / 25.0),
                                                  "-map", "0:a:0", "-ar", "48000", "-ac", "2", "-f", "f32le", "-"]), "<f4")
        src = src_raw.reshape(-1, 2) if src_raw.size % 2 == 0 else src_raw.reshape(-1, 1)
    except Exception:
        src = np.empty(0, dtype="<f4")
    source_rms = {k: rms(src, a, b) for k, (a, b) in bands.items()}
    layers_json = json.loads((out / "layers" / "layers.json").read_text(encoding="utf-8"))
    cues = layers_json.get("cues", [])
    expected = lrc_cues(Path(plan["lrc"]), float(plan["offset"]), n, 25.0, bool(plan.get("carry", False)), float(plan.get("lrc_shift", 0.0)))
    cues_match = cues == expected
    cues_valid = bool(cues) and all(0 <= a < b <= n and re.search(r"[ぁ-んァ-ヺ]", s) for a, b, s in cues)
    artifacts = {name: ((out / name).is_file() and (out / name).stat().st_size > 1000) for name in ("review.jpg", "overview.jpg", "transition.jpg")}
    tail_ok = len(gray) == n and bool(fade_luma) and fade_luma[-1] < 1.0 and all(fade_luma[i] >= fade_luma[i + 1] - 0.6 for i in range(len(fade_luma) - 1))
    k1, k2 = f"fade_{fade_start:.1f}_{fade_start + .3:.1f}s", f"fade_{fade_start + .6:.1f}_{fade_start + .8:.1f}s"
    fade_audio_ok = bool(audio_rms.get(k1) is not None and audio_rms.get(k2) is not None and audio_rms[k1] > audio_rms[k2])
    fade_ratio = round(audio_rms[k2] / source_rms[k2], 4) if audio_rms.get(k2) and source_rms.get(k2) else None
    # Compare the actual mix with the reference before the fade.
    span = min(len(audio), len(src), (n - 20) * 1920)
    width = min(144000, span // 3)
    corr = []
    if width > 0:
        for i in (0, (span-width)//2, span-width):
            a, b = audio[i:i+width].mean(1), src[i:i+width].mean(1)
            value = float(np.corrcoef(a,b)[0,1]) if a.std() and b.std() else 0.0
            corr.append(round(value, 6))
    dark = np.flatnonzero(gray[:, 15:75].max(axis=(1,2)) < 75)
    dark = dark[(dark >= int(plan["cut"])+20) & (dark < n-45)].tolist()
    ok = len(corr)==3 and min(corr) > .96 and not dark and not missing and len(gray) == n and topbar_mean is not None and topbar_mean < 4.0 and tail_ok and fade_audio_ok and cues_match and cues_valid and all(artifacts.values())
    return {
        "ok": ok, "corr": corr, "dark": dark, "frames": int(len(gray)), "metadata_missing": missing, "top_bar_mean": topbar_mean,
        "stream_summary": stream_summary,
        "encode_contract": "libx264 preset=veryfast crf=16 threads:v=8 pix_fmt=yuv420p; AAC 320k 48000Hz stereo; faststart",
        "fade_luma_last25": fade_luma, "audio_peak_stereo": round(float(np.max(np.abs(audio))), 4) if audio.size else None,
        "source_audio_peak_stereo": round(float(np.max(np.abs(src))), 4) if src.size else None,
        "audio_rms_blocks": audio_rms, "audio_rms_source_blocks": source_rms, "fade_last_ratio_vs_source": fade_ratio,
        "cues": cues, "cues_match": cues_match,
        "cues_valid_japanese": cues_valid, "artifacts_present": artifacts,
    }


def verify_output(ffmpeg: str, audit: Path | None, out: Path, plan: dict) -> tuple[bool, dict, float, dict]:
    t0 = time.monotonic()
    audit_res = {"exit": None, "data": {}, "stdout": "", "stderr": ""}
    audit_ok, audit_s = True, 0.0
    if audit is not None:
        audit_ok, audit_s, audit_res = run_audit(ffmpeg, audit, out, int(plan["cut"]), float(plan["offset"]))
    supp = supplemental_verify(ffmpeg, out / "final.mp4", out, plan)
    if audit is None:
        audit_res["data"] = {k: supp[k] for k in ("frames", "corr", "dark")}
        audit_res["data"].update(cut=plan["cut"], offset=plan["offset"])
        jdump(out / "audit.json", audit_res["data"])
    ok = audit_ok and supp["ok"]
    verify_s = time.monotonic() - t0
    data = {
        "ok": ok, "verified_at": now_iso(),
        "audit": {"path": str(audit) if audit else None, "exit": audit_res["exit"], "seconds": round(audit_s, 3), **audit_res["data"]},
        "supplemental": supp,
        "verify_total_s": round(verify_s, 3),
        "visual_review": "operator must inspect result/review.jpg, transition.jpg, overview.jpg",
    }
    jdump(out / "verification.json", data)
    cue_text = "\n".join(f"  [{a},{b}) {s}" for a, b, s in supp["cues"])
    run = json.loads((out / "manifest.json").read_text(encoding="utf8"))
    stream_text = "\n".join(f"  {k}: {v}" for k, v in supp["stream_summary"].items())
    (out / "verification.txt").write_text(
        f"verified={ok}\nframes={supp['frames']} top_bar_mean={supp['top_bar_mean']} tail_luma={supp['fade_luma_last25'][-1] if supp['fade_luma_last25'] else None}\n"
        f"spec: 1920x1080, 25 fps, {plan['frames']} frames, {plan['frames'] / 25:.2f}s, yuv420p, H.264, AAC 48kHz stereo\n"
        f"render: cached={run.get('cached_render')} layers_reused={run.get('layer_reused')} sha256={run.get('final_sha256')}\n"
        f"layout: close={plan['close']} wide={plan['wide']} intro={plan['intro']} cut={plan['cut']} flash={plan.get('flash',True)} lyrics_y=960\n"
        f"internal: corr={supp['corr']} dark={supp['dark']} overview_native_lyric_samples={min(10,len(supp['cues']))}\n"
        f"encode_contract: {supp['encode_contract']}\n"
        f"streams:\n{stream_text}\n"
        f"audit: exit={audit_res['exit']}; frames={audit_res['data'].get('frames')}; cut={audit_res['data'].get('cut')}; offset={audit_res['data'].get('offset')}; corr={audit_res['data'].get('corr')}; dark={audit_res['data'].get('dark', supp['dark'])}; seconds={round(audit_s, 3)}\n"
        f"audio: peak_final={supp['audio_peak_stereo']}; peak_source={supp['source_audio_peak_stereo']}; rms_final={json.dumps(supp['audio_rms_blocks'], ensure_ascii=False)}; rms_source={json.dumps(supp['audio_rms_source_blocks'], ensure_ascii=False)}; last_fade_block_final_over_source={supp['fade_last_ratio_vs_source']}\n"
        f"cues={len(supp['cues'])} cues_match={supp['cues_match']} japanese={supp['cues_valid_japanese']}\n{cue_text}\n"
        f"artifacts={supp['artifacts_present']}\n"
        + (f"missing_metadata={supp['metadata_missing']}\n" if supp["metadata_missing"] else ""), encoding="utf-8")
    return ok, data, audit_s, audit_res


def cmd_render(args) -> int:
    t0 = time.monotonic()
    plan_path = Path(args.plan)
    if not plan_path.is_file():
        raise SystemExit(f"找不到计划：{plan_path}（先运行 wota.py prepare）")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    for k in ("video", "music", "lrc", "font", "ffmpeg", "work", "out"):
        if k in plan and plan[k] and not Path(plan[k]).is_absolute():
            plan[k] = str(Path.cwd() / plan[k])
    out = Path(args.out or plan.get("out") or "result")
    out.mkdir(parents=True, exist_ok=True)
    plan["out"] = str(out)
    if args.title is not None: plan["title"] = args.title
    if args.artist is not None: plan["artist"] = args.artist
    if args.offset is not None: plan["offset"] = round(args.offset, 3)
    if args.cut is not None: plan["cut"] = args.cut
    if args.intro is not None: plan["intro"] = args.intro
    if args.close is not None: plan["close"] = [int(x) for x in args.close]
    if args.wide is not None: plan["wide"] = [int(x) for x in args.wide]
    if args.gamma is not None: plan["gamma"] = [float(args.gamma[0]), float(args.gamma[1])]
    if args.size is not None: plan["size"] = args.size
    if args.tracking is not None: plan["tracking"] = args.tracking
    if args.spin is not None: plan["spin"] = args.spin
    if args.lrc_shift is not None: plan["lrc_shift"] = args.lrc_shift
    if args.carry: plan["carry"] = True
    if args.no_flash: plan["flash"] = False
    if args.flash: plan["flash"] = True
    for rect_name in ("close", "wide"):
        w0, h0, x0, y0 = map(int, plan[rect_name])
        W, H = int(plan["width"]), int(plan["height"])
        if not (x0 >= 0 and y0 >= 0 and w0 > 0 and h0 > 0 and all(v % 2 == 0 for v in (w0, h0, x0, y0)) and x0 + w0 <= W and y0 + h0 <= H and abs(w0 / h0 - 16 / 7) < 0.01):
            raise SystemExit(f"{rect_name} 裁框不合法：{plan[rect_name]}（需画内、偶数、16:7）")
    n, c, intro = int(plan["frames"]), int(plan["cut"]), int(plan["intro"])
    if not (6 <= c < n - 25 and 10 <= intro <= c):
        raise SystemExit("检查 cut/intro：需 6<=cut<frames-25 且 10<=intro<=cut")
    expected_cues = lrc_cues(Path(plan["lrc"]), float(plan["offset"]), n, 25.0, bool(plan.get("carry", False)), float(plan.get("lrc_shift", 0.0)))
    plan["cues"] = expected_cues
    if plan.get("sync", {}).get("status") == "review" and args.offset is None:
        raise SystemExit("对音需复核，请确认后显式指定 --offset 秒数")
    rkey, _ = _render_sig(plan)
    manifest_path = out / "manifest.json"
    old_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
    cached = False
    if not args.force and old_manifest and old_manifest.get("render_key") == rkey and (out / "final.mp4").is_file() and old_manifest.get("final_sha256"):
        if sha256_file(out / "final.mp4") == old_manifest["final_sha256"]:
            cached = True
    audit = Path(args.audit) if args.audit else None
    audit_key = sha256_file(audit) if audit else "internal-v1.2"
    if (out/"final.mp4").exists() and not old_manifest:
        raise SystemExit("已有未登记成片，请换用独立输出目录")
    if cached and not layers_ok(out/"layers"):
        cached = False
    if (cached and old_manifest.get("verified") and old_manifest.get("audit_key")==audit_key
            and old_manifest.get("qa_hashes")==hashes(out, QA_FILES)):
        print(f"CACHE HIT {out/'final.mp4'} (verified previously; use --force to re-render)")
        return 0
    encode_s = 0.0
    if cached and old_manifest:
        layer_reused, layer_s, layers_sig = True, 0.0, old_manifest.get("layers_sig", "")
    else:
        layer_reused, layer_s, layers_sig = ensure_layers(plan, out)
        (out / "graph.txt").write_text(make_graph(plan), encoding="utf-8")
        lj = json.loads((out / "layers" / "layers.json").read_text(encoding="utf-8"))
        if lj.get("cues") != expected_cues:
            raise SystemExit("歌词层时点与当前入点/LRC不一致，请检查 layers.json 与 plan.json")
        part = out / "final.part.mp4"
        if part.exists():
            raise SystemExit("存在未完成的渲染，请换用新目录")
        marker = out / ".wota-part"
        marker.write_text(str(part.resolve()), encoding="utf8")
        t_enc = time.monotonic()
        res = run_capture([
            plan["ffmpeg"], "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-i", plan["video"], "-i", plan["music"], "-i", out / "layers" / "album.mov", "-i", out / "layers" / "lyrics.mov",
            "-filter_complex", make_graph(plan), "-map", "[out]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-threads:v", "8", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "320k", "-ac", "2", "-movflags", "+faststart", str(part),
        ], timeout=600)
        encode_s = time.monotonic() - t_enc
        if res.returncode != 0:
            raise SystemExit(f"渲染失败：\n{res.stdout}\n{res.stderr}")
        os.replace(part, out / "final.mp4")
        marker.unlink()
    qa_s = 0.0
    if not cached or old_manifest.get("qa_hashes") != hashes(out, QA_FILES) or not audit:
        qa_s = make_qa_sheets(plan["ffmpeg"], out / "final.mp4", out, plan)
    for sheet_name in ("plan.jpg", "plan_crops.jpg"):
        plan_sheet = Path(plan["work"]) / sheet_name
        if plan_sheet.is_file() and plan_sheet.resolve() != (out / sheet_name).resolve():
            shutil.copy2(plan_sheet, out / sheet_name)
    render_cmd_s = time.monotonic() - t0
    manifest = {
        "render_key": rkey, "layers_sig": layers_sig, "layer_reused": bool(layer_reused),
        "layer_s": round(layer_s, 3), "encode_s": round(encode_s, 3), "render_cmd_s": round(render_cmd_s, 3),
        "qa_sheets_s": round(qa_s, 3), "final_sha256": sha256_file(out / "final.mp4"),
        "final_bytes": (out / "final.mp4").stat().st_size,
        "params": {k: plan[k] for k in ("title", "artist", "offset", "cut", "intro", "close", "wide", "gamma", "flash", "frames", "size", "tracking", "carry", "spin", "lrc_shift")},
        "cues": expected_cues, "cached_render": bool(cached), "verified": False, "rendered_at": now_iso(),
    }
    jdump(manifest_path, manifest)
    ok, vdata, audit_s, audit_res = verify_output(plan["ffmpeg"], audit, out, plan)
    manifest.update({"audit_key": audit_key, "qa_hashes": hashes(out, QA_FILES), "verified": bool(ok), "audit_s": round(audit_s, 3), "verify_total_s": vdata["verify_total_s"],
                     "render_total_s": round(time.monotonic() - t0, 3), "audit_corr": audit_res["data"].get("corr"),
                     "verification_ok": bool(vdata["ok"])})
    jdump(manifest_path, manifest)
    jdump(out / "checks.json", {"frames": n, "cut": c, "offset": float(plan["offset"]), "corr": audit_res["data"].get("corr"),
                               "dark": audit_res["data"].get("dark", []), "tail_max": (vdata["supplemental"]["fade_luma_last25"] or [None])[-1],
                               "numeric_ok": bool(ok), "render_s": manifest["encode_s"], "layer_reused": manifest["layer_reused"],
                               "render_cmd_s": manifest["render_cmd_s"], "render_total_s": manifest["render_total_s"], "sha256": manifest["final_sha256"]})
    if not ok:
        print("VERIFY FAILED")
        if audit_res.get("exit") not in (0, None):
            print(audit_res.get("stdout", "")); print(audit_res.get("stderr", ""))
        print(json.dumps(vdata["supplemental"], ensure_ascii=False, indent=2))
        return 1
    print(f"RENDER OK {out/'final.mp4'} | {manifest['final_bytes']} bytes | sha256 {manifest['final_sha256'][:16]}...")
    print(f"timing: layers={'reused' if layer_reused else f'{layer_s:.2f}s'} encode={manifest['encode_s']:.2f}s render_cmd={manifest['render_cmd_s']:.2f}s audit={audit_s:.2f}s total={manifest['render_total_s']:.2f}s")
    print(f"offset={plan['offset']} cut={c} intro={intro} close={plan['close']} wide={plan['wide']} cues={len(expected_cues)}")
    if audit_res["data"].get("corr"):
        print(f"audit corr={audit_res['data']['corr']} frames={audit_res['data'].get('frames')} dark={audit_res['data'].get('dark')}")
    print(f"NEXT 同批查看 {out} 下 review.jpg、transition.jpg、overview.jpg（含原尺寸歌词条）、verification.txt。通过且需计时，立即 finish --plan {plan_path} --visual-checked。")
    return 0


def cmd_verify(args) -> int:
    plan_path = Path(args.plan)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    for k in ("video", "music", "lrc", "font", "ffmpeg", "work", "out"):
        if k in plan and plan[k] and not Path(plan[k]).is_absolute():
            plan[k] = str(Path.cwd() / plan[k])
    out = Path(args.out or plan["out"])
    audit = Path(args.audit) if args.audit else None
    audit_key = sha256_file(audit) if audit else "internal-v1.2"
    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    if manifest.get("final_sha256") != sha256_file(out/"final.mp4") or not layers_ok(out/"layers"):
        raise SystemExit("成片或图层与清单不符，请重新渲染")
    plan.update(manifest["params"])
    if manifest.get("render_key") != _render_sig(plan)[0]:
        raise SystemExit("输入或工具发生变化，请重新渲染")
    make_qa_sheets(plan["ffmpeg"], out/"final.mp4", out, plan)
    ok, vdata, audit_s, audit_res = verify_output(plan["ffmpeg"], audit, out, plan)
    manifest.update({"audit_key": audit_key, "qa_hashes": hashes(out, QA_FILES), "verified": bool(ok), "audit_s": round(audit_s, 3), "audit_corr": audit_res["data"].get("corr"),
                     "verification_ok": bool(vdata["ok"]), "verified_at": now_iso()})
    jdump(manifest_path, manifest)
    jdump(out / "checks.json", {"frames": plan["frames"], "cut": plan["cut"], "offset": float(plan["offset"]),
                               "corr": audit_res["data"].get("corr"), "dark": audit_res["data"].get("dark", []),
                               "tail_max": (vdata["supplemental"]["fade_luma_last25"] or [None])[-1],
                               "numeric_ok": bool(ok), "render_s": manifest.get("encode_s"), "layer_reused": manifest.get("layer_reused"),
                               "render_cmd_s": manifest.get("render_cmd_s"), "sha256": manifest.get("final_sha256")})
    print(f"VERIFY {'OK' if ok else 'FAILED'} | audit_exit={audit_res['exit']} audit_s={audit_s:.2f} frames={vdata['supplemental']['frames']} corr={audit_res['data'].get('corr')}")
    if not ok:
        print(json.dumps({"missing": vdata["supplemental"]["metadata_missing"], "top": vdata["supplemental"]["top_bar_mean"],
                          "cues_match": vdata["supplemental"]["cues_match"], "japanese": vdata["supplemental"]["cues_valid_japanese"],
                          "artifacts": vdata["supplemental"]["artifacts_present"]}, ensure_ascii=False, indent=2))
        if audit_res.get("stdout") or audit_res.get("stderr"):
            print(audit_res.get("stdout", "")); print(audit_res.get("stderr", ""))
    return 0 if ok else 1


def cmd_layers(args) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    for k in ("video", "music", "lrc", "font", "ffmpeg", "work", "out"):
        if k in plan and plan[k] and not Path(plan[k]).is_absolute():
            plan[k] = str(Path.cwd() / plan[k])
    out = Path(args.out or plan.get("out") or "result")
    out.mkdir(parents=True, exist_ok=True)
    reused, secs, sig = ensure_layers(plan, out)
    print(f"LAYERS {'reused' if reused else 'created'} {out/'layers'} | {secs:.3f}s | sig={sig[:12]}")
    return 0


def cmd_finish(args) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    for k in ("video", "music", "lrc", "font", "ffmpeg", "work", "out"):
        if k in plan and plan[k] and not Path(plan[k]).is_absolute():
            plan[k] = str(Path.cwd() / plan[k])
    out = Path(args.out or plan.get("out") or "result")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8")) if (out / "manifest.json").is_file() else {}
    vpath = out / "verification.json"
    if not vpath.is_file():
        raise SystemExit("验收未完成：缺少 verification.json，请先运行 render/verify")
    vdata = json.loads(vpath.read_text(encoding="utf-8"))
    if (manifest.get("final_sha256") != sha256_file(out/"final.mp4")
            or manifest.get("qa_hashes") != hashes(out, QA_FILES)
            or not layers_ok(out/"layers")):
        raise SystemExit("成片、图层或验收资料发生变化，请重新验收")
    plan.update(manifest["params"])
    if manifest.get("render_key") != _render_sig(plan)[0]:
        raise SystemExit("输入变化，请重新渲染并检查")
    if not (manifest.get("verified") and vdata.get("ok")):
        raise SystemExit("验收未通过：先处理 render/verify 的诊断并重新验收")
    missing = [x for x in ("review.jpg", "transition.jpg", "overview.jpg") if not (out / x).is_file()]
    if missing:
        raise SystemExit("验收资料缺失：" + ", ".join(missing))
    if not args.visual_checked:
        raise SystemExit("请先目视检查 result/review.jpg、result/transition.jpg、result/overview.jpg，再以 --visual-checked 运行本命令")
    start_path = Path(args.start)
    if not start_path.is_file():
        raise SystemExit("找不到 start.txt")
    start = dt.datetime.fromisoformat(start_path.read_text(encoding="utf-8-sig").strip()).astimezone()
    end = dt.datetime.now().astimezone()
    Path(args.end).write_text(end.isoformat(timespec="milliseconds"), encoding="utf-8")
    total_s = (end - start).total_seconds()
    metrics_path = Path(plan["work"]) / "metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
    audit = vdata.get("audit", {})
    supp = vdata.get("supplemental", {})
    params = manifest.get("params", {})
    cues = supp.get("cues") or manifest.get("cues") or []
    cue_lines = "\n".join(f"  [{a},{b}) {s}" for a, b, s in cues)
    rms = supp.get("audio_rms_blocks", {})
    rms_lines = "；".join(f"{k}={v}" for k, v in rms.items())
    source_rms = supp.get("audio_rms_source_blocks", {})
    source_rms_lines = "；".join(f"{k}={v}" for k, v in source_rms.items())
    render_cmd_s = manifest.get("render_cmd_s", 0)
    total_render_s = manifest.get("render_total_s", render_cmd_s)
    verify_like_s = max(0.0, total_render_s - render_cmd_s)
    audit_s_disp = round(float(audit.get("seconds", 0) or 0), 2)
    timing = f"""《{params.get('title', plan.get('title', ''))}》剪辑计时与验收记录

计时基准
- start_iso: {start.isoformat(timespec='milliseconds')}
- end_iso:   {end.isoformat(timespec='milliseconds')}
- total_wall_seconds: {total_s:.3f}（start.txt 写入至 end.txt 写入，含准备、思考、工具调用、失败重试、渲染与验收）

关键参数
- 歌曲入点 song_in: {params.get('offset', plan.get('offset'))} s
- 第一帧全景零基帧号 cut: {params.get('cut', plan.get('cut'))}（暖闪从 cut-1 开始，宽闪峰值在 cut）
- 专辑层 intro: {params.get('intro', plan.get('intro'))} 帧
- 特写裁框 close: {params.get('close', plan.get('close'))}；全景裁框 wide: {params.get('wide', plan.get('wide'))}
- 调色 gamma: {params.get('gamma', plan.get('gamma'))}；flash={params.get('flash', plan.get('flash'))}
- 歌词: 字号 {params.get('size', plan.get('size'))}、字距 {params.get('tracking', plan.get('tracking'))}、carry={params.get('carry', plan.get('carry'))}
- 片尾淡出: 画面 {plan['frames'] - 20}–{plan['frames'] - 2} 帧；音频 {(plan['frames'] - 20) / 25:.2f}–{plan['frames'] / 25:.2f} s
- 编码: libx264 veryfast CRF16 threads:v=8 yuv420p；AAC 320k 48kHz 立体声；{plan['frames']} 帧 / {plan['frames'] / 25:.2f} s

耗时（墙钟；prepare 含一次全片缩略解码与并行对音）
- prepare: {metrics.get('prepare_s', 'n/a')} s（其中解码约 {metrics.get('decode_s', 'n/a')} s；同步/自动构图/接触表均含在内）
- 图层: {'复用' if manifest.get('layer_reused') else '新生成'}，{manifest.get('layer_s', 0)} s
- 正式渲染（图层准备+FFmpeg 编码+复核抽帧）: {render_cmd_s} s；其中 FFmpeg 编码 {manifest.get('encode_s', 0)} s
- audit.py + 补充验收: {verify_like_s:.2f} s；其中 audit.py {audit_s_disp} s
- 总墙钟: {total_s:.3f} s（以 start.txt→end.txt 为准）

验收结果（{out / 'final.mp4'}）
- 外部审计退出码（None 表示仅用内置检查）: {audit.get('exit')}；frames={audit.get('frames')}；cut={audit.get('cut')}；offset={audit.get('offset')}；首/中/尾相关={audit.get('corr')}
- 成片规格: 1920x1080、25 fps、yuv420p、H.264、AAC 48kHz 立体声、时长 {plan['frames'] / 25:.2f}s；缺失元数据={supp.get('metadata_missing')}
- 画面/淡出: 尾 25 帧亮度={supp.get('fade_luma_last25')}；顶黑边均值={supp.get('top_bar_mean')}；末帧亮度={supp.get('fade_luma_last25', [None])[-1]}
- 音频: 解码峰值(stereo)={supp.get('audio_peak_stereo')}；成片RMS={rms_lines}；同窗源曲RMS={source_rms_lines}；末淡出窗成片/源曲={supp.get('fade_last_ratio_vs_source')}
- LRC（{len(cues)} 句；cues_match={supp.get('cues_match')}；日文行={supp.get('cues_valid_japanese')}）:
{cue_lines}
- 目视复核: 已由执行者确认 review.jpg、transition.jpg、overview.jpg（--visual-checked）；检查资料保留在 {out}
- 文件: {out / 'final.mp4'}，{manifest.get('final_bytes')} bytes；SHA-256 {manifest.get('final_sha256')}

未核项
- 脚本仅检查音频相关性、RMS 和淡出包络。听感需单独确认。
- 歌词以 LRC 时码、日文行选择、层时点与成片显示复核；未做逐字演唱人工听辨。
"""
    Path(args.timing).write_text(timing, encoding="utf-8")
    print(f"END {args.end} {end.isoformat(timespec='milliseconds')} | total={total_s:.3f}s")
    print(f"TIMING {args.timing} | render_cmd={render_cmd_s}s encode={manifest.get('encode_s')}s audit={audit_s_disp}s")
    return 0


def cmd_clean(args) -> int:
    out = Path(args.out)
    removed = []
    # Only remove an interrupted encode recorded by this tool.
    marker = out / ".wota-part"
    part = out / "final.part.mp4"
    if marker.is_file() and not marker.is_symlink() and marker.read_text("utf8") == str(part.resolve()):
        if part.is_file() and not part.is_symlink():
            part.unlink()
            removed.append(str(part))
        marker.unlink()
    print(f"CLEAN removed={len(removed)} " + ("; ".join(removed) if removed else "(nothing)"))
    if out.is_dir():
        print("KEEP " + ", ".join(sorted(p.name for p in out.iterdir())))
    return 0


def cmd_sync(args) -> int:
    ffmpeg, _ = tool_settings(args.ffmpeg, "")
    video, music = Path(args.video), Path(args.music)
    validate_format(ffmpeg, video, music, args.frames)
    t0 = time.monotonic()
    data = run_audio_sync(video, music, ffmpeg, args.frames)
    out = {k: v for k, v in data.items() if k != "raw"}
    out["seconds"] = round(time.monotonic() - t0, 3)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.json_out:
        jdump(Path(args.json_out), data)
    return 0 if data["offset_s"] is not None else 1


def build_parser():
    p = argparse.ArgumentParser(prog="wota.py", description="wotagei-edit deterministic fast path and cache-aware renderer")
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("prepare", help="probe + sync + one-pass frame analysis + plan.jpg")
    for key in ("video", "music", "lrc"):
        pp.add_argument(key, nargs="?")
    pp.add_argument("--media-dir", type=Path, help="directory containing exactly one video, song and LRC")
    pp.add_argument("--frames", type=int, required=True); pp.add_argument("--work", default="work")
    pp.add_argument("--out", default="result"); pp.add_argument("--ffmpeg"); pp.add_argument("--font")
    pp.add_argument("--title"); pp.add_argument("--artist"); pp.add_argument("--carry", action="store_true")
    pp.add_argument("--size", type=int, default=36); pp.add_argument("--tracking", type=int, default=5)
    pp.add_argument("--no-sheet", action="store_true")
    pp.set_defaults(func=cmd_prepare)

    ps = sub.add_parser("sync", help="audio alignment only; compact summary")
    ps.add_argument("video"); ps.add_argument("music"); ps.add_argument("--frames", type=int, required=True)
    ps.add_argument("--ffmpeg"); ps.add_argument("--json-out")
    ps.set_defaults(func=cmd_sync)

    pr = sub.add_parser("render", help="layers + single render + QA sheets + audit.py + supplemental verification")
    pr.add_argument("--plan", required=True); pr.add_argument("--out"); pr.add_argument("--audit", default=None)
    pr.add_argument("--force", action="store_true"); pr.add_argument("--title"); pr.add_argument("--artist")
    pr.add_argument("--offset", type=float); pr.add_argument("--cut", type=int); pr.add_argument("--intro", type=int)
    pr.add_argument("--close", nargs=4, type=int, metavar=("W", "H", "X", "Y"))
    pr.add_argument("--wide", nargs=4, type=int, metavar=("W", "H", "X", "Y"))
    pr.add_argument("--gamma", nargs=2, type=float, metavar=("CLOSE", "WIDE"))
    pr.add_argument("--size", type=int); pr.add_argument("--tracking", type=int); pr.add_argument("--spin", type=float)
    pr.add_argument("--lrc-shift", type=float); pr.add_argument("--carry", action="store_true")
    pr.add_argument("--flash", action="store_true"); pr.add_argument("--no-flash", action="store_true")
    pr.set_defaults(func=cmd_render)

    pv = sub.add_parser("verify", help="rerun audit.py + supplemental checks on an existing result")
    pv.add_argument("--plan", required=True); pv.add_argument("--out"); pv.add_argument("--audit", default=None)
    pv.set_defaults(func=cmd_verify)

    pl = sub.add_parser("layers", help="generate or reuse album/CD/lyrics transparent layers only")
    pl.add_argument("--plan", required=True); pl.add_argument("--out")
    pl.set_defaults(func=cmd_layers)

    pf = sub.add_parser("finish", help="after visual confirmation: write end.txt then timing.txt")
    pf.add_argument("--plan", required=True); pf.add_argument("--out")
    pf.add_argument("--start", default="start.txt"); pf.add_argument("--end", default="end.txt")
    pf.add_argument("--timing", default="timing.txt"); pf.add_argument("--visual-checked", action="store_true")
    pf.set_defaults(func=cmd_finish)

    pc = sub.add_parser("clean", help="remove only known temp artifacts")
    pc.add_argument("--plan"); pc.add_argument("--out", default="result")
    pc.set_defaults(func=cmd_clean)
    return p


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
