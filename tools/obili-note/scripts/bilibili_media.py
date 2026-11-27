#!/usr/bin/env python3
import argparse
import http.client
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "Mozilla/5.0 (Macintosh; Apple Silicon) AppleWebKit/537.36 Chrome/131 Safari/537.36"
MAX_DOWNLOAD_ATTEMPTS = 4
DURATION_TOLERANCE_SECONDS = 2.0


def parse_bvid(value):
    match = re.search(r"(?<![A-Za-z0-9])(BV[A-Za-z0-9]+)(?![A-Za-z0-9])", value)
    if not match:
        raise ValueError("No BV id found in the supplied URL or text")
    return match.group(1)


def positive_page(value):
    try:
        page = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Page must be a positive integer") from error
    if page < 1:
        raise argparse.ArgumentTypeError("Page must be a positive integer")
    return page


def page_from_source(value):
    raw = urllib.parse.parse_qs(urllib.parse.urlparse(value).query).get("p", [None])[0]
    if raw is None:
        return 1
    try:
        return positive_page(raw)
    except argparse.ArgumentTypeError as error:
        raise ValueError(f"Invalid p value in source URL: {raw}") from error


def fetch_json(url, referer):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Referer": referer})
    with urllib.request.urlopen(request, timeout=45) as response:
        payload = json.load(response)
    if payload.get("code") != 0:
        raise RuntimeError(f"Bilibili API error {payload.get('code')}: {payload.get('message')}")
    return payload["data"]


def probe_media(path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height",
            "-of", "json", str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def media_duration(info, label):
    try:
        return float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(f"No readable duration for {label}") from error


def validate_duration(info, expected, label):
    actual = media_duration(info, label)
    if expected is not None and abs(actual - float(expected)) > DURATION_TOLERANCE_SECONDS:
        raise RuntimeError(
            f"{label} duration {actual:.3f}s does not match selected page duration "
            f"{float(expected):.3f}s; do not use incomplete media"
        )
    return actual


def content_range_total(value):
    match = re.search(r"/([0-9]+)$", value or "")
    return int(match.group(1)) if match else None


def stream_urls(stream):
    urls = [stream.get("baseUrl") or stream.get("base_url")]
    urls.extend(stream.get("backupUrl") or stream.get("backup_url") or [])
    return list(dict.fromkeys(url for url in urls if url))


def download(urls, path, referer, overwrite):
    if path.exists() and path.stat().st_size > 0 and not overwrite:
        return "reused"
    partial = path.with_suffix(path.suffix + ".part")
    if overwrite and partial.exists():
        partial.unlink()
    errors = []
    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        offset = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": USER_AGENT, "Referer": referer}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        url = urls[attempt % len(urls)]
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=60) as response:
                status = response.getcode()
                content_range = response.headers.get("Content-Range", "")
                total = content_range_total(content_range)
                mode = "ab" if offset and status == 206 else "wb"
                if mode == "ab":
                    match = re.match(r"bytes ([0-9]+)-", content_range)
                    if not match or int(match.group(1)) != offset:
                        raise RuntimeError("Server returned an unexpected Content-Range while resuming")
                elif offset:
                    offset = 0
                if total is None and response.headers.get("Content-Length"):
                    total = offset + int(response.headers["Content-Length"])
                with partial.open(mode) as output:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
            size = partial.stat().st_size
            if size == 0:
                raise RuntimeError(f"Downloaded empty file: {path.name}")
            if total is not None and size != total:
                raise RuntimeError(f"Incomplete download for {path.name}: {size} of {total} bytes")
            partial.replace(path)
            return "downloaded"
        except urllib.error.HTTPError as error:
            if error.code == 416 and offset:
                total = content_range_total(error.headers.get("Content-Range", ""))
                if total == offset and partial.exists() and partial.stat().st_size == total:
                    partial.replace(path)
                    return "downloaded"
            errors.append(f"HTTP {error.code} at {url}")
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, ConnectionError, OSError, RuntimeError) as error:
            errors.append(f"{type(error).__name__}: {error}")
        if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
            time.sleep(2 ** attempt)
    raise RuntimeError(
        f"Download failed after {MAX_DOWNLOAD_ATTEMPTS} attempts; partial file retained at {partial}. "
        f"Last error: {errors[-1] if errors else 'unknown error'}"
    )


def write_media_info(output_dir, info, metadata):
    enriched = dict(info)
    enriched.update({
        "bvid": metadata["bvid"],
        "page": metadata["page"],
        "source_url": metadata["source_url"],
    })
    path = output_dir / "media-info.json"
    path.write_text(json.dumps(enriched, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def result(output_dir, source_path, media_info_path, metadata, info, reused, selected_video=None):
    video_stream = next((stream for stream in info.get("streams", []) if stream.get("codec_type") == "video"), {})
    return {
        "metadata": str(output_dir / "metadata.json"),
        "source": str(source_path),
        "page": metadata["page"],
        "reused": reused,
        "video_stream": selected_video or video_stream,
        "media_info": str(media_info_path),
    }


def main():
    parser = argparse.ArgumentParser(description="Fetch public Bilibili metadata and a resumable AVC video/audio pair for note-making")
    parser.add_argument("source", help="Bilibili URL or BV id; an existing ?p=N selects that page")
    parser.add_argument("--page", type=positive_page, help="1-based collection page; overrides ?p=N")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--metadata-only", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    try:
        bvid = parse_bvid(args.source)
        page_number = args.page or page_from_source(args.source)
        referer = f"https://www.bilibili.com/video/{bvid}/"
        if page_number > 1:
            referer += f"?p={page_number}"
        output_dir = args.output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        view = fetch_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", referer)
        pages = view["pages"]
        if page_number > len(pages):
            raise ValueError(f"Page {page_number} is unavailable; this video has {len(pages)} page(s)")
        page = pages[page_number - 1]
        cid = page["cid"]
        metadata = {
            "bvid": bvid,
            "aid": view["aid"],
            "cid": cid,
            "page": page_number,
            "page_count": len(pages),
            "pages": [
                {"page": index, "cid": item["cid"], "duration": item.get("duration"), "part": item.get("part", "")}
                for index, item in enumerate(pages, start=1)
            ],
            "title": view["title"],
            "duration": page.get("duration", view["duration"]),
            "pubdate": view["pubdate"],
            "owner": view["owner"]["name"],
            "description": view.get("desc", ""),
            "cover": view.get("pic", "").replace("http://", "https://"),
            "source_url": referer,
            "page_title": page.get("part", ""),
        }
        metadata_path = output_dir / "metadata.json"
        if metadata_path.exists() and not args.overwrite:
            try:
                previous = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeError):
                previous = None
            if previous and (previous.get("bvid"), previous.get("cid")) != (bvid, cid):
                raise RuntimeError("Output directory belongs to another Bilibili page; use a separate directory or explicit --overwrite")
        metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.metadata_only:
            print(json.dumps(metadata, ensure_ascii=False, indent=2))
            return

        source_path = output_dir / "source.mp4"
        if source_path.exists() and source_path.stat().st_size > 0 and not args.overwrite:
            media_info = probe_media(source_path)
            validate_duration(media_info, metadata["duration"], "Existing source")
            media_info_path = write_media_info(output_dir, media_info, metadata)
            print(json.dumps(result(output_dir, source_path, media_info_path, metadata, media_info, True), ensure_ascii=False, indent=2))
            return

        play = fetch_json(
            f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=64&fnval=16&fourk=0",
            referer,
        )
        dash = play.get("dash")
        if not dash or not dash.get("video"):
            raise RuntimeError("No public DASH video returned; do not bypass login or access controls")
        all_videos = dash["video"]
        avc_videos = [item for item in all_videos if item.get("codecs", "").startswith("avc1")]
        videos = avc_videos or all_videos
        video = max(videos, key=lambda item: (item.get("width", 0) * item.get("height", 0), item.get("bandwidth", 0)))
        video_path = output_dir / "video.m4s"
        audio_path = output_dir / "audio.m4s"
        download(stream_urls(video), video_path, referer, args.overwrite)
        video_info = probe_media(video_path)
        validate_duration(video_info, metadata["duration"], "Video stream")

        audio = None
        audio_candidates = sorted(dash.get("audio") or [], key=lambda item: item.get("bandwidth", 0), reverse=True)
        audio_errors = []
        for index, candidate in enumerate(audio_candidates):
            audio = candidate
            download(stream_urls(candidate), audio_path, referer, args.overwrite or index > 0)
            audio_info = probe_media(audio_path)
            try:
                validate_duration(audio_info, metadata["duration"], "Audio stream")
                stream_drift = abs(
                    media_duration(audio_info, "Audio stream")
                    - media_duration(video_info, "Video stream")
                )
                if stream_drift > 0.5:
                    raise RuntimeError(
                        f"Audio/video duration mismatch {stream_drift:.3f}s; "
                        "do not merge a shortened audio track"
                    )
                break
            except RuntimeError as error:
                audio_errors.append(str(error))
                if index + 1 == len(audio_candidates):
                    raise RuntimeError("; ".join(audio_errors)) from error

        temporary_source = output_dir / "source.part.mp4"
        command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video_path)]
        if audio is not None:
            command.extend(["-i", str(audio_path)])
        command.extend(["-c", "copy", str(temporary_source)])
        subprocess.run(command, check=True)
        media_info = probe_media(temporary_source)
        validate_duration(media_info, metadata["duration"], "Merged source")
        temporary_source.replace(source_path)
        media_info_path = write_media_info(output_dir, media_info, metadata)
        selected_video = {key: video.get(key) for key in ("width", "height", "bandwidth", "codecs")}
        print(json.dumps(result(output_dir, source_path, media_info_path, metadata, media_info, False, selected_video), ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, KeyError, OSError, subprocess.CalledProcessError, urllib.error.URLError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
