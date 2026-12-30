"""Assemble the versioned workspace script from its checked-in source and unified diff."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from fastapi import Request
from starlette.responses import Response

BASE = "e24eac09e6f13737f7e6a246ed7684ec3faa48816f9fda1206c00315bf655966"
RELEASE = "139559fb5e2d79a025bc0561bd8af4a25e08b1379607bbe166c236da1d83594c"
ASSETS = Path(__file__).resolve().parents[1] / "assets"
PATCHES = (
    719, 760, 761, 762, 763, 764, 765, 766, 767, 771, 772, 773,
    774, 775, 776, 777, 779, 780, 783, 784, 785, 788, 797, 799,
    800, 801, 802, 803, 804, 805, 806, 807, 808, 809, 810, 811,
    812, 813, 814, 816, 818, 821, "821-mail", 822, 824, 825, 826,
)


def apply_patch(original: bytes, patch: Path) -> bytes:
    return b"".join(_apply_lines(original.splitlines(keepends=True), patch))


def _apply_lines(lines, patch):
    result = []
    offset = 0
    for line in patch.read_bytes().splitlines(keepends=True)[4:]:
        if line.startswith(b"@@ "):
            match = re.match(rb"@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", line)
            if not match:
                raise ValueError("Invalid workspace patch header")
            start = int(match[1]) if match[2] == b"0" else int(match[1]) - 1
            if start < offset:
                raise ValueError("Overlapping workspace patch")
            result.extend(lines[offset:start])
            offset = start
            continue
        marker, content = line[:1], line[1:]
        if marker not in (b" ", b"-", b"+"):
            raise ValueError("Invalid workspace patch line")
        if marker in (b" ", b"-"):
            if offset >= len(lines) or content != lines[offset]:
                raise ValueError("Workspace patch does not match the source")
            offset += 1
        if marker in (b" ", b"+"):
            result.append(content)
    result.extend(lines[offset:])
    return result


@lru_cache(maxsize=1)
def workspace_script(source: Path) -> bytes:
    original = source.read_bytes()
    digest = sha256(original).hexdigest()
    if digest == RELEASE:
        return original
    if digest != BASE:
        raise ValueError("Workspace source differs from the release base")
    # Keep a single line array during assembly. Re-splitting the two-megabyte
    # script after each patch delayed the first visit on a cold worker.
    lines = original.splitlines(keepends=True)
    for version in PATCHES:
        lines = _apply_lines(lines, ASSETS / f"workspace-{version}.patch")
    bundle = b"".join(lines)
    if sha256(bundle).hexdigest() != RELEASE:
        raise ValueError("Workspace script failed its release checksum")
    return bundle


def workspace_response(request: Request, source: Path):
    script = workspace_script(source)
    etag = '"' + RELEASE + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(script, media_type="text/javascript", headers=headers)
