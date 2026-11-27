#!/usr/bin/env python3
import argparse
import json
import math
import subprocess
import sys
from pathlib import Path


def parse_time(value):
    try:
        parts = value.split(":")
        seconds = float(parts[-1])
        minutes = int(parts[-2]) if len(parts) >= 2 else 0
        hours = int(parts[-3]) if len(parts) == 3 else 0
        if len(parts) > 3 or minutes < 0 or seconds < 0:
            raise ValueError
        return hours * 3600 + minutes * 60 + seconds
    except (ValueError, IndexError):
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {value}")


def duration_of(video):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)], check=True, capture_output=True, text=True)
    return float(json.loads(result.stdout)["format"]["duration"])


def contact_sheets(paths, times, output_dir):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise RuntimeError("Pillow is required for contact sheets")
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 18)
    except OSError:
        font = ImageFont.load_default()
    sheets = []
    for page in range(math.ceil(len(paths) / 16)):
        sheet = Image.new("RGB", (1704, 1056), (24, 24, 24))
        draw = ImageDraw.Draw(sheet)
        for slot, path in enumerate(paths[page * 16:(page + 1) * 16]):
            seconds = times[page * 16 + slot]
            image = Image.open(path).convert("RGB").resize((426, 240))
            x = slot % 4 * 426
            y = slot // 4 * 264
            draw.text((x + 6, y + 2), f"{int(seconds // 60):02d}:{int(seconds % 60):02d}", font=font, fill="white")
            sheet.paste(image, (x, y + 24))
        target = output_dir / f"contact-{page + 1:02d}.jpg"
        sheet.save(target, quality=92)
        sheets.append(str(target))
    return sheets


def main():
    parser = argparse.ArgumentParser(description="Extract exact video frames at selected timestamps or a fixed interval")
    parser.add_argument("video", type=Path)
    parser.add_argument("output_dir", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--times", nargs="+", type=parse_time)
    group.add_argument("--interval", type=float)
    parser.add_argument("--contact-sheet", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    video = args.video.expanduser().resolve()
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    duration = duration_of(video)
    if args.interval is not None:
        if args.interval <= 0:
            parser.error("--interval must be positive")
        times = []
        current = 0.0
        while current < duration:
            times.append(current)
            current += args.interval
    else:
        times = args.times
    if any(time >= duration for time in times):
        parser.error(f"Timestamp exceeds video duration {duration:.3f}s")
    paths = []
    for seconds in times:
        stamp = f"{seconds:010.2f}".replace(".", "-")
        target = output_dir / f"frame-{stamp}.jpg"
        if args.overwrite or not target.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y" if args.overwrite else "-n", "-ss", str(seconds), "-i", str(video), "-frames:v", "1", "-q:v", "2", str(target)], check=True)
        paths.append(target)
    sheets = contact_sheets(paths, times, output_dir) if args.contact_sheet else []
    print(json.dumps({"frames": [str(path) for path in paths], "contact_sheets": sheets}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
