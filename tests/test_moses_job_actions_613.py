"""Independent approval, stale-source and retry coverage for PDS job actions."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from threading import RLock
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.services import moses_pds_job_actions_613 as actions


class Calendar:
    def __init__(self, path):
        self.path = path
        self._lock = RLock()
        self.calls = 0
        self.fail = False
        self.path.write_text(json.dumps({"jobs": [{"id": "job-1", "job_number": "1126-76",
            "customer": "Saved Customer", "date": "2026-11-30", "status": "Dispatch",
            "job_notes": "Keep original job note", "office_notes": "Keep original office note",
            "assigned_employee_ids": [], "assigned_lead_id": "", "assignment_tentative": True,
            "email": "never-notify@example.test", "po_number": "CUSTOMER-PO-123"}]}))

    def get_job(self, job_id):
        raise AssertionError("Proposal source lookup must not call the mutating legacy read")

    def update_job(self, job_id, patch):
        self.calls += 1
        rows = json.loads(self.path.read_text())
        row = next(row for row in rows["jobs"] if row["id"] == job_id)
        row.update(deepcopy(patch))
        row["updated_at"] = f"write-{self.calls}"
        self.path.write_text(json.dumps(rows))
        if self.fail:
            raise RuntimeError("Simulated uncertain post-write outcome")
        return deepcopy(row)


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.delenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED", raising=False)
    store = Calendar(tmp_path / "calendar_jobs.json")
    employee_path, user_path = tmp_path / "employees.json", tmp_path / "users.json"
    employee_path.write_text(json.dumps({"items": [
        {"id": "tech-1", "name": "Drew Technician", "role": "tech", "login_user_id": "login-1", "password": "MUST-NOT-EXPOSE", "salary": 999999},
        {"id": "tech-2", "name": "Nick Lead", "role": "lead", "login_user_id": "login-2"},
        {"id": "tech-3", "name": "Inactive Technician", "role": "tech", "login_user_id": "login-3", "active": False},
    ]}))
    user_path.write_text(json.dumps({"items": [
        {"id": "login-1", "name": "Drew Technician", "role": "tech", "active": True},
        {"id": "login-2", "name": "Nick Lead", "role": "lead", "active": True},
        {"id": "login-3", "name": "Inactive Technician", "role": "tech", "active": True},
    ]}))
    request = SimpleNamespace(state=SimpleNamespace(auth_user={"id": "admin-1", "name": "Office Admin"}, auth_role="office_admin"),
        session={"active_platform": "pds"}, app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, calendar_store=store,
            employees_store=SimpleNamespace(path=employee_path), users_store=SimpleNamespace(path=user_path))))
    return request, store, tmp_path


def saved(system):
    return json.loads(system[1].path.read_text())["jobs"][0]


def alter_job(system, changes):
    document = json.loads(system[1].path.read_text())
    document["jobs"][0].update(changes)
    system[1].path.write_text(json.dumps(document))


def test_prepare_and_reject_preserve_job_bytes_and_staff_sources(system):
    request, store, root = system
    before = {name: (root / name).read_bytes() for name in ("calendar_jobs.json", "employees.json", "users.json")}
    result = actions.propose(request, "job-1", {"append_job_note": "New field detail"})
    proposal = result["proposal"]
    assert result["approval_required"] and not result["executed"]
    assert proposal["diff"] == [{"field": "job_notes", "before": "Keep original job note", "after": "Keep original job note\nNew field detail"}]
    assert request.state.moses_job_proposals == [proposal]
    assert store.calls == 0
    receipt = actions.decide(request, proposal["id"], proposal["version"], False)
    assert receipt["state"] == "rejected" and not receipt["executed"] and not receipt["notifications_sent"]
    assert store.calls == 0
    assert before == {name: (root / name).read_bytes() for name in before}


def test_schedule_assignment_and_notes_are_one_reviewed_write(system):
    request, store, _ = system
    result = actions.propose(request, "job-1", {"scheduled_date": "2026-12-02", "scheduled_time": "08:30",
        "assigned_employee_ids": ["tech-1"], "assigned_lead_id": "tech-2", "assignment_tentative": False,
        "append_office_note": "Bring access hardware"})
    proposal = result["proposal"]
    assert proposal["timezone"] == "America/Los_Angeles"
    assert proposal["changes"]["date"] == "2026-12-02" and "status" not in proposal["changes"]
    assert {person["name"] for person in proposal["staff"]} == {"Drew Technician", "Nick Lead"}
    receipt = actions.decide(request, proposal["id"], 1, True)
    job = saved(system)
    assert receipt["executed"] and receipt["notifications_sent"] is False and store.calls == 1
    assert job["date"] == job["scheduled_date"] == "2026-12-02" and job["scheduled_time"] == "08:30"
    assert job["assigned_employee_ids"] == ["tech-1"] and job["assigned_lead_id"] == "tech-2"
    assert job["office_notes"] == "Keep original office note\nBring access hardware"
    assert job["status"] == "Dispatch" and job["po_number"] == "CUSTOMER-PO-123"
    assert job["last_modified_by"] == "admin-1"
    assert job["last_modified_by_name"] == "Office Admin"


def test_duplicate_proposal_and_repeated_approval_do_not_repeat_job_write(system):
    request, store, _ = system
    changes = {"append_job_note": "Approved one time"}
    first = actions.propose(request, "job-1", changes)
    second = actions.propose(request, "job-1", changes)
    assert second["duplicate"] and second["proposal"]["id"] == first["proposal"]["id"]
    assert len(request.state.moses_job_proposals) == 1
    ident = first["proposal"]["id"]
    initial = actions.decide(request, ident, 1, True)
    retry = actions.decide(request, ident, 1, True)
    assert retry["duplicate"] and retry["confirmed_changes"] == initial["confirmed_changes"]
    assert actions.decide(request, ident, 2, True)["duplicate"]
    assert store.calls == 1 and saved(system)["job_notes"].count("Approved one time") == 1
    with pytest.raises(HTTPException) as exc:
        actions.decide(request, ident, 1, False)
    assert exc.value.status_code == 409


def test_parallel_approval_retries_share_single_receipt(system):
    request, store, _ = system
    ident = actions.propose(request, "job-1", {"append_job_note": "Concurrent review"})["proposal"]["id"]
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda _: actions.decide(request, ident, 1, True), range(12)))
    assert all(row["executed"] for row in results)
    assert sum(not row["duplicate"] for row in results) == 1
    assert store.calls == 1


def test_changed_job_requires_fresh_review(system):
    request, store, _ = system
    proposal = actions.propose(request, "job-1", {"append_job_note": "Pending note"})["proposal"]
    alter_job(system, {"office_notes": "An office edit after the proposal"})
    before = store.path.read_bytes()
    with pytest.raises(HTTPException) as exc:
        actions.decide(request, proposal["id"], 1, True)
    assert exc.value.status_code == 409 and store.path.read_bytes() == before and store.calls == 0
    assert actions.get_proposal(request, proposal["id"])["proposal"]["state"] == "stale"


def test_assignment_is_reverified_when_staff_becomes_inactive(system):
    request, store, root = system
    proposal = actions.propose(request, "job-1", {"assigned_employee_ids": ["tech-1"]})["proposal"]
    path = root / "users.json"
    document = json.loads(path.read_text()); document["items"][0]["active"] = False; path.write_text(json.dumps(document))
    with pytest.raises(HTTPException) as exc:
        actions.decide(request, proposal["id"], 1, True)
    assert exc.value.status_code == 409 and store.calls == 0


def test_status_flag_is_required_at_prepare_and_approval_only(system, monkeypatch):
    request, store, _ = system
    with pytest.raises(HTTPException) as exc:
        actions.propose(request, "job-1", {"status": "Quote"})
    assert exc.value.status_code == 503
    monkeypatch.setenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED", "true")
    proposal = actions.propose(request, "job-1", {"status": "Quote"})["proposal"]
    monkeypatch.delenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED")
    assert actions.pending(request)["count"] == 1
    assert actions.get_proposal(request, proposal["id"])["proposal"]["state"] == "pending"
    with pytest.raises(HTTPException) as exc:
        actions.decide(request, proposal["id"], 1, True)
    assert exc.value.status_code == 503 and store.calls == 0
    assert actions.decide(request, proposal["id"], 1, False)["state"] == "rejected"


def test_status_transition_approval_side_effect_is_visible(system, monkeypatch):
    request, _, _ = system
    monkeypatch.setenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED", "true")
    alter_job(system, {"status": "Quote Sent", "estimate_number": "RE00100", "approved": False})
    proposal = actions.propose(request, "job-1", {"status": "Dispatch"})["proposal"]
    assert proposal["side_effects"] and "approved" in proposal["side_effects"][0]


@pytest.mark.parametrize("changes", [
    {"scheduled_date": "tomorrow", "scheduled_time": "08:00"},
    {"scheduled_date": "2026-02-30", "scheduled_time": "08:00"},
    {"scheduled_date": "2026-12-01", "scheduled_time": "8am"},
    {"scheduled_date": "2026-12-01", "scheduled_time": "24:00"},
    {"scheduled_date": "2026-12-01"},
    {"scheduled_date": "2026-03-08", "scheduled_time": "02:30"},
    {"scheduled_date": "2026-11-01", "scheduled_time": "01:30"},
    {"scheduled_date": "2026-12-01", "scheduled_time": "08:00", "timezone": "UTC"},
    {"customer": "Different company"}, {"approved": True}, {"job_notes": "Overwrite all notes"},
    {"completion_forms": []}, {"assigned_employee_ids": ["Drew Technician"]},
    {"assigned_employee_ids": ["tech-1", "tech-1"]},
    {"assigned_employee_ids": ["tech-1"], "assigned_lead_id": "tech-1"},
    {"assigned_employee_ids": ["tech-3"]}, {"assignment_tentative": False},
])
def test_unsupported_or_unverified_changes_cannot_prepare(system, changes):
    request, store, _ = system
    before = store.path.read_bytes()
    with pytest.raises(HTTPException):
        actions.propose(request, "job-1", changes)
    assert store.calls == 0 and store.path.read_bytes() == before


def test_historical_job_cannot_be_rescheduled(system):
    alter_job(system, {"source": "LEGACY_CSV"})
    with pytest.raises(HTTPException) as exc:
        actions.propose(system[0], "job-1", {"scheduled_date": "2026-12-01", "scheduled_time": "08:00"})
    assert exc.value.status_code == 409


def test_staff_search_excludes_credentials_and_inactive_employees(system):
    request, _, root = system
    before = (root / "employees.json").read_bytes()
    result = actions.search_staff(request)
    assert result["matching_count"] == 2 and all(set(row) == {"id", "name", "role"} for row in result["matches"])
    assert "MUST-NOT-EXPOSE" not in json.dumps(result)
    assert actions.search_staff(request, "Drew")["matches"][0]["id"] == "tech-1"
    assert (root / "employees.json").read_bytes() == before


def test_uncertain_saved_update_is_never_replayed(system):
    request, store, _ = system
    ident = actions.propose(request, "job-1", {"append_job_note": "May have saved"})["proposal"]["id"]
    store.fail = True
    with pytest.raises(HTTPException) as exc:
        actions.decide(request, ident, 1, True)
    assert exc.value.status_code == 503 and store.calls == 1
    assert actions.get_proposal(request, ident)["proposal"]["state"] == "needs_review"
    with pytest.raises(HTTPException):
        actions.decide(request, ident, 1, True)
    with pytest.raises(HTTPException):
        actions.propose(request, "job-1", {"append_job_note": "Do not repeat"})
    assert store.calls == 1


def test_interrupted_executing_marker_is_quarantined(system):
    request, store, root = system
    ident = actions.propose(request, "job-1", {"append_job_note": "Prepared"})["proposal"]["id"]
    path = root / "moses_pds" / "job_action_proposals_613.json"
    data = json.loads(path.read_text()); data["items"][0]["state"] = "executing"; path.write_text(json.dumps(data))
    assert actions.pending(request)["proposals"][0]["state"] == "needs_review"
    with pytest.raises(HTTPException):
        actions.decide(request, ident, 1, True)
    assert store.calls == 0


def test_corrupt_approval_history_is_not_replaced(system):
    request, store, root = system
    folder = root / "moses_pds"; folder.mkdir()
    path = folder / "job_action_proposals_613.json"; path.write_bytes(b"invalid existing history")
    with pytest.raises(HTTPException) as exc:
        actions.propose(request, "job-1", {"append_job_note": "A note"})
    assert exc.value.status_code == 503 and store.calls == 0 and path.read_bytes() == b"invalid existing history"


@pytest.mark.parametrize("role,workspace,user", [("tech", "pds", {"id": "tech"}), ("office", "pds", {"id": "office"}), ("office_admin", "sdc", {"id": "admin"}), ("office_admin", "pds", None)])
def test_every_path_checks_active_pds_admin(system, role, workspace, user):
    request, store, _ = system
    proposal = actions.propose(request, "job-1", {"append_job_note": "Pending"})["proposal"]
    request.state.auth_role = role; request.state.auth_user = user; request.session["active_platform"] = workspace
    calls = [lambda: actions.propose(request, "job-1", {"append_job_note": "No"}),
             lambda: actions.pending(request), lambda: actions.get_proposal(request, proposal["id"]),
             lambda: actions.decide(request, proposal["id"], 1, True), lambda: actions.search_staff(request)]
    for call in calls:
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == (401 if user is None else 403)
    assert store.calls == 0


def test_exact_version_required_and_rejection_retry_is_idempotent(system):
    request, store, _ = system
    ident = actions.propose(request, "job-1", {"append_job_note": "Pending"})["proposal"]["id"]
    for version in (True, "1", 0, 4):
        with pytest.raises(HTTPException):
            actions.decide(request, ident, version, True)
    receipt = actions.decide(request, ident, 1, False)
    assert actions.decide(request, ident, 1, False)["duplicate"]
    assert receipt["state"] == "rejected" and store.calls == 0


def test_real_calendar_store_preserves_number_and_status_history(system, monkeypatch):
    request, _, root = system
    from app.services.calendar_store import CalendarStore
    monkeypatch.setenv("DOORKS_DATA_DIR", str(root))
    monkeypatch.setenv("DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED", "true")
    real = CalendarStore(root)
    request.app.state.calendar_store = real
    before = real.path.read_bytes()
    proposal = actions.propose(request, "job-1", {"status": "Quote", "append_job_note": "Office review"})["proposal"]
    assert real.path.read_bytes() == before
    result = actions.decide(request, proposal["id"], 1, True)
    job = next(row for row in json.loads(real.path.read_text())["jobs"] if row["id"] == "job-1")
    assert result["executed"] and job["status"] == "Quote"
    assert job["status_history"][-1]["from"] == "Dispatch" and job["status_history"][-1]["to"] == "Quote"
    assert job["job_number"] == "1126-76" and job["po_number"] == "CUSTOMER-PO-123"


@pytest.mark.parametrize("number", ["1126-76", None])
def test_legacy_dispatch_edits_refresh_only_existing_numbered_log_entries(system, monkeypatch, number):
    from app.services.calendar_store import CalendarStore

    _, store, root = system
    monkeypatch.setenv("DOORKS_DATA_DIR", str(root))
    source = json.loads(store.path.read_text())
    job = source["jobs"][0]
    assert "kind" not in job
    job["pds_register"] = True
    if number is None:
        job.pop("job_number")
    store.path.write_text(json.dumps(source))

    real = CalendarStore(root)
    real.update_job("job-1", {"job_notes": "Updated scope"})
    saved = json.loads(real.path.read_text())
    assert saved["jobs"][0]["job_notes"] == "Updated scope"
    assert saved["jobs"][0].get("job_number") == number
    if number is None:
        assert not saved["job_log"]
    else:
        assert list(saved["job_log"]) == [number]
        assert saved["job_log"][number]["job_id"] == "job-1"
        assert saved["job_log"][number]["description"] == "Updated scope"
