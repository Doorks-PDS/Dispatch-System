"""Bounded edits of PDS evidence only. Never send the job record or log document content."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os

import httpx
from app.services.atlas_settings import chat_model


_trace = ContextVar("pds_wording_synthetic_check", default=None)


@contextmanager
def trace_probe():
    """Isolated to the synthetic check. Capture stages and HTTP status, never messages."""
    steps = []
    token = _trace.set(steps)
    try:
        yield steps
    finally:
        _trace.reset(token)


def stage(name):
    steps = _trace.get()
    if steps is not None:
        steps.append(name)


def _object(**props):
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


_STRING = {"type": "string"}
_BOOL = {"type": "boolean"}
_AUDIT = _object(supported=_BOOL, complete=_BOOL)
_PROPOSAL = _object(wording=_STRING)


def _request(task, system, evidence, *, schema=None, limit=1600):
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        stage("unconfigured")
        raise RuntimeError("Moses editing is unavailable")
    model = chat_model("pds")
    request = dict(model=model, store=False, instructions=system, input=evidence, max_output_tokens=limit)
    if model.startswith("gpt-4.1"):
        request["temperature"] = 0.1
    if schema:
        request["text"] = dict(format=dict(type="json_schema", name=task, strict=True, schema=schema))
    stage(task)
    try:
        response = httpx.post(
            "https://api.openai.com/v1/responses",
            json=request,
            timeout=12,
            headers={"Authorization": "Bearer " + key},
        )
        response.raise_for_status()
        result = response.json()
        if result.get("status") not in (None, "completed"):
            stage("incomplete")
            raise RuntimeError("Incomplete edit")
        raw = "".join(
            p.get("text", "")
            for message in result["output"]
            for p in message.get("content", [])
            if p.get("type") == "output_text"
        )
        value = json.loads(raw) if schema else raw
        stage("received")
        return value
    except httpx.HTTPStatusError as exc:
        stage(f"http_{exc.response.status_code}")
        raise
    except httpx.TimeoutException:
        stage("timeout")
        raise
    except (KeyError, ValueError, TypeError, AttributeError, httpx.HTTPError):
        stage("invalid_response")
        raise


def invoice_call(instructions, body):
    rows = body["openings"]
    if "proposal" in body:
        return _request("invoice_audit", instructions, json.dumps(body), schema=_AUDIT, limit=450)
    keys = [row["opening"] for row in rows]
    schema = _object(
        paragraphs=dict(type="array", items=_object(opening=dict(type="string", enum=keys), work=_STRING))
    )
    return _request(
        "invoice_edit",
        instructions,
        json.dumps(body),
        schema=schema,
        limit=min(4000, max(1200, len(rows) * 240)),
    )


def document_text(system, body):
    if system.startswith("Compare the source proposal") or system.startswith("Audit each PDS"):
        # Use the same machine-checked booleans as invoice review.
        audit = system.replace("Answer YES only if", "Set supported and complete to true only if").replace(
            "Otherwise answer NO.", "Otherwise set the applicable field to false."
        )
        result = _request("scope_audit", audit, body, schema=_AUDIT, limit=450)
        return "YES" if result.get("supported") is True and result.get("complete") is True else "NO"
    if "Return JSON mapping each form ID" in system:
        return _request("field_recovery", system, body)
    result = _request(
        "proposal_edit",
        system + " Put the plain customer paragraphs in the wording field.",
        body,
        schema=_PROPOSAL,
    )
    return result["wording"]
