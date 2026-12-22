"""Keep a second directory entry for unpublished local masters, without copying media.

Run before disk cleanup and periodically on macOS. Never remove an anchor or
overwrite a path. This protects against unlink, not in-place edits or disk loss.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path
import stat
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "protected_finals"


def local_path(uri: str, root: Path) -> Path | None:
    if uri.startswith("file://"):
        url = urlsplit(uri)
        if url.netloc not in ("", "localhost"):
            return None
        uri = unquote(url.path)
    path = Path(uri)
    if not path.is_absolute() and path.parts[:1] == ("artifacts",):
        path = root.parent / path
    if not path.is_relative_to(root) or path.suffix.lower() != ".mp4":
        return None
    if path.relative_to(root).parts[0] == ARCHIVE or ".." in path.parts:
        return None
    return path


def protect(root: Path, uri: str, *, apply: bool) -> str:
    path = local_path(uri, root)
    if path is None:
        return "outside"
    # The key remains stable when a folder disappears. Different paths with
    # identical basenames, including historical builds, never share a key.
    key = hashlib.sha256(os.fsencode(path.relative_to(root))).hexdigest()
    anchor = root / ARCHIVE / key[:2] / (key + ".mp4")
    for entry in (path, anchor):
        if entry.resolve() != entry or entry.is_symlink():
            return "unsafe"
        if entry.exists():
            st = entry.stat()
            if not stat.S_ISREG(st.st_mode) or not st.st_size:
                return "unsafe"
    if path.exists() and anchor.exists():
        return "protected" if path.samefile(anchor) else "conflict"
    if not path.exists() and not anchor.exists():
        return "missing"
    src, dst = (path, anchor) if path.exists() else (anchor, path)
    action = "protect" if src == path else "restore"
    if apply:
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if dst.parent.resolve(strict=True) != dst.parent or src.resolve(strict=True) != src:
            return "unsafe"
        os.link(src, dst, follow_symlinks=False)
        if not path.samefile(anchor):
            raise RuntimeError(f"Unverified anchor for {path}")
    return action


def _key(run_id, language):
    return str(run_id).replace("-", "").lower(), str(language or "").strip().lower()


def _unpublished_paths(finals, jobs, run_ids):
    published = set()
    publication_files = []
    for run_id, language, status, path in jobs:
        key = _key(run_id, language)
        if key[0] not in run_ids:
            continue
        if status == "published":
            published.add(key)
        elif path:
            publication_files.append((key, path))
    for key, path in publication_files:
        if key not in published:
            yield path
    for run_id, language, uri, sent_uri in finals:
        key = _key(run_id, language)
        if key[0] not in run_ids or key in published:
            continue
        if uri:
            yield uri
        # A delivery copy can be the last surviving source for a lost build.
        if isinstance(sent_uri, str) and sent_uri:
            yield sent_uri


def unpublished_uris():
    sys.path[:0] = [str(ROOT), str(ROOT / "admin_panel")]
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cf_admin.settings")
    import django
    django.setup()
    from django.contrib import admin
    from pipeline_admin.admin import ARCHIVED_TEST_RUN_STATUS, FINAL_VIDEO_ARTIFACT_TYPES, GuestRunFilter
    from pipeline_admin.models import GenerationArtifact, GenerationRun, PublicationJob

    guest = GuestRunFilter(None, {}, GenerationRun, admin.site._registry[GenerationRun])
    runs = GenerationRun.objects.exclude(guest.condition()).exclude(status=ARCHIVED_TEST_RUN_STATUS)
    run_ids = {pk.hex for pk in runs.values_list("pk", flat=True)}
    jobs = PublicationJob.objects.values_list("payload_json__run_id", "language", "status", "video_path")
    finals = GenerationArtifact.objects.filter(run__in=runs, artifact_type__in=FINAL_VIDEO_ARTIFACT_TYPES)
    yield from _unpublished_paths(
        finals.values_list("run_id", "language", "uri", "payload_json__telegram_delivery__sent_uri"),
        jobs, run_ids,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Create missing hard links without overwriting files")
    args = parser.parse_args()
    counts = Counter()
    for uri in sorted(set(unpublished_uris())):
        result = protect(ROOT / "artifacts", uri, apply=args.apply)
        counts[result] += 1
        if result in ("unsafe", "conflict"):
            print(result, repr(uri), file=sys.stderr)
    print("apply" if args.apply else "dry run", dict(counts))
    if counts["unsafe"] or counts["conflict"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
