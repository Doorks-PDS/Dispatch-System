"""Simulate the provider using invented reports only. No live service or key."""

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.routers import documents
from app.services import center_checks
from app.services.pds_wording_provider import trace_probe


def response(answer, **other):
    payload = dict(output=[dict(content=[dict(type="output_text", text=json.dumps(answer))])], **other)
    return httpx.Response(200, request=httpx.Request("POST", "https://example.test"), json=payload)


def test_probe_uses_moses_and_validates_both_edits(monkeypatch, tmp_path, caplog):
    sent = []
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setenv("DOORKS_WORDING_CHECK", str(uuid4()))
    monkeypatch.setenv("DOORKS_MOSES_MODEL", "configured-pds-model")
    monkeypatch.setenv("ATLAS_MODEL", "unrelated")

    def reply(_, json, **kwargs):
        assert json["model"] == "configured-pds-model" and json["store"] is False
        spec = json["text"]["format"]
        assert spec["type"] == "json_schema" and spec["strict"]
        schema = spec["schema"]
        assert not schema["additionalProperties"] and schema["required"] == list(schema["properties"])
        sent.append(spec["name"])
        if spec["name"] == "invoice_edit":
            item = schema["properties"]["paragraphs"]["items"]
            assert item["properties"]["opening"]["enum"] == ["V1.O1", "V2.O1"]
            return response(
                dict(
                    paragraphs=[
                        dict(opening="V1.O1", work="Inspected the closer and found it was leaking oil."),
                        dict(opening="V2.O1", work="Replaced the closer and adjusted the sweep speed."),
                    ]
                )
            )
        if spec["name"] == "proposal_edit":
            return response(dict(wording="We are proposing to replace the closer."))
        return response(dict(supported=True, complete=True))

    monkeypatch.setattr(httpx, "post", reply)
    with caplog.at_level("INFO", logger="uvicorn.error"):
        center_checks.verify_wording(SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    assert sent == ["invoice_edit", "invoice_audit", "proposal_edit", "scope_audit"]
    assert "closer" not in caplog.text and "offline-test" not in caplog.text
    assert '"invoice_ai": true' in caplog.text and '"estimate_ai": true' in caplog.text


@pytest.mark.parametrize("problem", ["wrong_scope", "failed_audit", "truncated", "throttled"])
def test_bad_proposal_never_reaches_documents(monkeypatch, problem):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")

    def reply(url, json, **kwargs):
        if problem == "throttled":
            return httpx.Response(429, request=httpx.Request("POST", url), text="private data")
        if problem == "truncated":
            return response(dict(wording="Replace the closer."), status="incomplete")
        if json["text"]["format"]["name"] == "scope_audit":
            return response(dict(supported=True, complete="true"))
        return response(
            dict(wording="Replace the hinge." if problem == "wrong_scope" else "Replace the closer.")
        )

    monkeypatch.setattr(httpx, "post", reply)
    req = SimpleNamespace(
        session={"active_platform": "pds"},
        state=SimpleNamespace(auth_role="office_admin"),
        app=SimpleNamespace(state=SimpleNamespace(require_key=lambda *_: "office_admin")),
    )
    data = dict(
        doc_type="estimate",
        completion_forms=[dict(recommendations="Replace the closer.", ready_to_quote=True)],
    )
    with trace_probe() as summary:
        result = documents.auto_description(data, req, None)
    assert not result["ai_used"] and "replace the closer." in result["description"].lower()
    assert (
        summary[-1]
        == dict(
            wrong_scope="details_changed",
            failed_audit="audit_rejected",
            truncated="incomplete",
            throttled="http_429",
        )[problem]
    )
    assert "private" not in str(summary)
