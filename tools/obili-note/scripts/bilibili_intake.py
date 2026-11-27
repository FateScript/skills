#!/usr/bin/env python3
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from bilibili_media import USER_AGENT, fetch_json
from intake_common import (
    SCHEMA_VERSION,
    canonical_video_url,
    enrich_candidate,
    extract_av,
    extract_bvid,
    now_iso,
    public_error,
    write_json,
)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError(value)
    return number


def resolve_short_url(url, timeout=30):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.geturl()
    except urllib.error.HTTPError as error:
        if error.code not in {400, 403, 405, 501}:
            raise
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.geturl()


def normalize_source(raw, short_url_resolver=None):
    value = str(raw or "").strip().strip("，。；、")
    bvid = extract_bvid(value) if not value.lower().startswith(("http://", "https://")) else None
    if bvid:
        return {"kind": "video", "bvid": bvid, "page": 1, "raw": raw}
    if re.fullmatch(r"av[0-9]{1,15}", value, re.IGNORECASE):
        return {"kind": "video", "aid": int(value[2:]), "page": 1, "raw": raw}
    if not value.lower().startswith(("http://", "https://")):
        if re.match(r"^(?:www\.)?bilibili\.com/", value, re.IGNORECASE):
            value = "https://" + value
        else:
            return {"kind": "unknown", "raw": raw, "status": "unconfirmed"}
    parsed = urllib.parse.urlparse(value)
    host = (parsed.hostname or "").lower()
    if host == "b23.tv":
        resolver = short_url_resolver or resolve_short_url
        resolved = resolver(value)
        resolved_host = (urllib.parse.urlparse(resolved).hostname or "").lower()
        if resolved_host != "bilibili.com" and not resolved_host.endswith(".bilibili.com"):
            raise ValueError(f"Short link resolved outside Bilibili: {resolved_host or 'unknown host'}")
        result = normalize_source(resolved)
        result["short_url"] = value
        result["raw"] = raw
        return result
    if host != "bilibili.com" and not host.endswith(".bilibili.com"):
        return {"kind": "unknown", "raw": raw, "status": "unconfirmed", "host": host}
    query = urllib.parse.parse_qs(parsed.query)
    page = positive_int(query.get("p", ["1"])[0])
    match = re.search(r"/video/(BV[A-Za-z0-9]{10}|av[0-9]{1,15})(?:/|$)", parsed.path, re.IGNORECASE)
    if match:
        identifier = match.group(1)
        result = {"kind": "video", "page": page, "raw": raw, "input_url": value}
        if identifier.lower().startswith("av"):
            result["aid"] = int(identifier[2:])
        else:
            result["bvid"] = identifier
        return result
    if query.get("bvid") and extract_bvid(query["bvid"][0]):
        return {"kind": "video", "bvid": extract_bvid(query["bvid"][0]), "page": page, "raw": raw}
    if query.get("aid") and query["aid"][0].isdigit():
        return {"kind": "video", "aid": int(query["aid"][0]), "page": page, "raw": raw}
    lowered = parsed.path.lower()
    if "favlist" in lowered or "watchlater" in lowered or "medialist" in lowered:
        return {"kind": "favorites_or_other_list", "raw": raw, "url": value, "status": "needs_authorized_page"}
    if "space.bilibili.com" in host and any(token in lowered for token in ("collection", "series", "channel")):
        return {"kind": "up_collection_or_series_list", "raw": raw, "url": value, "status": "needs_page_verification"}
    return {"kind": "other_bilibili_page", "raw": raw, "url": value, "status": "needs_page_verification"}


def fetch_view(descriptor):
    if descriptor.get("bvid"):
        query = f"bvid={descriptor['bvid']}"
    else:
        query = f"aid={descriptor['aid']}"
    referer = "https://www.bilibili.com/"
    return fetch_json(f"https://api.bilibili.com/x/web-interface/view?{query}", referer)


def page_candidate(view, page_number=1, separate_page=False):
    pages = view.get("pages") or []
    if not pages:
        raise ValueError("The public metadata contains no video pages")
    if page_number > len(pages):
        raise ValueError(f"Requested page {page_number}; metadata has {len(pages)} page(s)")
    page = pages[page_number - 1]
    candidate = {
        "title": view.get("title") or page.get("part") or "Untitled",
        "page_title": page.get("part") or "",
        "bvid": view.get("bvid"),
        "aid": view.get("aid"),
        "cid": page.get("cid"),
        "page": page_number,
        "page_count": len(pages),
        "owner": (view.get("owner") or {}).get("name"),
        "cover": (view.get("pic") or "").replace("http://", "https://") or None,
        "published": view.get("pubdate"),
        "description": view.get("desc") or "",
        "duration": page.get("duration", view.get("duration")),
        "separate_page": separate_page,
        "evidence_level": "public_metadata",
    }
    candidate["url"] = canonical_video_url(candidate)
    return enrich_candidate(candidate)


def season_summary(view):
    season = view.get("ugc_season") or {}
    sections = season.get("sections") or []
    episodes = []
    for section in sections:
        for episode in section.get("episodes") or []:
            if episode.get("bvid"):
                episodes.append(episode)
    counts = Counter(episode["bvid"] for episode in episodes)
    duplicates = [{"bvid": bvid, "count": count} for bvid, count in counts.items() if count > 1]
    return season, episodes, {
        "id": season.get("id"),
        "title": season.get("title"),
        "recognizable_entry_count": len(episodes),
        "unique_bvid_count": len(counts),
        "duplicate_bvids": duplicates,
        "sections": [
            {"id": section.get("id"), "title": section.get("title"), "entry_count": len(section.get("episodes") or [])}
            for section in sections
        ],
    }


def classify_view(view):
    has_pages = len(view.get("pages") or []) > 1
    has_season = bool(view.get("ugc_season"))
    if has_pages and has_season:
        return "multi_p_with_ugc_season"
    if has_pages:
        return "multi_p"
    if has_season:
        return "ugc_season"
    return "single"


def select_targets(view, scope, expand, items):
    season, episodes, _ = season_summary(view)
    pages = view.get("pages") or []
    if scope == "current":
        return "current", [], False
    chosen_expand = expand
    if chosen_expand == "auto":
        chosen_expand = "season" if episodes else "pages"
    if chosen_expand == "season" and not episodes:
        raise ValueError("No accessible UP season episodes were found; this is not an empty collection claim")
    targets = episodes if chosen_expand == "season" else pages
    if scope == "selected":
        if not items:
            raise ValueError("Selected scope requires episode/page positions or BV ids")
        selected = []
        for item in items:
            if re.fullmatch(r"[0-9]+", item):
                position = int(item)
                if position < 1 or position > len(targets):
                    raise ValueError(f"Selection {position} is outside 1..{len(targets)}")
                selected.append(targets[position - 1])
            else:
                matches = [target for target in targets if target.get("bvid") == item]
                if not matches:
                    raise ValueError(f"Selection was not found in accessible metadata: {item}")
                selected.extend(matches)
        targets = selected
    return chosen_expand, targets, True


def inspect_source(raw, scope="current", expand="auto", items=None, confirmed=False, fetcher=None, short_url_resolver=None):
    fetcher = fetcher or fetch_view
    descriptor = normalize_source(raw, short_url_resolver)
    if descriptor["kind"] != "video":
        return {
            "input": descriptor,
            "kind": descriptor["kind"],
            "status": descriptor.get("status", "unconfirmed"),
            "candidates": [],
            "errors": [] if descriptor["kind"] != "unknown" else [public_error("unknown_input", "Cannot confirm this Bilibili input")],
        }
    view = fetcher(descriptor)
    kind = classify_view(view)
    page = descriptor.get("page", 1)
    current = page_candidate(view, page)
    _, episodes, season = season_summary(view)
    if episodes:
        current["collection"] = {"id": season["id"], "title": season["title"], "kind": "ugc_season"}
        current["collection_order"] = next((index for index, episode in enumerate(episodes, 1) if episode.get("bvid") == current.get("bvid")), None)
    if len(view.get("pages") or []) > 1:
        current["multi_p"] = {"page": page, "page_count": len(view["pages"])}
    expansion, targets, expanded = select_targets(view, scope, expand, items)
    if expanded and not confirmed:
        raise PermissionError("Expanding a multi-P video or season requires explicit user confirmation")
    candidates = [current]
    duplicate_entries = []
    if expanded:
        candidates = []
        seen = set()
        for position, target in enumerate(targets, 1):
            if expansion == "season":
                bvid = target.get("bvid")
                if bvid in seen:
                    duplicate_entries.append({"bvid": bvid, "reason": "duplicate_season_member"})
                    continue
                seen.add(bvid)
                member_view = fetcher({"kind": "video", "bvid": bvid, "page": 1})
                candidate = page_candidate(member_view, 1)
                candidate["collection_order"] = position
            else:
                page_number = int(target.get("page") or targets.index(target) + 1)
                candidate = page_candidate(view, page_number, separate_page=len(targets) > 1)
                candidate["collection_order"] = page_number
            if season.get("id") and expansion == "season":
                candidate["collection"] = {"id": season["id"], "title": season["title"], "kind": "ugc_season"}
            candidates.append(candidate)
    return {
        "input": descriptor,
        "kind": kind,
        "current_video": {"title": current["title"], "bvid": current.get("bvid"), "page": page},
        "page_count": len(view.get("pages") or []),
        "season": season if episodes else None,
        "scope": scope,
        "expanded": expanded,
        "expansion": expansion,
        "selection_confirmed": confirmed,
        "candidates": candidates,
        "duplicates": duplicate_entries,
        "errors": [],
    }


def inspect_many(sources, scope, expand, items, confirmed, fetcher=None, short_url_resolver=None, delay=0):
    records = []
    for index, source in enumerate(sources):
        try:
            records.append(inspect_source(source, scope, expand, items, confirmed, fetcher, short_url_resolver))
        except PermissionError:
            raise
        except (ValueError, RuntimeError, KeyError, OSError, urllib.error.URLError) as error:
            records.append({
                "input": {"raw": source},
                "kind": "access_or_identification_failure",
                "candidates": [],
                "errors": [public_error("metadata_unavailable", error)],
            })
        if delay and index + 1 < len(sources):
            time.sleep(delay)
    candidates = []
    for record in records:
        candidates.extend(record.get("candidates") or [])
    counts = Counter(candidate.get("bvid") for candidate in candidates if candidate.get("bvid"))
    unique_candidates = {}
    for candidate in candidates:
        key = candidate["candidate_id"]
        if key in unique_candidates:
            existing = unique_candidates[key]
            existing["duplicate_count"] = existing.get("duplicate_count", 1) + 1
            existing.setdefault("source_occurrences", []).append({"url": candidate.get("url"), "collection": candidate.get("collection")})
            continue
        candidate["source_occurrences"] = [{"url": candidate.get("url"), "collection": candidate.get("collection")}]
        unique_candidates[key] = candidate
    candidates = list(unique_candidates.values())
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now_iso(),
        "scope": scope,
        "records": records,
        "candidates": candidates,
        "duplicate_candidates": [{"bvid": bvid, "count": count} for bvid, count in counts.items() if count > 1],
        "pending": [record for record in records if not record.get("candidates")],
        "next_step": "screening_and_user_placement_confirmation",
    }


def main():
    parser = argparse.ArgumentParser(description="Normalize public Bilibili inputs and inspect video, multi-P and UP season metadata")
    parser.add_argument("sources", nargs="+", help="BV, av, Bilibili URL, b23.tv short URL, or list URL")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--scope", choices=("current", "all", "selected"), default="current")
    parser.add_argument("--expand", choices=("auto", "season", "pages"), default="auto")
    parser.add_argument("--items", help="Comma-separated season/page positions or BV ids for --scope selected")
    parser.add_argument("--confirm", action="store_true", help="Confirm the requested season/page expansion")
    parser.add_argument("--delay", type=float, default=0.1)
    args = parser.parse_args()
    items = [item.strip() for item in args.items.split(",") if item.strip()] if args.items else []
    try:
        result = inspect_many(args.sources, args.scope, args.expand, items, args.confirm, delay=args.delay)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        path = args.output_dir / "intake.json"
        write_json(path, result)
        print(json.dumps({"output": str(path), "candidate_count": len(result["candidates"]), "pending_count": len(result["pending"])}, ensure_ascii=False, indent=2))
    except (PermissionError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
