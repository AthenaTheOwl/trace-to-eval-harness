"""Check that cached cross-repo schemas match athena-site.

Every product repo keeps local copies under `ops/schemas-cache/` so
validators can run when the network is down. This gate compares each
cached schema with `athena-site/ops/schemas/` from a sibling checkout,
or with the GitHub raw copy when the sibling checkout is unavailable.

A download that fails is retried. If the source still cannot be reached,
the gate reports a warning and passes: an outage says nothing about
whether the cache is stale, and the next run compares again. A schema
that differs from its source, or that the source no longer publishes,
fails as before. Set `SCHEMA_CACHE_STRICT=1` to fail on an unreachable
source too.

Exit codes: 0 OK or source unreachable, 1 stale or missing cache entries.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "ops" / "schemas-cache"
DEFAULT_SOURCE_DIR = ROOT.parent / "athena-site" / "ops" / "schemas"
SOURCE_DIR = Path(os.environ.get("ATHENA_SITE_SCHEMA_ROOT", DEFAULT_SOURCE_DIR))
RAW_BASE_URL = (
    "https://raw.githubusercontent.com/AthenaTheOwl/athena-site/main/ops/schemas"
)
FETCH_TIMEOUT_SECONDS = 10
RETRY_WAIT_SECONDS = (2, 5)
STRICT = os.environ.get("SCHEMA_CACHE_STRICT") == "1"


class SourceUnreachable(Exception):
    """The source could not be reached, so nothing was compared."""


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_remote(name: str) -> Any:
    url = f"{RAW_BASE_URL}/{name}"
    req = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "cdcp/check_schema_cache_freshness"}
    )
    reason = "no attempt made"
    for wait in (*RETRY_WAIT_SECONDS, None):
        try:
            with urllib.request.urlopen(  # noqa: S310
                req, timeout=FETCH_TIMEOUT_SECONDS
            ) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(f"{name}: HTTP 404 at the source") from exc
            reason = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = exc.__class__.__name__
        if wait is not None:
            time.sleep(wait)
    raise SourceUnreachable(reason)


def load_source(name: str) -> Any:
    local = SOURCE_DIR / name
    if local.is_file():
        return load_json(local)
    return load_remote(name)


def main() -> int:
    if not CACHE_DIR.is_dir():
        print("check_schema_cache_freshness: ops/schemas-cache missing", file=sys.stderr)
        return 1

    cached = sorted(CACHE_DIR.glob("*.schema.json"))
    if not cached:
        print("check_schema_cache_freshness: no cached schemas found", file=sys.stderr)
        return 1

    violations: list[str] = []
    unreachable: list[str] = []
    for cached_path in cached:
        rel = cached_path.relative_to(ROOT).as_posix()
        try:
            cached_schema = load_json(cached_path)
        except json.JSONDecodeError as exc:
            violations.append(f"{rel}: invalid cached JSON ({exc})")
            continue

        if unreachable:
            # The source is down; do not wait through the retries again.
            unreachable.append(f"{rel}: not compared")
            continue

        try:
            source_schema = load_source(cached_path.name)
        except SourceUnreachable as exc:
            unreachable.append(f"{rel}: source unreachable ({exc})")
            continue
        except (
            FileNotFoundError,
            json.JSONDecodeError,
            urllib.error.URLError,
            TimeoutError,
            OSError,
        ) as exc:
            violations.append(
                f"{rel}: could not read source schema {cached_path.name} "
                f"({exc.__class__.__name__})"
            )
            continue

        if cached_schema != source_schema:
            violations.append(
                f"{rel}: stale cache; refresh from athena-site/ops/schemas/"
                f"{cached_path.name}"
            )

    if unreachable:
        summary = (
            "check_schema_cache_freshness: source unreachable; freshness not "
            f"checked for {len(unreachable)} of {len(cached)} schema(s)"
        )
        print(summary, file=sys.stderr)
        for note in unreachable:
            print(f"  - {note}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::warning::{summary}")
        if STRICT:
            violations.extend(unreachable)

    if violations:
        print("check_schema_cache_freshness: violations found", file=sys.stderr)
        for violation in violations:
            print(f"  - {violation}", file=sys.stderr)
        return 1

    if unreachable:
        return 0

    print(f"check_schema_cache_freshness OK ({len(cached)} schema(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
