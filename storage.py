from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import threading
from urllib.parse import urlparse

import folder_paths

JSON_FILENAME = "url_images.json"
_STORAGE_LOCK = threading.Lock()


def get_storage_path() -> str:
    return os.path.join(folder_paths.get_input_directory(), JSON_FILENAME)


def validate_image_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError("Image URL must be a string.")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Image URL cannot be empty.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid HTTP(S) image URL: {cleaned}")
    return cleaned


def _parse_timestamp_key(ts: str) -> float:
    if not isinstance(ts, str) or not ts:
        return 0.0
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _read_raw_entries_unlocked(path: str) -> list[dict]:
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []

    seen: set[str] = set()
    cleaned_entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        ts = item.get("timestamp")
        if not isinstance(url, str) or not url.strip():
            continue
        if not isinstance(ts, str) or not ts.strip():
            continue
        norm_url = url.strip()
        if norm_url in seen:
            continue
        seen.add(norm_url)
        cleaned_entries.append({"url": norm_url, "timestamp": ts.strip()})
    return cleaned_entries


def _write_entries_atomic_unlocked(path: str, entries: list[dict]) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".url_images_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def load_entries() -> list[dict]:
    path = get_storage_path()
    with _STORAGE_LOCK:
        entries = _read_raw_entries_unlocked(path)
    indexed = list(enumerate(entries))
    indexed.sort(key=lambda pair: (_parse_timestamp_key(pair[1]["timestamp"]), pair[0]))
    return [entry for _, entry in indexed]


def get_urls_ordered() -> list[str]:
    return [entry["url"] for entry in load_entries()]


def add_url(url: str) -> tuple[dict, bool]:
    cleaned = validate_image_url(url)
    path = get_storage_path()
    with _STORAGE_LOCK:
        entries = _read_raw_entries_unlocked(path)
        for existing in entries:
            if existing["url"] == cleaned:
                return (dict(existing), False)

        now = datetime.now(timezone.utc)
        if entries:
            last_ts_str = entries[-1]["timestamp"]
            last_epoch = _parse_timestamp_key(last_ts_str)
            if now.timestamp() <= last_epoch:
                last_dt = datetime.fromtimestamp(last_epoch, tz=timezone.utc)
                now = last_dt + timedelta(microseconds=1)

        new_entry = {
            "url": cleaned,
            "timestamp": now.isoformat(timespec="microseconds"),
        }
        entries.append(new_entry)
        _write_entries_atomic_unlocked(path, entries)
        return (dict(new_entry), True)
