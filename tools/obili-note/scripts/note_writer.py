#!/usr/bin/env python3
import argparse
import json
import os
import shutil
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from intake_common import (
    DEFAULT_EXCLUDED_DIRS,
    SCHEMA_VERSION,
    atomic_write_text,
    canonical_json_hash,
    ensure_within,
    normalize_text,
    now_iso,
    read_json,
    safe_note_title,
    safe_relative_path,
    sha256_file,
    write_json,
)


def yaml_scalar(value):
    return json.dumps(value, ensure_ascii=False)


def uses_frontmatter(vault_map, directory):
    notes = [note for note in vault_map.get("notes", []) if note["directory"] == directory]
    if not notes:
        return False
    return sum(bool(note.get("frontmatter_keys")) for note in notes) * 2 >= len(notes)


def render_intake_note(candidate, selection, plan_metadata, vault_map, full_content=None):
    directory = selection["path"]
    status = selection.get("status") or ("待看" if "待看" in vault_map.get("status_values", {}) else "待整理")
    collection = candidate.get("collection") or {}
    primary_type = (candidate.get("classification") or {}).get("primary_type")
    fields = {
        "title": candidate.get("title"),
        "bvid": candidate.get("bvid"),
        "aid": candidate.get("aid"),
        "up": candidate.get("owner"),
        "collection": collection.get("title"),
        "collection_order": candidate.get("collection_order"),
        "content_type": primary_type,
        "cover": selection.get("cover_reference") or candidate.get("cover"),
        "added": plan_metadata["created_at"][:10],
        "source_batch": plan_metadata["batch_id"],
        "directory": directory,
        "status": status,
        "screening_reason": candidate.get("screening_reason"),
    }
    lines = []
    if selection.get("use_frontmatter", uses_frontmatter(vault_map, directory)):
        tags = ["B站"]
        if primary_type:
            tags.append(primary_type)
        lines.extend(["---"])
        for key, value in fields.items():
            if value is not None:
                lines.append(f"{key}: {yaml_scalar(value)}")
        lines.append(f"tags: {yaml_scalar(tags)}")
        lines.extend(["---", ""])
    lines.extend(["> [!info] 视频归档"])
    if candidate.get("title"):
        lines.append(f"> 标题：{candidate['title']}")
    if candidate.get("url"):
        lines.append(f"> 原始链接：{candidate['url']}")
    identifiers = []
    if candidate.get("bvid"):
        identifiers.append(f"BV：{candidate['bvid']}")
    if candidate.get("aid"):
        identifiers.append(f"av：{candidate['aid']}")
    if identifiers:
        lines.append("> " + "｜".join(identifiers))
    if candidate.get("owner"):
        lines.append(f"> UP 主：{candidate['owner']}")
    if collection:
        lines.append(f"> 合集：{collection.get('title')}｜顺序：{candidate.get('collection_order') or '待确认'}")
    if primary_type:
        lines.append(f"> 分类：{primary_type}")
    if selection.get("cover_reference") or candidate.get("cover"):
        lines.append(f"> 封面：{selection.get('cover_reference') or candidate['cover']}")
    lines.append(f"> 添加日期：{plan_metadata['created_at'][:10]}｜来源批次：{plan_metadata['batch_id']}")
    lines.append(f"> 放置目录：{directory}｜状态：{status}")
    if candidate.get("screening_reason"):
        lines.append(f"> 筛选理由：{candidate['screening_reason']}")
    lines.append("")
    if full_content is not None:
        if full_content.startswith("---\n"):
            raise ValueError("Full note content must not contain a second frontmatter block")
        lines.append(full_content.rstrip() + "\n")
    else:
        lines.extend([
            "## 总纲",
            "### 归档状态",
            "这是一条待整理的视频归档。当前只记录标题、封面、公开元数据、分类依据与放置结果，尚未生成视频正文笔记。",
            "",
            "### 后续整理",
            "获得实际视频内容后，沿用现有 OB Skill 的媒体核对、代表帧、个人笔记风格和 Obsidian 验收流程补充正文。",
            "",
        ])
    return "\n".join(lines)


def metadata_update(candidate, selection, plan_metadata):
    collection = candidate.get("collection") or {}
    lines = [
        "",
        "> [!info] 视频归档补充",
        f"> 更新日期：{plan_metadata['created_at'][:10]}｜来源批次：{plan_metadata['batch_id']}",
    ]
    if collection:
        lines.append(f"> 合集：{collection.get('title')}｜顺序：{candidate.get('collection_order') or '待确认'}")
    if selection.get("path"):
        lines.append(f"> 本次确认目录：{selection['path']}")
    lines.append("")
    return "\n".join(lines)


def duplicate_notes(candidate, vault_map):
    matches = {}
    if candidate.get("bvid"):
        for path in vault_map.get("existing_ids", {}).get("bvids", {}).get(candidate["bvid"], []):
            matches[path] = "same_bvid"
    if candidate.get("aid"):
        for path in vault_map.get("existing_ids", {}).get("aids", {}).get(str(candidate["aid"]), []):
            matches[path] = "same_aid"
    title = normalize_text(candidate.get("title"))
    if title:
        for note in vault_map.get("notes", []):
            ratio = SequenceMatcher(None, title, normalize_text(note["stem"])).ratio()
            if ratio >= 0.88:
                matches.setdefault(note["path"], f"similar_title:{ratio:.2f}")
    return matches


def all_missing_parents(vault, directory):
    missing = []
    current = Path(directory)
    while current.parts and not (vault / current).exists():
        missing.append(str(current))
        current = current.parent
    return sorted(missing, key=lambda value: len(PurePosixPath(value).parts))


def local_cover_action(candidate, selection, vault, plan_metadata):
    cover = candidate.get("cover")
    if not cover or str(cover).startswith(("http://", "https://")):
        return None, None
    source = Path(cover).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Local cover is unavailable: {source}")
    attachment_dir = safe_relative_path(selection.get("attachment_dir") or "图片存储")
    destination = attachment_dir / f"{safe_note_title(candidate.get('title') or candidate['candidate_id'])}-cover{source.suffix.lower()}"
    selection["cover_reference"] = f"![[{destination.as_posix()}]]"
    action = {
        "action": "create_file",
        "source": str(source),
        "target": destination.as_posix(),
        "reason": "保存本次确认的视频封面",
    }
    return action, destination


def build_write_plan(intake, recommendations, vault_map, selections, recovery_dir, batch_id=None):
    vault = Path(vault_map["vault"]).resolve()
    candidates = {candidate["candidate_id"]: candidate for candidate in intake.get("candidates", []) if candidate.get("screening_status") == "keep"}
    options_by_id = {item["candidate_id"]: item.get("options", []) for item in recommendations.get("placements", [])}
    changes = []
    pending = []
    planned_targets = {}
    planned_video_ids = set()
    created_at = now_iso()
    batch_id = batch_id or intake.get("batch_id") or f"batch-{created_at.replace(':', '').replace('-', '')}"
    plan_metadata = {"created_at": created_at, "batch_id": batch_id}
    for candidate_id, selection in selections.items():
        candidate = candidates.get(candidate_id)
        if not candidate:
            pending.append({"candidate_id": candidate_id, "reason": "视频未通过筛选或不在本批候选中"})
            continue
        selection = dict(selection)
        identity = candidate.get("bvid") or (f"av{candidate['aid']}" if candidate.get("aid") else None)
        if identity and identity in planned_video_ids:
            pending.append({"candidate_id": candidate_id, "reason": "本批出现重复 BV／av，需先选择去重方式"})
            continue
        if identity:
            planned_video_ids.add(identity)
        options = options_by_id.get(candidate_id, [])
        if selection.get("choice") is not None:
            index = int(selection["choice"]) - 1
            if index < 0 or index >= len(options):
                pending.append({"candidate_id": candidate_id, "reason": "候选位置序号无效"})
                continue
            option = options[index]
            selection["path"] = option["path"]
            selection["requires_new_folder"] = option.get("requires_new_folder", False)
        elif not selection.get("path"):
            pending.append({"candidate_id": candidate_id, "reason": "尚未选择放置位置"})
            continue
        try:
            directory = safe_relative_path(selection["path"]).as_posix()
        except ValueError as error:
            pending.append({"candidate_id": candidate_id, "reason": str(error)})
            continue
        selection["path"] = directory
        if any(part in DEFAULT_EXCLUDED_DIRS for part in PurePosixPath(directory).parts):
            pending.append({"candidate_id": candidate_id, "reason": "目标位于排除目录"})
            continue
        exists_as_directory = any(item["path"] == directory for item in vault_map.get("directories", []))
        if not exists_as_directory and not selection.get("confirm_new_folder"):
            pending.append({"candidate_id": candidate_id, "reason": "新目录尚未获得明确创建确认", "path": directory})
            continue
        title = selection.get("note_title") or candidate.get("title")
        if candidate.get("separate_page") and candidate.get("page_title") and not selection.get("note_title"):
            title = f"{title}｜{candidate['page_title']}"
        try:
            note_title = safe_note_title(title)
        except ValueError as error:
            pending.append({"candidate_id": candidate_id, "reason": str(error)})
            continue
        target = f"{directory}/{note_title}.md"
        duplicates = duplicate_notes(candidate, vault_map)
        duplicate_action = selection.get("duplicate_action")
        if duplicate_action and duplicate_action not in {"skip", "update_metadata", "add_collection", "move"}:
            pending.append({"candidate_id": candidate_id, "reason": "未知的重复处理方式"})
            continue
        if duplicates and not duplicate_action:
            pending.append({"candidate_id": candidate_id, "reason": "发现重复视频或相似标题，需选择跳过、更新、补充合集或移动", "matches": duplicates})
            continue
        if duplicate_action and duplicate_action != "skip" and not duplicates:
            pending.append({"candidate_id": candidate_id, "reason": "没有可更新、补充或移动的重复笔记"})
            continue
        if target in planned_targets:
            pending.append({"candidate_id": candidate_id, "reason": "本批多个视频指向同一笔记路径", "target": target})
            continue
        planned_targets[target] = candidate_id
        if duplicate_action == "skip":
            changes.append({"action": "skip", "candidate_id": candidate_id, "reason": "用户确认跳过重复项目", "matches": duplicates})
            continue
        for parent in all_missing_parents(vault, PurePosixPath(directory)):
            action = {"action": "mkdir", "path": parent, "candidate_id": candidate_id}
            if action not in changes:
                changes.append(action)
        cover_action, _ = local_cover_action(candidate, selection, vault, plan_metadata) if not duplicate_action else (None, None)
        if cover_action:
            cover_target = vault / cover_action["target"]
            if cover_target.exists():
                selection["cover_reference"] = f"![[{cover_action['target']}]]"
            else:
                cover_action["candidate_id"] = candidate_id
                for parent in all_missing_parents(vault, PurePosixPath(cover_action["target"]).parent):
                    action = {"action": "mkdir", "path": parent, "candidate_id": candidate_id}
                    if action not in changes:
                        changes.append(action)
                changes.append(cover_action)
        if duplicate_action in {"update_metadata", "add_collection"}:
            existing = selection.get("existing_note") or next(iter(duplicates))
            if existing not in duplicates:
                pending.append({"candidate_id": candidate_id, "reason": "指定的既有笔记不在重复匹配中"})
                continue
            changes.append({
                "action": "update_note",
                "candidate_id": candidate_id,
                "target": existing,
                "duplicate_action": duplicate_action,
                "selection": selection,
            })
            continue
        if duplicate_action == "move":
            source = selection.get("existing_note") or next(iter(duplicates))
            if source not in duplicates:
                pending.append({"candidate_id": candidate_id, "reason": "指定的移动来源不在重复匹配中"})
                continue
            changes.append({
                "action": "move_note",
                "candidate_id": candidate_id,
                "source": source,
                "target": target,
                "selection": selection,
            })
            continue
        content = render_intake_note(candidate, selection, plan_metadata, vault_map)
        if selection.get("content_file"):
            full_content = Path(selection["content_file"]).expanduser().read_text(encoding="utf-8")
            content = render_intake_note(candidate, selection, plan_metadata, vault_map, full_content)
        changes.append({
            "action": "create_note",
            "candidate_id": candidate_id,
            "target": target,
            "content": content,
            "reason": "按用户确认的目录创建归档笔记",
        })
    plan = {
        "schema_version": SCHEMA_VERSION,
        "created_at": created_at,
        "batch_id": batch_id,
        "vault": str(vault),
        "recovery_dir": str(Path(recovery_dir).expanduser().resolve()),
        "status": "needs_user_input" if pending else "ready_for_confirmation",
        "changes": changes,
        "pending": pending,
        "candidates": {candidate_id: candidates[candidate_id] for candidate_id in selections if candidate_id in candidates},
        "preview": [
            f"{change['action']}: {change.get('target') or change.get('path') or change.get('candidate_id')}"
            for change in changes
        ],
    }
    plan["plan_hash"] = canonical_json_hash(plan)
    return plan


def write_new_file(path, data):
    with Path(path).open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def apply_write_plan(plan, confirmation_hash, confirmed=False):
    if not confirmed or confirmation_hash != plan["plan_hash"]:
        raise PermissionError("Applying notes requires the exact current plan hash and explicit confirmation")
    if plan["status"] != "ready_for_confirmation":
        raise ValueError("The plan still has unresolved user input")
    vault = Path(plan["vault"]).resolve()
    recovery = Path(plan["recovery_dir"]).resolve()
    if recovery == vault or vault in recovery.parents:
        raise ValueError("Recovery data must be stored outside the Vault")
    recovery.mkdir(parents=True, exist_ok=True)
    log = {
        "schema_version": SCHEMA_VERSION,
        "batch_id": plan["batch_id"],
        "plan_hash": plan["plan_hash"],
        "vault": str(vault),
        "recovery_dir": str(recovery),
        "started_at": now_iso(),
        "status": "applying",
        "actions": [],
    }
    log_path = recovery / "apply-log.json"
    write_json(log_path, log)
    try:
        for change in plan["changes"]:
            action = change["action"]
            if action == "skip":
                log["actions"].append({**change, "status": "skipped"})
                write_json(log_path, log)
                continue
            if action == "mkdir":
                target = ensure_within(vault / change["path"], vault)
                target.mkdir(exist_ok=False)
                record = {**change, "status": "created"}
            elif action in {"create_note", "create_file"}:
                target = ensure_within(vault / change["target"], vault)
                data = change["content"].encode("utf-8") if action == "create_note" else Path(change["source"]).read_bytes()
                write_new_file(target, data)
                record = {**change, "status": "created", "after_hash": sha256_file(target)}
                record.pop("content", None)
            elif action == "update_note":
                target = ensure_within(vault / change["target"], vault)
                before = target.read_bytes()
                backup = recovery / "files" / f"{len(log['actions']):04d}-{target.name}"
                backup.parent.mkdir(parents=True, exist_ok=True)
                write_new_file(backup, before)
                candidate = plan["candidates"][change["candidate_id"]]
                addition = metadata_update(candidate, change["selection"], plan)
                atomic_write_text(target, (before + addition.encode("utf-8")).decode("utf-8"))
                record = {
                    **change,
                    "status": "updated",
                    "backup": str(backup),
                    "before_hash": sha256_file(backup),
                    "after_hash": sha256_file(target),
                }
                record.pop("content", None)
            elif action == "move_note":
                source = ensure_within(vault / change["source"], vault)
                target = ensure_within(vault / change["target"], vault)
                if target.exists():
                    raise FileExistsError(f"Refusing to overwrite move target: {target}")
                backup = recovery / "files" / f"{len(log['actions']):04d}-{source.name}"
                backup.parent.mkdir(parents=True, exist_ok=True)
                write_new_file(backup, source.read_bytes())
                source.rename(target)
                record = {
                    **change,
                    "status": "moved",
                    "backup": str(backup),
                    "before_hash": sha256_file(backup),
                    "after_hash": sha256_file(target),
                }
            else:
                raise ValueError(f"Unsupported plan action: {action}")
            log["actions"].append(record)
            write_json(log_path, log)
        log["status"] = "completed"
        log["completed_at"] = now_iso()
        write_json(log_path, log)
        return log
    except BaseException as error:
        log["status"] = "failed"
        log["error"] = str(error)
        write_json(log_path, log)
        raise


def rollback_apply(log_path, confirmation_hash, confirmed=False):
    log_path = Path(log_path)
    log = read_json(log_path)
    current_hash = canonical_json_hash({key: value for key, value in log.items() if key not in {"status", "rolled_back_at", "rollback_notes"}})
    if not confirmed or confirmation_hash not in {log["plan_hash"], current_hash}:
        raise PermissionError("Rollback requires explicit confirmation and the plan or current log hash")
    if log["status"] == "rolled_back":
        raise ValueError("This apply log has already been rolled back")
    vault = Path(log["vault"]).resolve()
    notes = []
    for record in reversed(log["actions"]):
        status = record["status"]
        if status == "skipped":
            continue
        if status == "created" and record["action"] in {"create_note", "create_file"}:
            target = ensure_within(vault / record["target"], vault)
            if sha256_file(target) != record["after_hash"]:
                raise ValueError(f"Created file changed after apply; refusing to delete: {target}")
            target.unlink()
        elif status == "created" and record["action"] == "mkdir":
            target = ensure_within(vault / record["path"], vault)
            try:
                target.rmdir()
            except OSError:
                notes.append(f"保留非空目录：{target}")
        elif status == "updated":
            target = ensure_within(vault / record["target"], vault)
            if sha256_file(target) != record["after_hash"]:
                raise ValueError(f"Updated note changed after apply; refusing to restore: {target}")
            backup = Path(record["backup"])
            atomic_write_text(target, backup.read_text(encoding="utf-8"))
        elif status == "moved":
            source = ensure_within(vault / record["source"], vault)
            target = ensure_within(vault / record["target"], vault)
            if source.exists():
                raise ValueError(f"Move source now exists; refusing to overwrite: {source}")
            if sha256_file(target) != record["after_hash"]:
                raise ValueError(f"Moved note changed after apply; refusing to restore: {target}")
            target.rename(source)
        else:
            raise ValueError(f"Unsupported rollback record: {record}")
    log["status"] = "rolled_back"
    log["rolled_back_at"] = now_iso()
    log["rollback_notes"] = notes
    write_json(log_path, log)
    return log


def main():
    parser = argparse.ArgumentParser(description="Preview, confirm, apply and roll back Obsidian note placement plans")
    subparsers = parser.add_subparsers(dest="command", required=True)
    plan = subparsers.add_parser("plan")
    plan.add_argument("--intake", required=True, type=Path)
    plan.add_argument("--recommendations", required=True, type=Path)
    plan.add_argument("--vault-map", required=True, type=Path)
    plan.add_argument("--selections", required=True, type=Path)
    plan.add_argument("--recovery-dir", required=True, type=Path)
    plan.add_argument("--output", required=True, type=Path)
    apply = subparsers.add_parser("apply")
    apply.add_argument("--plan", required=True, type=Path)
    apply.add_argument("--confirm-hash", required=True)
    apply.add_argument("--confirm", action="store_true")
    rollback = subparsers.add_parser("rollback")
    rollback.add_argument("--log", required=True, type=Path)
    rollback.add_argument("--confirm-hash", required=True)
    rollback.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.command == "plan":
        result = build_write_plan(read_json(args.intake), read_json(args.recommendations), read_json(args.vault_map), read_json(args.selections), args.recovery_dir)
        write_json(args.output, result)
    elif args.command == "apply":
        result = apply_write_plan(read_json(args.plan), args.confirm_hash, args.confirm)
    else:
        result = rollback_apply(args.log, args.confirm_hash, args.confirm)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
