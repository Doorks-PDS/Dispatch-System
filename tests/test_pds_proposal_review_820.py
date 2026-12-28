"""A second edit can only recover the original scope. No provider requests."""

import json

import pytest

from app.routers import documents


@pytest.mark.parametrize(
    "bad",
    [
        "We are proposing to replace (1x) new closer.",
        "We are proposing to replace the hinge.",
        "We are proposing to replace the left closer.",
        "We are proposing to replace the LCN 4040XP closer.",
    ],
)
def test_unsupported_detail_retries_once_from_original_and_still_needs_review(monkeypatch, bad):
    data = dict(
        doc_type="estimate",
        recommendation_forms=[dict(door_location="Front entry", recommendations="Replace the closer.")],
    )
    draft = documents.generate_description_from_data(data)
    body = draft.split("\n\n")[1]
    calls = []
    answers = iter([bad, body, "YES"])

    def model(system, source):
        calls.append((system, source))
        return next(answers)

    monkeypatch.setattr(documents, "call_openai_text", model)
    assert documents._ai_document_description(data, draft=draft) == draft
    assert len(calls) == 3 and calls[0][1] == calls[1][1] == body
    assert "Do not add any numbers" in calls[0][0] and "Proofread only" in calls[1][0]
    assert json.loads(calls[2][1]) == dict(source=body, edit=body)
    assert all(bad not in payload for _, payload in calls)


@pytest.mark.parametrize(
    "second,audit",
    [
        ("Replace three hinges.", None),
        ("Replace two hinges.", "NO"),
        ("Replace two hinges. Call the office.", None),
        ("Replace two hinges. We tested the door.", None),
        ("Replace two hinges. $300", None),
        ("Install two hinges.", None),
    ],
)
def test_no_further_retry_or_customer_copy_when_either_check_fails(monkeypatch, second, audit):
    data = dict(doc_type="estimate", recommendation_forms=[dict(recommendations="Replace two hinges.")])
    answers = ["Replace (4x) hinges.", second] + ([audit] if audit else [])
    monkeypatch.setattr(documents, "call_openai_text", lambda *_: answers.pop(0))
    assert not documents._ai_document_description(data)
    assert not answers
