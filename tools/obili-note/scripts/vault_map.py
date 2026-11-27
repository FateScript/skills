#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

import yaml

from intake_common import (
    BVID_RE,
    DEFAULT_EXCLUDED_DIRS,
    SCHEMA_VERSION,
    normalize_text,
    now_iso,
    read_json,
    safe_relative_path,
    write_json,
)

AV_LINK_RE = re.compile(r"bilibili\.com/video/av([0-9]{1,15})", re.IGNORECASE)
INDEX_NAMES = {"moc", "索引", "导航", "主页", "首页", "目录", "page"}
SOFTWARE_ALIASES = {
    "After Effects": ("after effects", "ae"),
    "Blender": ("blender",),
    "Cinema 4D": ("cinema 4d", "c4d"),
    "Houdini": ("houdini", "胡迪尼"),
    "Cavalry": ("cavalry",),
    "TouchDesigner": ("touchdesigner", "touch designer", "td"),
    "Aseprite": ("aseprite",),
    "Godot": ("godot", "gobot"),
    "Figma": ("figma",),
    "Glyphs": ("glyphs",),
    "DaVinci Resolve": ("davinci resolve", "davinci", "达芬奇"),
    "OpenUtau": ("openutau", "open utau"),
    "Rive": ("rive",),
}
TYPE_DIRECTORY_WORDS = {
    "教程贴": ("教程", "笔记", "技巧", "入门"),
    "思路贴": ("思路", "理论", "经验", "规律", "审美", "概念"),
    "介绍贴": ("介绍", "展示", "解析", "分享"),
    "信息贴": ("信息", "资讯", "记录", "索引"),
    "软件资源贴": ("资源", "软件", "插件", "素材", "工具"),
}


def frontmatter_and_ids(path):
    frontmatter = {}
    identifiers = {"bvids": set(), "aids": set()}
    with path.open("r", encoding="utf-8", errors="replace") as source:
        prefix = source.read(65536)
        if prefix.startswith("---\n") or prefix.startswith("---\r\n"):
            match = re.match(r"\A---\s*\n(.*?)\n(?:---|\.\.\.)\s*(?:\n|$)", prefix, re.DOTALL)
            if match:
                try:
                    data = yaml.safe_load(match.group(1)) or {}
                    if isinstance(data, dict):
                        frontmatter = data
                except yaml.YAMLError:
                    frontmatter = {"_parse_error": True}
        identifiers["bvids"].update(BVID_RE.findall(prefix))
        identifiers["aids"].update(int(value) for value in AV_LINK_RE.findall(prefix))
        for line in source:
            identifiers["bvids"].update(BVID_RE.findall(line))
            identifiers["aids"].update(int(value) for value in AV_LINK_RE.findall(line))
    return frontmatter, identifiers


def scan_vault(vault, extra_exclusions=None):
    vault = Path(vault).expanduser().resolve()
    if not vault.is_dir():
        raise ValueError(f"Vault is not accessible: {vault}")
    excluded = set(DEFAULT_EXCLUDED_DIRS)
    excluded.update(extra_exclusions or [])
    excluded.add("图片存储")
    notes = []
    directories = []
    indexes = []
    existing_ids = {"bvids": {}, "aids": {}}
    frontmatter_keys = Counter()
    status_values = Counter()
    naming_examples = {}

    def walk(folder, relative=""):
        entries = sorted(os.scandir(folder), key=lambda entry: entry.name.casefold())
        directory_notes = []
        for entry in entries:
            if entry.name.startswith(".") or entry.name in excluded:
                continue
            if entry.is_symlink():
                continue
            entry_relative = str(PurePosixPath(relative) / entry.name) if relative else entry.name
            if entry.is_dir(follow_symlinks=False):
                walk(Path(entry.path), entry_relative)
            elif entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() == ".md":
                directory_notes.append(entry_relative)
                path = Path(entry.path)
                metadata, ids = frontmatter_and_ids(path)
                keys = sorted(str(key) for key in metadata if not str(key).startswith("_"))
                frontmatter_keys.update(keys)
                status = metadata.get("status", metadata.get("状态"))
                if status:
                    status_values[str(status)] += 1
                for bvid in ids["bvids"]:
                    existing_ids["bvids"].setdefault(bvid, []).append(entry_relative)
                for aid in ids["aids"]:
                    existing_ids["aids"].setdefault(str(aid), []).append(entry_relative)
                note = {
                    "path": entry_relative,
                    "stem": Path(entry.name).stem,
                    "directory": str(PurePosixPath(entry_relative).parent),
                    "frontmatter_keys": keys,
                    "status": status,
                    "tags": metadata.get("tags", []),
                    "bvids": sorted(ids["bvids"]),
                    "aids": sorted(ids["aids"]),
                    "note_type": "bilibili_video" if ids["bvids"] or ids["aids"] else "other",
                }
                notes.append(note)
                raw_stem = Path(entry.name).stem.casefold()
                stem = normalize_text(Path(entry.name).stem)
                is_moc = re.search(r"(?<![a-z0-9])moc(?![a-z0-9])", raw_stem) is not None
                if stem in {normalize_text(name) for name in INDEX_NAMES} or is_moc or any(token in stem for token in ("索引", "导航", "主页", "首页")):
                    indexes.append(entry_relative)
        if relative:
            directories.append({
                "path": relative,
                "depth": len(PurePosixPath(relative).parts),
                "note_count": len(directory_notes),
                "note_types": dict(Counter(note["note_type"] for note in notes if note["directory"] == relative)),
            })
            naming_examples[relative] = directory_notes[:5]

    walk(vault)
    directory_mappings = []
    for directory in directories:
        path = directory["path"]
        name = PurePosixPath(path).name
        directory_mappings.append({
            "directory_path": path,
            "theme_or_software": name,
            "existing_note_types": directory["note_types"],
            "suitable_for": "根据目录名、已有视频笔记和用户确认映射判断；不读取无关正文",
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now_iso(),
        "vault": str(vault),
        "scan_scope": "directory_names, markdown_paths, frontmatter and Bilibili identifiers only",
        "excluded_directories": sorted(excluded),
        "directories": directories,
        "directory_mappings": directory_mappings,
        "notes": notes,
        "indexes": indexes,
        "existing_ids": existing_ids,
        "frontmatter_keys": dict(frontmatter_keys),
        "status_values": dict(status_values),
        "naming_examples": naming_examples,
    }


def merged_aliases(preferences):
    aliases = {software: set(values) for software, values in SOFTWARE_ALIASES.items()}
    for software, values in (preferences.get("aliases") or {}).items():
        if isinstance(values, str):
            values = [values]
        aliases.setdefault(software, set()).update(values)
    return aliases


def alias_matches(alias, text):
    alias = alias.casefold()
    text = text.casefold()
    if alias.isascii() and len(alias) <= 3:
        return re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text) is not None
    return alias in text


def detect_software(candidate, aliases):
    if candidate.get("software"):
        return candidate["software"]
    title = str(candidate.get("title") or "").casefold()
    matches = []
    for software, values in aliases.items():
        for alias in values:
            if alias_matches(alias, title):
                matches.append((len(alias), software))
    return max(matches)[1] if matches else None


def best_related_note(candidate, directory, notes):
    title = normalize_text(candidate.get("title"))
    if not title:
        return None, 0
    best = (None, 0)
    for note in notes:
        if note["directory"] != directory:
            continue
        ratio = SequenceMatcher(None, title, normalize_text(note["stem"])).ratio()
        if ratio > best[1]:
            best = (note["path"], ratio)
    return best


def recommend_positions(candidate, vault_map, preferences=None, maximum=4):
    preferences = preferences or {}
    aliases = merged_aliases(preferences)
    software = detect_software(candidate, aliases)
    primary_type = (candidate.get("classification") or {}).get("primary_type")
    mappings = preferences.get("directory_mappings") or []
    options = []
    alias_matched = False
    for directory in vault_map.get("directories", []):
        path = directory["path"]
        path_folded = path.casefold()
        path_parts = {part.casefold() for part in PurePosixPath(path).parts}
        score = 0.0
        reasons = []
        matched_aliases = set()
        if software:
            for alias in aliases.get(software, set()):
                if alias_matches(alias, path_folded):
                    matched_aliases.add(alias)
            if matched_aliases:
                alias_matched = True
                exact = any(alias.casefold() in path_parts for alias in matched_aliases)
                score += 0.68 if exact else 0.52
                reasons.append(f"目录与软件 {software} 的名称／别名匹配")
        for mapping in mappings:
            if mapping.get("path") != path:
                continue
            if mapping.get("software") and mapping.get("software") == software:
                score = max(score, 0.95)
                reasons.append("使用用户已确认的软件目录映射")
            elif mapping.get("content_type") and mapping.get("content_type") == primary_type:
                score = max(score, 0.82)
                reasons.append("使用用户已确认的内容类型目录映射")
        for word in TYPE_DIRECTORY_WORDS.get(primary_type, ()):
            if word in path:
                score += 0.17
                reasons.append(f"目录包含适合{primary_type}的“{word}”分类")
                break
        related, similarity = best_related_note(candidate, path, vault_map.get("notes", []))
        if related and similarity >= 0.35:
            score += min(0.14, similarity * 0.14)
            reasons.append(f"与现有笔记《{PurePosixPath(related).stem}》相近")
        if directory.get("note_types", {}).get("bilibili_video"):
            score += 0.04
            reasons.append("该目录已有 B 站视频笔记")
        if score < 0.28:
            continue
        options.append({
            "path": path,
            "reason": "；".join(dict.fromkeys(reasons)),
            "related_note": related if similarity >= 0.35 else None,
            "match_confidence": round(min(0.99, 0.18 + score), 2),
            "requires_new_folder": False,
            "recommended": False,
        })
    options.sort(key=lambda option: (-option["match_confidence"], option["path"]))
    options = options[:maximum]
    new_directory = None
    parents = preferences.get("new_software_parents") or {}
    parent = parents.get(software) or parents.get("*")
    if software and not alias_matched and parent:
        parent = str(safe_relative_path(parent))
        known_paths = {directory["path"] for directory in vault_map.get("directories", [])}
        if parent in known_paths:
            new_path = str(PurePosixPath(parent) / software)
            if new_path not in known_paths and all(option["path"] != new_path for option in options):
                new_directory = {
                    "path": new_path,
                    "reason": f"未发现 {software} 的现有或别名目录；父目录 {parent} 已由用户确认",
                    "related_note": None,
                    "match_confidence": 0.6,
                    "requires_new_folder": True,
                    "recommended": False,
                    "software": software,
                    "parent": parent,
                }
                if len(options) < maximum:
                    options.append(new_directory)
    if options:
        options[0]["recommended"] = True
    return {
        "candidate_id": candidate["candidate_id"],
        "title": candidate.get("title"),
        "software": software,
        "primary_type": primary_type,
        "options": options,
        "new_directory_suggestion": new_directory,
        "needs_user_choice": len(options) < 3,
        "choice_reason": "可靠候选不足 3 个，需用户指定；不以无关目录凑数" if len(options) < 3 else "等待用户选择",
    }


def recommend_many(intake, vault_map, preferences=None):
    candidates = intake.get("keep_candidates")
    if candidates is None:
        candidates = [candidate for candidate in intake.get("candidates", []) if candidate.get("screening_status") == "keep"]
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now_iso(),
        "placements": [recommend_positions(candidate, vault_map, preferences) for candidate in candidates],
        "status": "awaiting_user_placement_confirmation",
    }


def main():
    parser = argparse.ArgumentParser(description="Read minimal Vault classification metadata and recommend non-duplicated note placements")
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan = subparsers.add_parser("scan")
    scan.add_argument("--vault", required=True, type=Path)
    scan.add_argument("--output", required=True, type=Path)
    scan.add_argument("--exclude", nargs="*", default=[])
    scan.add_argument("--preferences", type=Path)
    recommend = subparsers.add_parser("recommend")
    recommend.add_argument("--vault-map", required=True, type=Path)
    recommend.add_argument("--intake", required=True, type=Path)
    recommend.add_argument("--preferences", type=Path)
    recommend.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "scan":
        preferences = read_json(args.preferences) if args.preferences else {}
        exclusions = [*args.exclude, *(preferences.get("excluded_directories") or [])]
        result = scan_vault(args.vault, exclusions)
    else:
        preferences = read_json(args.preferences) if args.preferences else {}
        result = recommend_many(read_json(args.intake), read_json(args.vault_map), preferences)
    write_json(args.output, result)
    print(json.dumps({"output": str(args.output), "status": result.get("status", "scanned")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
