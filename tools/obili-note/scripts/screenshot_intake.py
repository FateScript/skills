#!/usr/bin/env python3
import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from intake_common import (
    ALLOWED_TYPES,
    SCHEMA_VERSION,
    enrich_candidate,
    extract_av,
    extract_bvid,
    normalize_text,
    now_iso,
    read_json,
    safe_relative_path,
    write_json,
)

PAGE_TYPES = {"video_detail", "video_list", "favorites", "other_bilibili", "unknown"}


def run_ocr(images, output_dir, languages="zh-Hans,en-US,ja-JP"):
    engine = Path(__file__).with_name("macos_ocr.swift")
    swift = shutil.which("swift")
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for image in images:
        image = Path(image).expanduser().resolve()
        destination = output_dir / f"{image.stem}.ocr.json"
        if not swift or not engine.exists():
            result = {"image": str(image), "status": "ocr_unavailable", "reason": "macOS Vision/Swift is unavailable"}
        else:
            process = subprocess.run(
                [swift, str(engine), str(image), languages],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if process.returncode:
                result = {"image": str(image), "status": "ocr_failed", "reason": process.stderr.strip()}
            else:
                result = json.loads(process.stdout)
                result["status"] = "ocr_completed"
        write_json(destination, result)
        results.append(result)
    return results


def crop_cover(item, candidate, output_dir):
    region = item.get("cover_region")
    image_path = candidate.get("source_image")
    if not region or not image_path:
        return None
    if len(region) != 4 or any(not isinstance(value, (int, float)) for value in region):
        raise ValueError("cover_region must be normalized [x, y, width, height]")
    x, y, width, height = region
    if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
        raise ValueError("cover_region is outside the source image")
    from PIL import Image

    destination = output_dir / "covers" / f"{candidate['candidate_id'].replace(':', '-')}.png"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image_path) as image:
        box = (
            round(x * image.width),
            round(y * image.height),
            round((x + width) * image.width),
            round((y + height) * image.height),
        )
        image.crop(box).save(destination)
    return str(destination)


def observation_candidates(observation, output_dir, ocr_by_image=None):
    page_type = observation.get("page_type", "unknown")
    if page_type not in PAGE_TYPES:
        raise ValueError(f"Unsupported screenshot page_type: {page_type}")
    image = observation.get("image")
    ocr_text = (ocr_by_image or {}).get(image, "")
    items = observation.get("items") or []
    candidates = []
    for order, item in enumerate(items, 1):
        id_text = str(item.get("id_text") or "")
        if len(items) == 1 and page_type == "video_detail":
            id_text += "\n" + ocr_text
        bvid = item.get("bvid") or extract_bvid(id_text)
        aid = item.get("aid") or extract_av(id_text)
        title = str(item.get("title") or "").strip()
        candidate = enrich_candidate({
            "title": title or None,
            "bvid": bvid,
            "aid": aid,
            "owner": item.get("owner") or item.get("up"),
            "cover": item.get("cover"),
            "source_image": image,
            "source_page": observation.get("page_number"),
            "favorites_name": observation.get("favorites_name"),
            "order": item.get("order", order),
            "page_type": page_type,
            "evidence_level": "screenshot_visual_and_ocr" if ocr_text else "screenshot_visual",
            "title_evidence": "visual" if title else "missing",
            "id_evidence": "explicit_visual_or_ocr" if bvid or aid else "missing",
            "needs_title": not bool(title),
            "status": "待补充链接／待确认" if not (bvid or aid or item.get("url")) else "待筛选",
        })
        if not bvid and not aid and item.get("url"):
            candidate["url"] = item["url"]
            candidate["needs_link"] = False
        local_cover = crop_cover(item, candidate, output_dir)
        if local_cover:
            candidate["cover"] = local_cover
        candidates.append(candidate)
    return candidates


def merge_observations(observations, output_dir, ocr_by_image=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    candidates = []
    for observation in observations:
        candidates.extend(observation_candidates(observation, output_dir, ocr_by_image))
    merged = {}
    duplicates = []
    unresolved = []
    for candidate in candidates:
        if candidate.get("bvid"):
            key = f"bvid:{candidate['bvid']}"
        elif candidate.get("aid"):
            key = f"aid:{candidate['aid']}"
        elif candidate.get("title") and candidate.get("owner"):
            key = f"title:{normalize_text(candidate['title'])}|{normalize_text(candidate['owner'])}"
        else:
            key = candidate["candidate_id"]
        if key in merged:
            existing = merged[key]
            occurrences = existing.setdefault("source_occurrences", [])
            occurrences.append({
                "image": candidate.get("source_image"),
                "page": candidate.get("source_page"),
                "order": candidate.get("order"),
            })
            existing["duplicate_count"] = existing.get("duplicate_count", 1) + 1
            duplicates.append({"kept": existing["candidate_id"], "duplicate": candidate["candidate_id"]})
            continue
        candidate["source_occurrences"] = [{
            "image": candidate.get("source_image"),
            "page": candidate.get("source_page"),
            "order": candidate.get("order"),
        }]
        merged[key] = candidate
        if candidate["needs_link"] or candidate["needs_title"]:
            unresolved.append(candidate["candidate_id"])
    result = list(merged.values())
    pages = sorted({observation.get("page_number") for observation in observations if observation.get("page_number") is not None})
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now_iso(),
        "source_type": "screenshots",
        "favorites_names": sorted({observation.get("favorites_name") for observation in observations if observation.get("favorites_name")}),
        "page_start": min(pages) if pages else None,
        "page_end": max(pages) if pages else None,
        "page_numbers": pages,
        "continuous_pages": pages == list(range(min(pages), max(pages) + 1)) if pages else False,
        "candidates": result,
        "duplicates": duplicates,
        "pending": unresolved,
        "batch_size": None,
        "status": "awaiting_screening",
        "next_requires_confirmation": True,
    }


def load_ocr_map(paths):
    result = {}
    for path in paths or []:
        data = read_json(path)
        if data.get("status") == "ocr_completed":
            result[data.get("image")] = data.get("text", "")
    return result


def screening_template(intake):
    return [
        {
            "candidate_id": candidate["candidate_id"],
            "title": candidate.get("title"),
            "cover": candidate.get("cover"),
            "decision": "pending",
            "primary_type": None,
            "other_types": [],
            "title_reason": "",
            "cover_reason": "",
            "reason": "需要结合实际标题与封面判断",
        }
        for candidate in intake.get("candidates", [])
    ]


def apply_screening(intake, assessments):
    by_id = {item.get("candidate_id"): item for item in assessments}
    kept, skipped, pending = [], [], []
    for original in intake.get("candidates", []):
        candidate = dict(original)
        assessment = by_id.get(candidate["candidate_id"], {})
        decision = assessment.get("decision", "pending")
        primary = assessment.get("primary_type")
        other = assessment.get("other_types") or []
        title_reason = str(assessment.get("title_reason") or "").strip()
        cover_reason = str(assessment.get("cover_reason") or "").strip()
        reason = str(assessment.get("reason") or "").strip()
        enough_evidence = bool(title_reason and cover_reason and candidate.get("title") and candidate.get("cover"))
        if decision == "keep" and primary in ALLOWED_TYPES and primary not in other and all(tag in ALLOWED_TYPES for tag in other) and enough_evidence:
            candidate["screening_status"] = "keep"
            candidate["classification"] = {"primary_type": primary, "other_types": other}
            candidate["screening_reason"] = reason or f"{title_reason}；{cover_reason}"
            kept.append(candidate)
        elif decision == "skip" and enough_evidence and reason:
            candidate["screening_status"] = "skip"
            candidate["screening_reason"] = reason
            skipped.append(candidate)
        else:
            candidate["screening_status"] = "pending"
            candidate["screening_reason"] = reason or "标题、封面或分类证据不足"
            if decision == "keep" and primary not in ALLOWED_TYPES:
                candidate["screening_reason"] = "主要类型不属于五类允许保留类型"
            pending.append(candidate)
        for key in ("software", "software_aliases", "theme"):
            if assessment.get(key):
                candidate[key] = assessment[key]
    output = dict(intake)
    output["candidates"] = kept + skipped + pending
    output["keep"] = [candidate["candidate_id"] for candidate in kept]
    output["skip"] = [{"candidate_id": candidate["candidate_id"], "reason": candidate["screening_reason"]} for candidate in skipped]
    output["pending"] = [candidate["candidate_id"] for candidate in pending]
    output["status"] = "awaiting_screening_report"
    output["screened_at"] = now_iso()
    return output


def make_batch(observations, favorites_name, start_page, page_count, output_dir, previous_paths=None):
    if not favorites_name or start_page < 1 or page_count < 1:
        raise ValueError("A favorites name, positive start page and user-specified positive batch size are required")
    selected = [
        observation for observation in observations
        if observation.get("favorites_name") == favorites_name
        and start_page <= int(observation.get("page_number", -1)) < start_page + page_count
    ]
    if not selected:
        raise ValueError("No screenshots match the requested favorites and page range")
    batch = merge_observations(selected, output_dir)
    previous = []
    for path in previous_paths or []:
        previous.extend(read_json(path).get("candidates", []))
    known_ids = {candidate.get("bvid") for candidate in previous if candidate.get("bvid")}
    known_titles = {normalize_text(candidate.get("title")) for candidate in previous if candidate.get("title")}
    for candidate in batch["candidates"]:
        if (candidate.get("bvid") and candidate["bvid"] in known_ids) or normalize_text(candidate.get("title")) in known_titles:
            candidate["duplicate_of_previous_batch"] = True
            batch.setdefault("duplicates", []).append({"candidate_id": candidate["candidate_id"], "reason": "seen_in_previous_batch"})
    batch["batch_size"] = page_count
    batch["favorites_name"] = favorites_name
    batch["batch_id"] = f"favorites-{start_page:04d}-{start_page + page_count - 1:04d}"
    batch["status"] = "awaiting_screening"
    return batch


def report_batch(batch):
    report = dict(batch)
    report["status"] = "awaiting_next_confirmation"
    report["reported_at"] = now_iso()
    report["summary"] = {
        "candidate_count": len(batch.get("candidates", [])),
        "keep_count": len(batch.get("keep", [])),
        "skip_count": len(batch.get("skip", [])),
        "pending_count": len(batch.get("pending", [])),
        "page_start": batch.get("page_start"),
        "page_end": batch.get("page_end"),
    }
    return report


def main():
    parser = argparse.ArgumentParser(description="OCR and structure Bilibili video/favorites screenshots, then screen and batch candidates")
    subparsers = parser.add_subparsers(dest="command", required=True)
    ocr = subparsers.add_parser("ocr")
    ocr.add_argument("images", nargs="+", type=Path)
    ocr.add_argument("--output-dir", required=True, type=Path)
    ocr.add_argument("--languages", default="zh-Hans,en-US,ja-JP")
    merge = subparsers.add_parser("merge")
    merge.add_argument("observations", type=Path)
    merge.add_argument("--output-dir", required=True, type=Path)
    merge.add_argument("--ocr", nargs="*", type=Path, default=[])
    template = subparsers.add_parser("template")
    template.add_argument("intake", type=Path)
    template.add_argument("--output", required=True, type=Path)
    screen = subparsers.add_parser("screen")
    screen.add_argument("intake", type=Path)
    screen.add_argument("assessments", type=Path)
    screen.add_argument("--output", required=True, type=Path)
    batch = subparsers.add_parser("batch")
    batch.add_argument("observations", type=Path)
    batch.add_argument("--favorites-name", required=True)
    batch.add_argument("--start-page", type=int, required=True)
    batch.add_argument("--pages", type=int)
    batch.add_argument("--preferences", type=Path)
    batch.add_argument("--output-dir", required=True, type=Path)
    batch.add_argument("--previous", nargs="*", type=Path, default=[])
    report = subparsers.add_parser("report")
    report.add_argument("batch", type=Path)
    report.add_argument("--output", required=True, type=Path)
    next_batch = subparsers.add_parser("next")
    next_batch.add_argument("observations", type=Path)
    next_batch.add_argument("--previous-report", required=True, type=Path)
    next_batch.add_argument("--pages", type=int)
    next_batch.add_argument("--preferences", type=Path)
    next_batch.add_argument("--output-dir", required=True, type=Path)
    next_batch.add_argument("--previous", nargs="*", type=Path, default=[])
    next_batch.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.command == "ocr":
        results = run_ocr(args.images, args.output_dir, args.languages)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    if args.command == "merge":
        observations = read_json(args.observations)
        result = merge_observations(observations, args.output_dir, load_ocr_map(args.ocr))
        output = args.output_dir / "screenshot-intake.json"
    elif args.command == "template":
        result = screening_template(read_json(args.intake))
        output = args.output
    elif args.command == "screen":
        result = apply_screening(read_json(args.intake), read_json(args.assessments))
        output = args.output
    elif args.command in {"batch", "next"}:
        preferences = read_json(args.preferences) if args.preferences else {}
        if args.command == "batch":
            pages = args.pages or preferences.get("batch_pages")
            if not pages:
                parser.error("Specify --pages or a confirmed batch_pages preference")
            result = make_batch(read_json(args.observations), args.favorites_name, args.start_page, pages, args.output_dir, args.previous)
        else:
            previous_report = read_json(args.previous_report)
            if not args.confirm:
                parser.error("The next favorites batch requires explicit user confirmation after the report")
            if previous_report.get("status") != "awaiting_next_confirmation":
                parser.error("The previous batch must be reported before continuing")
            pages = args.pages or preferences.get("batch_pages") or previous_report.get("batch_size")
            if not pages:
                parser.error("Specify --pages or a confirmed batch_pages preference")
            result = make_batch(
                read_json(args.observations),
                previous_report["favorites_name"],
                int(previous_report["page_end"]) + 1,
                pages,
                args.output_dir,
                [args.previous_report, *args.previous],
            )
        output = args.output_dir / f"{result['batch_id']}.json"
    else:
        result = report_batch(read_json(args.batch))
        output = args.output
    write_json(output, result)
    print(json.dumps({"output": str(output), "status": result.get("status", "ready"), "candidate_count": len(result.get("candidates", result))}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
