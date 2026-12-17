import pytest
from app.services.moses_office_documents import spoken_labor


@pytest.mark.parametrize(("spoken", "hours"), [
    ("We spent an hour and a half on the entrance.", 1.5),
    ("Two and a half hours of crew labor.", 2.5),
    ("1 hour and 45 minutes", 1.75),
    ("45 minutes", .75),
    ("Change it to two hours", 2),
    ("an hour and fifteen minutes", 1.25),
    ("Change labor hours to 2", 2),
    ("Half an hour", .5),
    ("Net 30, two hinges", None),
])
def test_one_explicit_duration(spoken, hours):
    assert spoken_labor(spoken) == (hours, False)


@pytest.mark.parametrize("spoken", ["one to two hours", "2–3 hours", "one hour Monday and two hours Tuesday"])
def test_uncertain_total_needs_clarification(spoken):
    assert spoken_labor(spoken) == (None, True)


@pytest.mark.parametrize("role", ["office", "lead", "hybrid", "tech"])
def test_review_in_native_editor_preserves_dictated_invoice_details(role):
    from types import SimpleNamespace
    from app.services.moses_office_documents import advance
    req = SimpleNamespace(state=SimpleNamespace(auth_role=role))
    job = {"id":"sample", "job_number":"1226-24", "status":"Complete"}
    task = {"kind":"invoice", "fields":{}}
    command = "Prepare this invoice with crew labor for one hour and a half, net 30"
    if role != "office":
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as denied:
            advance(req, task, command, job, False)
        assert denied.value.status_code == 403
        assert task == {"kind":"invoice", "fields":{}}
        return
    reply = advance(req, task, command, job, False)
    assert "1226-24" in reply and task["invoice_editor"]=="sample"
    assert task["fields"] == {"labor_hours":1.5, "labor_type":"crew", "terms":"net 30"}
