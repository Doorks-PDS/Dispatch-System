"""Assemble the versioned workspace script from its checked-in source and unified diff."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from fastapi import Request
from starlette.responses import Response

BASE = "e24eac09e6f13737f7e6a246ed7684ec3faa48816f9fda1206c00315bf655966"
RELEASE = "42c37b867c6358acabe2a31274dd80c9189409603703ab7d09ee5c4d5a6965b3"
ASSETS = Path(__file__).resolve().parents[1] / "assets"


def apply_patch(original: bytes, patch: Path) -> bytes:
    lines = original.splitlines(keepends=True)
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
    return b"".join(result)


@lru_cache(maxsize=1)
def workspace_script(source: Path) -> bytes:
    original = source.read_bytes()
    digest = sha256(original).hexdigest()
    if digest == RELEASE:
        return original
    if digest != BASE:
        raise ValueError("Workspace source differs from the release base")
    previous = apply_patch(original, ASSETS / "workspace-719.patch")
    previous = apply_patch(previous, ASSETS / "workspace-760.patch")
    previous = apply_patch(previous, ASSETS / "workspace-761.patch")
    previous = apply_patch(previous, ASSETS / "workspace-762.patch")
    previous = apply_patch(previous, ASSETS / "workspace-763.patch")
    previous = apply_patch(previous, ASSETS / "workspace-764.patch")
    previous = apply_patch(previous, ASSETS / "workspace-765.patch")
    previous = apply_patch(previous, ASSETS / "workspace-766.patch")
    previous = apply_patch(previous, ASSETS / "workspace-767.patch")
    previous = apply_patch(previous, ASSETS / "workspace-771.patch")
    previous = apply_patch(previous, ASSETS / "workspace-772.patch")
    previous = apply_patch(previous, ASSETS / "workspace-773.patch")
    previous = apply_patch(previous, ASSETS / "workspace-774.patch")
    previous = apply_patch(previous, ASSETS / "workspace-775.patch")
    previous = apply_patch(previous, ASSETS / "workspace-776.patch")
    previous = apply_patch(previous, ASSETS / "workspace-777.patch")
    previous = apply_patch(previous, ASSETS / "workspace-779.patch")
    previous = apply_patch(previous, ASSETS / "workspace-780.patch")
    previous = apply_patch(previous, ASSETS / "workspace-783.patch")
    previous = apply_patch(previous, ASSETS / "workspace-784.patch")
    previous = apply_patch(previous, ASSETS / "workspace-785.patch")
    previous = apply_patch(previous, ASSETS / "workspace-788.patch")
    previous = apply_patch(previous, ASSETS / "workspace-797.patch")
    bundle = apply_patch(previous, ASSETS / "workspace-799.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-800.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-801.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-802.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-803.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-804.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-805.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-806.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-807.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-808.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-809.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-810.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-811.patch")
    bundle = apply_patch(bundle, ASSETS / "workspace-812.patch")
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
