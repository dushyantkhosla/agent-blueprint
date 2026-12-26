#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///

"""List a YouTube channel's videos (URL, Title, Age, Views) as a table.

Uses YouTube's internal Innertube browse API because yt-dlp's flat-playlist
mode does not expose view counts or upload ages.

Usage:
    uv run scripts/channel_videos.py "https://www.youtube.com/@aiDotEngineer/videos"
    uv run scripts/channel_videos.py <url> --format csv --out videos.csv
    uv run scripts/channel_videos.py <url> --tab shorts --limit 50
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

API_URL = "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false"
WEB_CTX = {
    "client": {
        "clientName": "WEB",
        "clientVersion": "2.20250101.00.00",
        "hl": "en",
        "gl": "US",
    }
}

# Browse params for each channel tab
TAB_PARAMS = {
    "videos": "EgZ2aWRlb3PyBgQKAjoA",
    "shorts": "EgZzaG9ydHPyBgUKA5oBAA%3D%3D",
    "streams": "EgZzdHJlYW1z8gYECgJ6AA%3D%3D",
}


def _get(url: str, timeout: int = 60) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _post(payload: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def resolve_channel_id(url: str) -> str:
    """Resolve a channel URL (handle, custom URL, or /channel/UC...) to a UC id."""
    m = re.search(r"/channel/(UC[\w-]{22})", url)
    if m:
        return m.group(1)
    html = _get(url)
    for pattern in (r'"channelId":"(UC[\w-]{22})"', r"/channel/(UC[\w-]{22})"):
        m = re.search(pattern, html)
        if m:
            return m.group(1)
    raise SystemExit(f"Could not resolve channel ID from: {url}")


def _find_all(obj, key: str, out: list) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                out.append(v)
            _find_all(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            _find_all(v, key, out)


def _text_runs(runs: list) -> str:
    return "".join(r.get("text", "") for r in runs or [])


def parse_page(data: dict) -> list[dict]:
    """Extract rows from one browse/continuation response (handles old + new layouts)."""
    rows: list[dict] = []

    lockups: list = []
    _find_all(data, "lockupViewModel", lockups)
    for lv in lockups:
        vid = lv.get("contentId")
        if not vid:
            continue
        md = lv.get("metadata", {}).get("lockupMetadataViewModel", {})
        title = md.get("title", {}).get("content", "") or _text_runs(
            md.get("title", {}).get("runs")
        )
        parts: list[str] = []
        cmvm = md.get("metadata", {}).get("contentMetadataViewModel", {})
        for row in cmvm.get("metadataRows", []):
            for p in row.get("metadataParts", []):
                txt = p.get("text", {}).get("content") or _text_runs(p.get("text", {}).get("runs"))
                if txt:
                    parts.append(txt)
        rows.append(_build_row(vid, title, parts))

    renderers: list = []
    _find_all(data, "videoRenderer", renderers)
    for vr in renderers:
        vid = vr.get("videoId")
        if not vid:
            continue
        title = _text_runs(vr.get("title", {}).get("runs"))
        parts = []
        for txt in (
            vr.get("viewCountText", {}).get("simpleText"),
            vr.get("publishedTimeText", {}).get("simpleText"),
            vr.get("shortViewCountText", {}).get("simpleText"),
        ):
            if txt:
                parts.append(txt)
        rows.append(_build_row(vid, title, parts))

    return rows


def _build_row(video_id: str, title: str, parts: list[str]) -> dict:
    views = next((p for p in parts if "view" in p.lower()), "")
    age = next(
        (p for p in parts if "ago" in p.lower() or "streamed" in p.lower() or "premiere" in p.lower()),
        "",
    )
    return {
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": title,
        "age": age,
        "views": views,
    }


def _next_token(data: dict) -> str | None:
    items: list = []
    _find_all(data, "continuationItemRenderer", items)
    for it in items:
        tok = it.get("continuationEndpoint", {}).get("continuationCommand", {}).get("token")
        if tok:
            return tok
    cmds: list = []
    _find_all(data, "continuationCommand", cmds)
    return cmds[-1]["token"] if cmds else None


def fetch_channel_videos(
    channel_id: str, tab: str = "videos", limit: int | None = None
) -> list[dict]:
    """Paginate through a channel tab and collect all video rows."""
    payload: dict = {
        "context": WEB_CTX,
        "browseId": channel_id,
        "params": TAB_PARAMS[tab],
    }
    rows: list[dict] = []
    seen: set[str] = set()
    page = 0

    while True:
        page += 1
        data = _post(payload)
        new = [r for r in parse_page(data) if r["url"] not in seen]
        for r in new:
            seen.add(r["url"])
            rows.append(r)
        print(
            f"  page {page}: {len(new)} new (total {len(rows)})", file=sys.stderr
        )
        if limit and len(rows) >= limit:
            rows = rows[:limit]
            break
        tok = _next_token(data)
        if not tok or not new:
            break
        payload = {"context": WEB_CTX, "continuation": tok}
        time.sleep(0.5)

    return rows


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|")


def write_output(rows: list[dict], fmt: str, out: str | None) -> None:
    if fmt == "json":
        content = json.dumps(rows, ensure_ascii=False, indent=2)
    elif fmt == "csv":
        import io

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["URL", "Title", "Age", "Views"])
        for r in rows:
            w.writerow([r["url"], r["title"], r["age"], r["views"]])
        content = buf.getvalue()
    else:  # markdown table
        lines = ["| URL | Title | Age | Views |", "|---|---|---|---|"]
        for r in rows:
            lines.append(
                f"| {r['url']} | {_md_escape(r['title'])} | {r['age']} | {r['views']} |"
            )
        content = "\n".join(lines)

    if out:
        Path(out).write_text(content, encoding="utf-8")
        print(f"Wrote {len(rows)} rows to {out}", file=sys.stderr)
    else:
        print(content)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Extract URL | Title | Age | Views for a YouTube channel tab."
    )
    p.add_argument("url", help="Channel URL, e.g. https://www.youtube.com/@handle/videos")
    p.add_argument(
        "--tab",
        choices=sorted(TAB_PARAMS),
        default="videos",
        help="Channel tab to scrape (default: videos)",
    )
    p.add_argument("--limit", type=int, default=None, help="Stop after N videos")
    p.add_argument(
        "--format",
        choices=("table", "csv", "json"),
        default="table",
        help="Output format (default: markdown table)",
    )
    p.add_argument("--out", default=None, help="Write output to file instead of stdout")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    channel_id = resolve_channel_id(args.url)
    print(f"Channel ID: {channel_id}", file=sys.stderr)
    rows = fetch_channel_videos(channel_id, tab=args.tab, limit=args.limit)
    write_output(rows, args.format, args.out)


if __name__ == "__main__":
    main()
