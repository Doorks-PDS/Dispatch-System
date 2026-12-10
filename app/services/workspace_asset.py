"""Assemble the versioned workspace script from its checked-in source and unified diff."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from fastapi import Request
from starlette.responses import Response

BASE = "e24eac09e6f13737f7e6a246ed7684ec3faa48816f9fda1206c00315bf655966"
RELEASE = "6a0895f129d9535bc7736f5535f5506d0537b38e2f7cda30cee857a3f5a86084"
PATCH = Path(__file__).resolve().parents[1] / "assets" / "workspace-719.patch"


@lru_cache(maxsize=1)
def workspace_script(source: Path) -> bytes:
    original = source.read_bytes()
    digest = sha256(original).hexdigest()
    if digest == RELEASE:
        return original
    if digest != BASE:
        raise ValueError("Workspace source differs from the release base")
    lines = original.splitlines(keepends=True)
    result = []
    offset = 0
    for line in PATCH.read_bytes().splitlines(keepends=True)[4:]:
        if line.startswith(b"@@ "):
            match = re.match(rb"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", line)
            if not match:
                raise ValueError("Invalid workspace patch header")
            start = int(match[1]) - 1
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
    bundle = b"".join(result)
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
