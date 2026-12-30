"""Generate transparent opening and perspective type layers. No camera or audio output."""
import argparse
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def ease(t):
    t = min(1., max(0., t))
    return t * t * (3 - 2 * t)


def shutter(height, frame, strike):
    """Half-open visible interval. First fully open frame is strike."""
    if height < 2 or strike < 1 or frame < 0:
        raise ValueError("invalid opening range")
    if frame >= strike:
        return 0, height
    if frame == 0:
        return height // 2, height // 2
    edge = max(1, round(height * (1 - ease(frame / strike)) / 2))
    return edge, height - edge


def lettering(text, font, size, width, color):
    face = ImageFont.truetype(str(font), size)
    left, top, right, bottom = face.getbbox(text)
    if right <= left or bottom <= top:
        raise ValueError("empty type")
    im = Image.new("RGBA", (right-left+4, bottom-top+4))
    ImageDraw.Draw(im).text((2-left, 2-top), text, font=face, fill=color)
    if im.width > width:
        im.thumbnail((width, im.height), Image.Resampling.LANCZOS)
    return im


def opening(size, frame, strike, title, artist):
    w, h = size
    top, bottom = shutter(h, frame, strike)
    matte = Image.new("RGBA", size)
    text = Image.new("RGBA", size)
    if frame >= strike:
        return matte, text
    matte.paste("black", (0, 0, w, top))
    matte.paste("black", (0, bottom, w, h))
    gap = max(1, round(h * .026))
    for label, y in [(title, top-gap-title.height), (artist, bottom+gap)]:
        # Fade before clipping the letters at the canvas edge.
        fade = ease(min(y, h-y-label.height) / (2*gap)) * ease(frame / max(1, strike*.12))
        if fade:
            layer = label.copy()
            layer.putalpha(label.getchannel("A").point(lambda a: round(a*fade)))
            text.alpha_composite(layer, ((w-label.width)//2, y))
    return matte, text


def floor_frame(size, label, box, vanish, opacity, frame, count, fade):
    """Project the glyph plane toward a measured vanishing point inside a safe trapezoid."""
    w, h = size
    left, top, right, bottom = box
    vx, vy = vanish
    if not (0 <= left < right <= w and 0 <= top < bottom <= h and vy < top
            and left <= vx <= right and 0 <= opacity <= 1 and 0 <= frame < count):
        raise ValueError("check floor bounds, vanishing point, frame or opacity")
    # Intersect both side rays with a narrow moving band on the floor.
    travel = (bottom-top)*.22
    low = bottom - travel * ease(frame / max(1, count-1))
    high = low - (bottom-top-travel)
    q = (low-vy)/(bottom-vy)
    # Map destination coordinates (local to box) back to source glyph pixels.
    sx = label.width/(right-left)
    sy = label.height/(low-high)
    dx = vx-left
    depth = bottom-vy
    a = (top-vy)/depth
    matrix = (sx/a, sx*dx/(depth*a), sx*dx*(a-1)/a,
              0, sy*q/a, sy*q*(top-high)/a, 0, 1/(depth*a))
    # Leave the part outside the projected band transparent.
    projected = label.transform((right-left, bottom-top), Image.Transform.PERSPECTIVE,
                                matrix, Image.Resampling.BICUBIC)
    gain = opacity * ease(min(frame+1, count-frame) / max(1, min(fade, count/2)))
    projected.putalpha(projected.getchannel("A").point(lambda x: round(x*gain)))
    out = Image.new("RGBA", size)
    out.alpha_composite(projected, (left, top))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory only")
    parser.add_argument("--size", nargs=2, type=int, required=True)
    parser.add_argument("--fps", type=Fraction, required=True)
    parser.add_argument("--font", type=Path, required=True)
    sub = parser.add_subparsers(dest="mode", required=True)
    intro = sub.add_parser("intro")
    intro.add_argument("--strike", type=int, required=True, help="zero-based frame")
    intro.add_argument("--title", required=True)
    intro.add_argument("--artist", required=True)
    ground = sub.add_parser("floor")
    ground.add_argument("--text", required=True)
    ground.add_argument("--frames", type=int, required=True)
    ground.add_argument("--box", type=int, nargs=4, required=True)
    ground.add_argument("--vanish", type=int, nargs=2, required=True)
    ground.add_argument("--opacity", type=float, default=.35)
    args = parser.parse_args()
    w, h = size = tuple(args.size)
    if w < 32 or h < 32 or args.fps <= 0:
        parser.error("invalid size or fps")
    if args.mode == "intro":
        count = args.strike
        title = lettering(args.title, args.font, round(h*.07), int(w*.85), "#fff6e6")
        artist = lettering(args.artist, args.font, round(h*.04), int(w*.8), "#ffce96")
    else:
        count = args.frames
        l, t, r, b = args.box
        if not (0 <= l < r <= w and 0 <= t < b <= h):
            parser.error("invalid floor box")
        label = lettering(args.text, args.font, b-t, r-l, "#fff7ea")
        # Keep short phrases compact instead of stretching them across the floor.
        desired = min(r-l, round(label.width * (b-t) / label.height * 1.2))
        cx = (l+r)//2
        if cx-desired//2 <= args.vanish[0] <= cx+(desired+1)//2:
            args.box = (cx-desired//2, t, cx+(desired+1)//2, b)
    if count <= 0:
        parser.error("expected positive frame count")
    for i in range(count):
        if args.mode == "intro":
            mask, credit = opening(size, i, count, title, artist)
            layers = {"mask": mask, "credit": credit}
        else:
            layers = {"floor": floor_frame(size, label, args.box, args.vanish,
                                           args.opacity, i, count, round(args.fps/4))}
        if not i:
            args.output.mkdir(parents=True, exist_ok=False)
        for name, layer in layers.items():
            with (args.output / f"{name}_{i:06d}.png").open("xb") as stream:
                layer.save(stream, format="PNG")
    print(f"{count} frames at {args.fps} fps, duration {count/args.fps} seconds")


if __name__ == "__main__":
    main()
