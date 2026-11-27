#!/usr/bin/env python3
import argparse
import difflib
import json
import os
from pathlib import Path

from intake_common import (
    ALLOWED_TYPES,
    SCHEMA_VERSION,
    atomic_write_text,
    canonical_json_hash,
    now_iso,
    read_json,
    safe_relative_path,
    sha256_bytes,
    sha256_file,
    write_json,
)


def default_preferences():
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": 0,
        "updated_at": None,
        "batch_pages": None,
        "aliases": {},
        "directory_mappings": [],
        "new_software_parents": {},
        "excluded_directories": [],
        "content_preferences": {},
    }


def default_store_dir():
    return Path(os.environ.get("VIDEO_NOTE_PREFS_HOME", "~/.config/ObiliNote_skill")).expanduser()


def load_preferences(store_dir):
    path = Path(store_dir) / "preferences.json"
    return read_json(path) if path.exists() else default_preferences()


def record_preference(store_dir, event, confirmed=False):
    if not confirmed:
        raise PermissionError("Recording a user correction requires explicit confirmation")
    store_dir = Path(store_dir)
    kind = event.get("kind")
    if kind in {"core_rule", "screening_rule", "directory_creation_rule", "note_template", "self_modification"}:
        return {"status": "core_review_required", "reason": "Use core-propose to review a diff before modifying core rules"}
    current = load_preferences(store_dir)
    apply_to_future = bool(event.get("apply_to_future"))
    record = {
        "time": now_iso(),
        "kind": kind,
        "apply_to_future": apply_to_future,
        "source": "user-confirmed",
        "revision_before": current["revision"],
    }
    detail_keys = ("software", "alias", "path", "parent", "content_type", "decision", "pages", "reason")
    record["details"] = {key: event[key] for key in detail_keys if key in event}
    if apply_to_future:
        updated = dict(current)
        if kind == "batch_pages":
            pages = int(event["pages"])
            if pages < 1:
                raise ValueError("batch_pages must be positive")
            updated["batch_pages"] = pages
        elif kind == "alias":
            software = str(event["software"]).strip()
            alias = str(event["alias"]).strip()
            if not software or not alias:
                raise ValueError("software and alias are required")
            for existing_software, values in (updated["aliases"] or {}).items():
                existing_values = [values] if isinstance(values, str) else values
                if alias in existing_values and existing_software != software and not event.get("override"):
                    raise ValueError(f"Alias already maps to {existing_software}; explicit override is required")
            values = updated["aliases"].setdefault(software, [])
            if isinstance(values, str):
                values = [values]
                updated["aliases"][software] = values
            if alias not in values:
                values.append(alias)
            if event.get("override"):
                for existing_software, values in updated["aliases"].items():
                    if existing_software == software:
                        continue
                    if isinstance(values, str):
                        values = [values]
                    updated["aliases"][existing_software] = [value for value in values if value != alias]
        elif kind == "directory_mapping":
            path = safe_relative_path(event["path"]).as_posix()
            mapping = {"path": path}
            if event.get("software"):
                mapping["software"] = event["software"]
            if event.get("content_type"):
                if event["content_type"] not in ALLOWED_TYPES:
                    raise ValueError("Unknown content_type")
                mapping["content_type"] = event["content_type"]
            if len(mapping) < 2:
                raise ValueError("directory_mapping requires software or content_type")
            updated["directory_mappings"] = [
                item for item in updated["directory_mappings"]
                if not (item.get("path") == path and item.get("software") == mapping.get("software") and item.get("content_type") == mapping.get("content_type"))
            ]
            updated["directory_mappings"].append(mapping)
        elif kind == "new_software_parent":
            software = str(event["software"]).strip()
            if not software:
                raise ValueError("software is required")
            updated["new_software_parents"][software] = safe_relative_path(event["parent"]).as_posix()
        elif kind == "excluded_directory":
            path = safe_relative_path(event["path"]).as_posix()
            if path not in updated["excluded_directories"]:
                updated["excluded_directories"].append(path)
        elif kind == "content_preference":
            content_type = event["content_type"]
            decision = event["decision"]
            if content_type not in ALLOWED_TYPES or decision not in {"keep", "skip"}:
                raise ValueError("Invalid content preference")
            updated["content_preferences"][content_type] = {
                "decision": decision,
                "reason": str(event.get("reason") or "用户确认的分类偏好")[:300],
            }
        else:
            raise ValueError(f"Unsupported preference kind: {kind}")
        updated["revision"] = current["revision"] + 1
        updated["updated_at"] = now_iso()
        write_json(store_dir / "history" / f"{updated['revision']:06d}.json", updated)
        write_json(store_dir / "preferences.json", updated)
        record["revision_after"] = updated["revision"]
        record["status"] = "applied_to_future"
    else:
        record["revision_after"] = current["revision"]
        record["status"] = "recorded_once"
    from intake_common import append_jsonl
    append_jsonl(store_dir / "events.jsonl", record)
    return record


def preference_diff(store_dir, from_revision, to_revision):
    store_dir = Path(store_dir)
    before = read_json(store_dir / "history" / f"{from_revision:06d}.json") if from_revision else default_preferences()
    after = read_json(store_dir / "history" / f"{to_revision:06d}.json") if to_revision else load_preferences(store_dir)
    before_text = json.dumps(before, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    after_text = json.dumps(after, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    return "\n".join(difflib.unified_diff(before_text, after_text, fromfile=f"revision-{from_revision}", tofile=f"revision-{to_revision or 'current'}", lineterm="")) + "\n"


def rollback_preferences(store_dir, revision, confirmed=False):
    if not confirmed:
        raise PermissionError("Preference rollback requires explicit confirmation")
    store_dir = Path(store_dir)
    current = load_preferences(store_dir)
    target = default_preferences() if revision == 0 else read_json(store_dir / "history" / f"{revision:06d}.json")
    restored = dict(target)
    restored["revision"] = current["revision"] + 1
    restored["updated_at"] = now_iso()
    restored["rolled_back_from"] = current["revision"]
    write_json(store_dir / "history" / f"{restored['revision']:06d}.json", restored)
    write_json(store_dir / "preferences.json", restored)
    from intake_common import append_jsonl
    append_jsonl(store_dir / "events.jsonl", {"time": now_iso(), "kind": "preference_rollback", "revision_before": current["revision"], "revision_after": restored["revision"], "restored_revision": revision})
    return restored


def propose_core(store_dir, skill_root, changes, summary):
    skill_root = Path(skill_root).resolve()
    proposal_changes = []
    for relative, updated_file in changes:
        relative = safe_relative_path(relative).as_posix()
        base_path = (skill_root / relative).resolve()
        if skill_root not in base_path.parents and base_path != skill_root:
            raise ValueError("Core change is outside the skill")
        updated_path = Path(updated_file).expanduser().resolve()
        base_bytes = base_path.read_bytes() if base_path.exists() else b""
        base_text = base_bytes.decode("utf-8") if base_bytes else ""
        updated_text = updated_path.read_text(encoding="utf-8")
        diff = "\n".join(difflib.unified_diff(base_text.splitlines(), updated_text.splitlines(), fromfile=f"a/{relative}", tofile=f"b/{relative}", lineterm="")) + "\n"
        proposal_changes.append({
            "path": relative,
            "base_existed": base_path.exists(),
            "base_hash": sha256_bytes(base_bytes) if base_path.exists() else None,
            "updated_hash": sha256_bytes(updated_text.encode("utf-8")),
            "diff": diff,
            "updated_text": updated_text,
        })
    identity = canonical_json_hash({"changes": proposal_changes, "summary": summary, "time": now_iso()})
    proposal_id = f"core-{identity[:16]}"
    proposal = {
        "schema_version": SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "created_at": now_iso(),
        "summary": summary,
        "skill_root": str(skill_root),
        "changes": proposal_changes,
        "status": "proposed",
    }
    write_json(Path(store_dir) / "core-proposals" / f"{proposal_id}.json", proposal)
    return proposal


def core_proposal(store_dir, proposal_id):
    return read_json(Path(store_dir) / "core-proposals" / f"{proposal_id}.json")


def save_core_proposal(store_dir, proposal):
    write_json(Path(store_dir) / "core-proposals" / f"{proposal['proposal_id']}.json", proposal)


def apply_core(store_dir, proposal_id, skill_root, confirmed=False):
    if not confirmed:
        raise PermissionError("Core changes require explicit approval after reviewing the diff")
    store_dir = Path(store_dir)
    proposal = core_proposal(store_dir, proposal_id)
    if proposal["status"] != "proposed":
        raise ValueError("Only a proposed core change can be applied")
    skill_root = Path(skill_root).resolve()
    if skill_root != Path(proposal["skill_root"]).resolve():
        raise ValueError("Skill root differs from the reviewed proposal")
    backup_root = store_dir / "core-backups" / proposal_id / "files"
    for change in proposal["changes"]:
        target = (skill_root / change["path"]).resolve()
        if skill_root not in target.parents:
            raise ValueError("Core target escapes the skill root")
        current_hash = sha256_file(target) if target.exists() else None
        if current_hash != change["base_hash"]:
            raise ValueError(f"Base file changed after proposal; re-review required: {change['path']}")
    for change in proposal["changes"]:
        target = skill_root / change["path"]
        if change["base_existed"]:
            backup = backup_root / change["path"]
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(target.read_bytes())
        atomic_write_text(target, change["updated_text"])
    proposal["status"] = "applied"
    proposal["applied_at"] = now_iso()
    save_core_proposal(store_dir, proposal)
    from intake_common import append_jsonl
    append_jsonl(store_dir / "core-history.jsonl", {"time": proposal["applied_at"], "proposal_id": proposal_id, "action": "applied", "summary": proposal["summary"]})
    return proposal


def rollback_core(store_dir, proposal_id, skill_root, confirmed=False):
    if not confirmed:
        raise PermissionError("Core rollback requires explicit confirmation")
    store_dir = Path(store_dir)
    proposal = core_proposal(store_dir, proposal_id)
    if proposal["status"] != "applied":
        raise ValueError("Only an applied core change can be rolled back")
    skill_root = Path(skill_root).resolve()
    for change in proposal["changes"]:
        target = skill_root / change["path"]
        if not target.exists() or sha256_file(target) != change["updated_hash"]:
            raise ValueError(f"Applied file has later changes; refusing to overwrite: {change['path']}")
    for change in reversed(proposal["changes"]):
        target = skill_root / change["path"]
        if change["base_existed"]:
            backup = store_dir / "core-backups" / proposal_id / "files" / change["path"]
            if sha256_file(backup) != change["base_hash"]:
                raise ValueError(f"Backup identity mismatch: {change['path']}")
            atomic_write_text(target, backup.read_text(encoding="utf-8"))
        else:
            target.unlink()
    proposal["status"] = "rolled_back"
    proposal["rolled_back_at"] = now_iso()
    save_core_proposal(store_dir, proposal)
    from intake_common import append_jsonl
    append_jsonl(store_dir / "core-history.jsonl", {"time": proposal["rolled_back_at"], "proposal_id": proposal_id, "action": "rolled_back"})
    return proposal


def main():
    parser = argparse.ArgumentParser(description="Manage confirmed Obsidian-note preferences and reviewable core-skill versions")
    parser.add_argument("--store-dir", type=Path, default=default_store_dir())
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("show")
    record = subparsers.add_parser("record")
    record.add_argument("event", type=Path)
    record.add_argument("--confirm", action="store_true")
    diff = subparsers.add_parser("diff")
    diff.add_argument("--from-revision", type=int, required=True)
    diff.add_argument("--to-revision", type=int)
    rollback = subparsers.add_parser("rollback")
    rollback.add_argument("--revision", type=int, required=True)
    rollback.add_argument("--confirm", action="store_true")
    propose = subparsers.add_parser("core-propose")
    propose.add_argument("--skill-root", required=True, type=Path)
    propose.add_argument("--change", action="append", required=True, help="relative/path=updated-file")
    propose.add_argument("--summary", required=True)
    apply = subparsers.add_parser("core-apply")
    apply.add_argument("proposal_id")
    apply.add_argument("--skill-root", required=True, type=Path)
    apply.add_argument("--confirm", action="store_true")
    core_rollback = subparsers.add_parser("core-rollback")
    core_rollback.add_argument("proposal_id")
    core_rollback.add_argument("--skill-root", required=True, type=Path)
    core_rollback.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.command == "show":
        result = load_preferences(args.store_dir)
    elif args.command == "record":
        result = record_preference(args.store_dir, read_json(args.event), args.confirm)
    elif args.command == "diff":
        result = {"diff": preference_diff(args.store_dir, args.from_revision, args.to_revision)}
    elif args.command == "rollback":
        result = rollback_preferences(args.store_dir, args.revision, args.confirm)
    elif args.command == "core-propose":
        changes = []
        for value in args.change:
            relative, separator, updated = value.partition("=")
            if not separator:
                raise ValueError("--change requires relative/path=updated-file")
            changes.append((relative, updated))
        result = propose_core(args.store_dir, args.skill_root, changes, args.summary)
    elif args.command == "core-apply":
        result = apply_core(args.store_dir, args.proposal_id, args.skill_root, args.confirm)
    else:
        result = rollback_core(args.store_dir, args.proposal_id, args.skill_root, args.confirm)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
