"""Create a job skeleton or a native-pixel crop with coordinate rulers."""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--init", type=Path, help="Create an empty measurement file")
    parser.add_argument("--preview", type=Path, help="Write an annotated PNG")
    parser.add_argument("--box", type=int, nargs=4, metavar=("L", "T", "R", "B"))
    parser.add_argument("--points", type=Path, help="Overlay measured points")
    args = parser.parse_args()
    with Image.open(args.image) as source:
        w, h = source.size
        job = {
            "size": [w, h],
            "sha256": hashlib.sha256(args.image.read_bytes()).hexdigest(),
            "frame": [],
            "exclude": [],
            "points": [],
        }
        print(json.dumps({k: job[k] for k in ("size", "sha256")}))
        if args.init:
            with args.init.open("x", encoding="utf-8") as f:
                json.dump(job, f, indent=2)
        if not args.preview:
            return
        box = args.box or (0, 0, w, h)
        left, top, right, bottom = box
        if not (0 <= left < right <= w and 0 <= top < bottom <= h):
            parser.error("--box must be inside the native image")
        margin = 36
        preview = Image.new(
            "RGB", (right - left + margin, bottom - top + margin), "white"
        )
        preview.paste(source.crop(box).convert("RGB"), (margin, margin))
        draw = ImageDraw.Draw(preview)
        for x in range((left + 49) // 50 * 50, right, 50):
            at = x - left + margin
            draw.line((at, margin - 6, at, margin), fill="black")
            draw.text((at - 9, margin - 22), str(x), fill="black")
        for y in range((top + 49) // 50 * 50, bottom, 50):
            at = y - top + margin
            draw.line((margin - 5, at, margin, at), fill="black")
            draw.text((1, at - 7), str(y), fill="black")
        if args.points:
            job = json.loads(args.points.read_text(encoding="utf-8-sig"))
            for i, (x, y, lon, lat, role) in enumerate(job["points"]):
                if not (left <= x < right and top <= y < bottom):
                    continue
                x, y = x - left + margin, y - top + margin
                color = "lime" if role == "fit" else "orange"
                draw.ellipse((x - 5, y - 5, x + 5, y + 5), outline=color, width=2)
                draw.text(
                    (x + 6, y - 12),
                    f"{i + 1} ({lon},{lat})",
                    fill="black",
                    stroke_width=2,
                    stroke_fill=color,
                )
        with args.preview.open("xb") as f:
            preview.save(f, format="PNG")


if __name__ == "__main__":
    main()
