#!/usr/bin/env python3
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

SCHEMA_VERSION = 1
ALLOWED_TYPES = ("教程贴", "思路贴", "介绍贴", "信息贴", "软件资源贴")
BVID_RE = re.compile(r"(?<![A-Za-z0-9])(BV[A-Za-z0-9]{10})(?![A-Za-z0-9])")
AV_RE = re.compile(r"(?<![A-Za-z0-9])(?:av)?([0-9]{1,15})(?![A-Za-z0-9])", re.IGNORECASE)
DEFAULT_EXCLUDED_DIRS = {
    ".git",
    ".obsidian",
    ".trash",
    ".github-vault-sync-encrypted",
    "__pycache__",
}


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def atomic_write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def write_json(path, data):
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def append_jsonl(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
        output.flush()
        os.fsync(output.fileno())


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_hash(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(payload)


def normalize_text(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in value if char.isalnum())


def safe_relative_path(value):
    path = PurePosixPath(str(value or "").replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"Unsafe Vault-relative path: {value}")
    return path


def safe_note_title(value):
    value = unicodedata.normalize("NFKC", str(value or "")).strip()
    value = value.replace("/", "／").replace("\\", "＼").replace("\x00", "")
    value = re.sub(r"[\r\n]+", " ", value).strip(" .")
    if not value or value in {".", ".."}:
        raise ValueError("A usable note title is required")
    return value[:180].rstrip(" .")


def extract_bvid(text):
    match = BVID_RE.search(str(text or ""))
    return match.group(1) if match else None


def extract_av(text):
    match = re.search(r"(?<![A-Za-z0-9])av([0-9]{1,15})(?![A-Za-z0-9])", str(text or ""), re.IGNORECASE)
    return int(match.group(1)) if match else None


def canonical_video_url(candidate):
    bvid = candidate.get("bvid")
    aid = candidate.get("aid")
    page = int(candidate.get("page") or 1)
    if bvid:
        url = f"https://www.bilibili.com/video/{bvid}/"
    elif aid:
        url = f"https://www.bilibili.com/video/av{aid}/"
    else:
        return None
    return f"{url}?p={page}" if page > 1 else url


def candidate_id(candidate):
    if candidate.get("bvid"):
        base = f"bvid:{candidate['bvid']}"
    elif candidate.get("aid"):
        base = f"aid:{candidate['aid']}"
    elif candidate.get("url"):
        base = f"url:{candidate['url']}"
    else:
        basis = f"{candidate.get('title', '')}|{candidate.get('owner', '')}|{candidate.get('source_image', '')}|{candidate.get('order', '')}"
        base = f"unresolved:{sha256_bytes(basis.encode('utf-8'))[:16]}"
    if candidate.get("page", 1) and int(candidate.get("page", 1)) > 1 and candidate.get("separate_page"):
        base += f":p{candidate['page']}"
    return base


def enrich_candidate(candidate):
    candidate = dict(candidate)
    candidate.setdefault("schema_version", SCHEMA_VERSION)
    candidate.setdefault("page", 1)
    candidate.setdefault("screening_status", "unreviewed")
    candidate.setdefault("evidence_level", "metadata_only")
    candidate["url"] = canonical_video_url(candidate) or candidate.get("url")
    candidate["candidate_id"] = candidate_id(candidate)
    candidate.setdefault("needs_link", not bool(candidate.get("bvid") or candidate.get("aid") or candidate.get("url")))
    return candidate


def public_error(kind, message, **extra):
    return {"status": "error", "kind": kind, "message": str(message), **extra}


def ensure_within(path, root):
    path = Path(path).resolve()
    root = Path(root).resolve()
    try:
        path.relative_to(root)
    except ValueError as error:
        raise ValueError(f"Path is outside the authorized root: {path}") from error
    return path
