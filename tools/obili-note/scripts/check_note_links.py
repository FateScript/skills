#!/usr/bin/env python3
import argparse
import json
import re
import sys
import urllib.parse
from collections import Counter
from pathlib import Path

EMBED = re.compile(r"!\[\[([^\]]+)\]\]")
WIKILINK = re.compile(r"(?<!!)\[\[([^\]]+)\]\]")
MARKDOWN_URL = re.compile(r"\[[^\]]*\]\((https?://[^)]+)\)")
IMAGE_EXTENSIONS = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}


def inside(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def target_name(target):
    return target.split("|", 1)[0].split("#", 1)[0].strip()


def candidates(target, note, vault):
    raw = target_name(target)
    if not raw:
        return []
    paths = [vault / raw, note.parent / raw]
    if not Path(raw).suffix:
        paths.extend([vault / f"{raw}.md", note.parent / f"{raw}.md"])
    return paths


def filename_matches(raw, vault):
    names = [raw] if Path(raw).suffix else [raw, f"{raw}.md"]
    matches = []
    for name in names:
        for path in vault.rglob(name):
            resolved = path.resolve()
            if path.is_file() and ".obsidian" not in path.parts and ".git" not in path.parts and inside(resolved, vault):
                if resolved not in matches:
                    matches.append(resolved)
    return matches


def resolve(target, note, vault):
    for candidate in candidates(target, note, vault):
        resolved = candidate.resolve()
        if inside(resolved, vault) and resolved.is_file():
            return resolved
    raw = target_name(target)
    if raw and "/" not in raw:
        matches = filename_matches(raw, vault)
        if len(matches) == 1:
            return matches[0]
    return None


def inspect_images(targets, resolved):
    from PIL import Image

    images = {}
    errors = []
    for target in targets:
        path = resolved.get(target)
        if path is None or Path(target_name(target)).suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        try:
            with Image.open(path) as image:
                image.load()
                images[target] = {
                    "path": str(path),
                    "width": image.width,
                    "height": image.height,
                    "format": image.format,
                }
        except (OSError, SyntaxError, ValueError) as error:
            errors.append({"target": target, "error": str(error)})
    return images, errors


def load_durations(paths):
    durations = {}
    for path in paths:
        resolved = path.expanduser().resolve()
        info = json.loads(resolved.read_text(encoding="utf-8"))
        duration = float(info["format"]["duration"])
        if duration <= 0:
            raise ValueError(f"Media duration must be positive: {resolved}")
        page = int(info.get("page", 1))
        if page < 1:
            raise ValueError(f"Media page must be positive: {resolved}")
        bvid = info.get("bvid")
        key = (bvid, page)
        if key in durations and abs(durations[key][0] - duration) > 0.001:
            raise ValueError(f"Conflicting durations for {bvid or 'unknown video'} page {page}")
        durations[key] = (duration, str(resolved))
    return durations


def inspect_time_links(text, durations):
    links = []
    invalid = []
    for url in MARKDOWN_URL.findall(text):
        parsed = urllib.parse.urlparse(url)
        if parsed.hostname not in {"bilibili.com", "www.bilibili.com"}:
            continue
        match = re.search(r"/video/(BV[A-Za-z0-9]+)", parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        if not match or "t" not in query:
            continue
        bvid = match.group(1)
        try:
            seconds = float(query["t"][0])
            if seconds < 0:
                raise ValueError
        except ValueError:
            invalid.append({"url": url, "error": "Invalid t value"})
            continue
        try:
            page = int(query.get("p", ["1"])[0])
            if page < 1:
                raise ValueError
        except ValueError:
            invalid.append({"url": url, "error": "Invalid p value"})
            continue
        entry = {"url": url, "bvid": bvid, "page": page, "seconds": seconds}
        duration_info = durations.get((bvid, page)) or durations.get((None, page))
        if duration_info:
            duration, source = duration_info
            entry.update({"duration": duration, "media_info": source})
            if seconds > duration:
                entry["error"] = f"Timestamp {seconds}s exceeds media duration {duration:.3f}s"
                invalid.append(entry)
        else:
            entry["status"] = "not_checked_without_matching_media_info"
        links.append(entry)
    return links, invalid


def main():
    parser = argparse.ArgumentParser(description="Verify Obsidian embeds, optional local links, images and Bilibili time links")
    parser.add_argument("note", type=Path)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--require-images", action="store_true")
    parser.add_argument("--check-images", action="store_true", help="Decode embedded raster images with Pillow")
    parser.add_argument("--check-internal", action="store_true", help="Resolve non-embed Wiki links to unique vault files")
    parser.add_argument("--fail-on-duplicates", action="store_true")
    parser.add_argument("--media-info", type=Path, nargs="+", default=[], help="media-info.json file(s) from bilibili_media.py")
    args = parser.parse_args()
    note = args.note.expanduser().resolve()
    vault = args.vault.expanduser().resolve()
    if not inside(note, vault):
        parser.error("The note must be inside the vault")
    text = note.read_text(encoding="utf-8")
    targets = EMBED.findall(text)
    resolved = {target: resolve(target, note, vault) for target in targets}
    missing = [target for target, path in resolved.items() if path is None]
    duplicates = sorted(target for target, count in Counter(targets).items() if count > 1)
    image_targets = [target for target in targets if Path(target_name(target)).suffix.lower() in IMAGE_EXTENSIONS]

    images = {}
    image_errors = []
    if args.check_images:
        images, image_errors = inspect_images(image_targets, resolved)

    internal_targets = WIKILINK.findall(text)
    unresolved_internal = []
    if args.check_internal:
        unresolved_internal = [target for target in internal_targets if resolve(target, note, vault) is None]

    durations = load_durations(args.media_info)
    time_links, invalid_time_links = inspect_time_links(text, durations)
    report = {
        "note": str(note),
        "vault": str(vault),
        "embed_count": len(targets),
        "unique_embed_count": len(set(targets)),
        "image_embed_count": len(image_targets),
        "missing": missing,
        "duplicates": duplicates,
        "resolved": {target: str(path) for target, path in resolved.items() if path is not None},
        "images": images,
        "image_errors": image_errors,
        "internal_link_count": len(internal_targets),
        "unresolved_internal": unresolved_internal,
        "time_link_count": len(time_links),
        "time_links": time_links,
        "invalid_time_links": invalid_time_links,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    failed = bool(
        missing
        or image_errors
        or unresolved_internal
        or invalid_time_links
        or (args.require_images and not image_targets)
        or (args.fail_on_duplicates and duplicates)
    )
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, UnicodeError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
