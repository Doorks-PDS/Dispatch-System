"""Calendar, attached evidence and business references use office-only financial views."""
import asyncio
import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from app.routers import calendar, data, document_vault as vault
from app.services import pds_document_brief, pds_field_parts, pds_job_pages
from app.services.pds_job_visibility import visible_job
from test_pds_conversation_615 import ctx
from test_pds_job_pages_651 import listing


def sign_in(request, role):
    request.state.auth_role = "lead" if role == "hybrid" else role
    request.state.auth_user["role"] = role


def denied(fn, *args, **kwargs):
    with pytest.raises(HTTPException) as error:
        fn(*args, **kwargs)
    assert error.value.status_code == 403


def completion(store, job_id):
    return store.add_completion_form(job_id, {
        "date":"2026-11-30", "technician_name":"Test Technician", "door_type":"Other",
        "time_in":"08:00", "time_out":"09:30", "tech_notes":"Installed stops $987.65",
        "parts_used":"2x DS-22", "additional_recommendations":"Inspect hinges. Cost: 987.65",
    })


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_history_calendar_brief_and_saved_forms_are_unpriced(ctx, tmp_path, role, monkeypatch):
    request, job = ctx
    store, archive = listing(request, tmp_path)
    form = completion(store, job["id"])
    store.update_job(job["id"], {"description":"Fit door stops. Price: 987.65",
                                 "office_notes":"Order hinges\nTax 987.65"})
    archive.records = [dict(id="old", source="LEGACY", job_number="OLD-5", date="2024-01-04",
                            customer="Warehouse", work_performed="Reset operator, $987.65",
                            quoteTotal=987.65, InvoiceAmount=987.65,
                            qb_documents=[dict(number="INV-2", amount=987.65, tax=987.65)],
                            line_items=[dict(description="Roller", qty=2, unitCost=987.65, Price=987.65)])]
    office = pds_job_pages.history_page(request, "", 1)
    assert "987.65" in str(office)
    sign_in(request, role)
    views = [
        calendar.get_job(request, job["id"]), calendar.list_jobs(request),
        calendar.quick_read(request, job["id"]), data.archived_ticket(request, "old", True),
        data.archived_ticket(request, "old"), data.job_pages(request),
        data.job_board(request, "Scheduled"),
    ]
    assert all("987.65" not in str(view) for view in views)
    assert views[0]["job"]["completion_forms"][0]["tech_notes"] == "Installed stops"
    assert views[0]["job"]["completion_forms"][0]["time_onsite_hours"] == 1.5
    assert views[4]["job"]["line_items"] == [dict(description="Roller", qty=2)]
    assert views[4]["job"]["qb_documents"] == [dict(number="INV-2")]
    brief = calendar.document_brief(request, job["id"], calendar.BriefRequest())
    assert brief["parts"][0]["quantity"] == 2 and brief["parts"][0]["Item"] == "DS-22"
    assert "Price" not in brief["parts"][0] and "987.65" not in str(brief)
    def answer(record, *args):
        assert "Price" not in record["parts"][0] and "987.65" not in str(record)
        return "Installed stops, cost: 987.65"
    monkeypatch.setattr(pds_document_brief, "answer", answer)
    assert calendar.document_brief(request, job["id"], calendar.BriefRequest(question="Parts?"))["answer"] == "Installed stops"
    saved = calendar.update_completion(request, job["id"], form["id"],
                                        calendar.CompletionUpdate(tech_notes="Adjusted hinge. Cost: 987.65"))
    assert saved["form"]["tech_notes"] == "Adjusted hinge."
    sign_in(request, "office")
    assert "987.65" in str(data.job_pages(request))
    assert "987.65" in str(calendar.get_job(request, job["id"])["job"]["completion_forms"])
    assert calendar.document_brief(request, job["id"], calendar.BriefRequest())["parts"][0]["Price"] == 12.0
    assert archive.records[0]["quoteTotal"] == 987.65


@pytest.mark.parametrize("owner", ["ticket", "completion"])
def test_direct_download_requires_recorded_nonfinancial_media(ctx, owner):
    request, job = ctx
    store = request.app.state.calendar_store
    form = completion(store, job["id"])
    image = b"\xff\xd8\xff\xe0" + b"sample"
    uploads = [("door.jpg", image), ("invoice-55.jpg", image), ("PO-778.jpg", image),
               ("note.pdf", b"%PDF"), ("renamed.jpg", b"%PDF-1.4"), ("cost $908.png", image)]
    if owner == "ticket":
        files = store.add_job_attachments(job["id"], uploads)
        load = lambda name: calendar.get_job_attachment(request, job["id"], name, inline=True)
    else:
        files = store.add_completion_attachments(job["id"], form["id"], uploads)
        load = lambda name: calendar.get_completion_attachment(request, job["id"], form["id"], name, inline=True)
    Path(files[0]["path"]).with_name("unrecorded.jpg").write_bytes(image)
    sign_in(request, "hybrid")
    assert Path(load("door.jpg").path).read_bytes() == image
    for filename, _ in uploads[1:]:
        denied(load, filename)
    denied(load, "unrecorded.jpg")
    for result in (calendar.get_job(request, job["id"]), calendar.quick_read(request, job["id"]),
                   calendar.document_brief(request, job["id"], calendar.BriefRequest())):
        assert "door.jpg" in str(result) and all(name not in str(result) for name, _ in uploads[1:] if name != "renamed.jpg")
    sign_in(request, "office_admin")
    assert Path(load("note.pdf").path).read_bytes() == b"%PDF"
    assert "no-store" in load("PO-778.jpg").headers["Cache-Control"]
    assert len(files) == len(uploads)


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_external_proof_for_review_without_priced_original_or_preview(ctx, role):
    request, job = ctx
    sign_in(request, role)
    original = b"%PDF-1.4 987.65"
    def upload(kind="estimate", fields=""):
        return asyncio.run(vault.create("pds", request, document_type=kind,
            notes="Total 987.65", vendor="Example Supply", document_number="EST-234", document_date="2026-11-30",
            po_number="", job_number=job["job_number"], extracted_json=fields, library_scope="business",
            file=UploadFile(filename="estimate-987.65.pdf", file=BytesIO(original))))["item"]
    reference = upload()
    assert reference["restricted"] and reference["document_number"] == "EST-234"
    assert "987.65" not in str(reference) and "attachment" not in reference and "extracted" not in reference
    assert vault.listing("pds", request, library_scope="business")["items"] == [reference]
    denied(vault.download, "pds", reference["id"], request, True)
    denied(vault.invoice_preview, reference["id"], job["id"], request)
    denied(vault.preview_text, "pds", request, vault.TextPreview(document_type="invoice", text="Total: 987.65"))
    denied(asyncio.run, vault.preview_file("pds", request, "estimate", UploadFile(filename="e.pdf", file=BytesIO(original))))
    denied(upload, "purchase_order")
    denied(upload, "invoice", '{"total":987.65}')
    sign_in(request, "office")
    rows = vault.listing("pds", request, library_scope="business")["items"]
    assert len(rows) == 1 and rows[0]["review_status"] == "Awaiting office review"
    assert rows[0]["notes"] == "Total 987.65"
    assert Path(vault.download("pds", reference["id"], request).path).read_bytes() == original


def test_catalog_and_legacy_fields_use_account_role_even_if_effective_role_is_office(ctx, tmp_path):
    request, _ = ctx
    sign_in(request, "hybrid")
    request.state.auth_role = "office"
    (tmp_path/"parts_catalog.json").write_text(json.dumps({"items":[
        dict(id="p",part_number="DS-22",description="Door stop $987.65",price=987.65,unit_cost=987.65)]}))
    result = pds_field_parts.suggestions(request, "2x DS-22 $987.65", "used")
    assert "987.65" not in str(result)
    assert result["groups"][0]["options"][0]["description"] == "Door stop"
    assert result["groups"][0]["quantity"] == 2
    record = dict(quantity="2.00", hours=1.25, salesTax=987.65, unitPrice=987.65, line_total=987.65,
                  attachments=[dict(filename="scan.jpg", document_type="estimate"),
                               dict(filename="photo.jpg", unit_cost=987.65)])
    assert visible_job(request, record) == dict(quantity="2.00", hours=1.25, attachments=[])
    sign_in(request,"office")
    assert visible_job(request, record) == record
    assert pds_field_parts.suggestions(request, "2x DS-22", "used")["groups"][0]["options"][0]["price"] == 987.65


def test_field_edits_keep_hidden_originals_and_cannot_replace_attachment_metadata(ctx):
    request, job = ctx
    store = request.app.state.calendar_store
    form = completion(store, job["id"])
    store.add_completion_attachments(job["id"], form["id"], [("estimate.pdf", b"%PDF"),
                                                        ("proof.jpg", b"\xff\xd8\xffsample")])
    completion(store, job["id"])
    store.update_job(job["id"], {"office_notes":"Check order $987.65"})
    sign_in(request, "lead")
    view = calendar.get_job(request, job["id"])["job"]
    keep = view["completion_forms"][0]
    assert keep["tech_notes"] == "Installed stops"
    assert [a["filename"] for a in keep["attachments"]] == ["proof.jpg"]
    keep["attachments"][0]["filename"] = "wrong.jpg"
    update = calendar.JobUpdate(office_notes=view["office_notes"], completion_forms=[keep])
    result = calendar.update_job(request, job["id"], update)["job"]
    assert len(result["completion_forms"]) == 1 and "987.65" not in str(result)
    assert "wrong.jpg" not in str(result)
    with pytest.raises(HTTPException, match="restricted documents"):
        calendar.update_job(request, job["id"], calendar.JobUpdate(completion_forms=[]))
    calendar.update_completion(request, job["id"], form["id"],
                               calendar.CompletionUpdate(tech_notes=keep["tech_notes"], time_out="10:00"))
    current = store.get_job(job["id"])
    assert current["office_notes"] == "Check order $987.65"
    saved = current["completion_forms"][0]
    assert saved["time_out"] == "10:00" and saved["tech_notes"] == "Installed stops $987.65"
    assert [a["filename"] for a in saved["attachments"]] == ["estimate.pdf", "proof.jpg"]


def test_personal_tasks_include_job_details_without_prices_and_office_queue_stays_private(ctx):
    from datetime import date
    from uuid import uuid4
    from app.routers import pds_calendar_tasks as tasks, pds_calendar_queue as queue
    request, job = ctx
    key = uuid4()
    task = tasks.TaskEdit(id=key, date=date(2026,11,30), employee_id="d", job_number=job["job_number"],
                          title="Collect 2 stops $987.65", notes="Warehouse. Unit cost: 987.65")
    saved = tasks.save(task, request)
    assert "987.65" in str(saved)
    request.state.auth_user = dict(id="u-d", name="Drew Hill", role="hybrid")
    denied(queue.queue_items, request)
    request.state.auth_role = "lead"
    field = tasks.listing(request)["items"][0]
    assert field["title"] == "Collect 2 stops" and field["notes"] == "Warehouse."
    done = tasks.complete(key, field["revision"], request)
    assert done["done"] and "987.65" not in str(done)
    assert tasks.read(tasks.path_for(request))[str(key)]["notes"] == "Warehouse. Unit cost: 987.65"


def test_assigned_staff_can_attach_pickup_proof_but_only_office_opens_the_original(ctx):
    from uuid import uuid4
    from app.routers import pds_calendar_tasks as tasks, pds_task_pickups as pickups
    request, job = ctx
    key = uuid4()
    task = dict(id=str(key), date="2026-11-30", employee_id="d", job_number=job["job_number"],
                po_id="po", title="Collect 2 stops $987.65", done=False, revision=1)
    path = tasks.path_for(request)
    path.write_text(json.dumps({str(key):task}))
    request.state.auth_user = dict(id="u-d", name="Drew Hill", role="tech")
    request.state.auth_role = "tech"
    proof = b"%PDF-1.4 Total $987.65"
    result = asyncio.run(pickups.attach(key, request, UploadFile(filename="invoice-987.65.pdf", file=BytesIO(proof))))
    assert result["slips"] == [{"date":"2026-11-30", "restricted":True}]
    assert "987.65" not in str(result)
    assert result == tasks.listing(request)["items"][0]
    stored = tasks.read(path)[str(key)]["slips"][0]
    denied(pickups.download, key, stored["id"], request)
    sign_in(request, "office")
    assert Path(pickups.download(key, stored["id"], request).path).read_bytes() == proof


@pytest.mark.parametrize("field", ["quote_assigned_to", "invoice_assigned_to"])
def test_calendar_owner_changes_require_active_office_but_legacy_names_do_not_block_scheduling(ctx, field):
    request, job = ctx
    store = request.app.state.calendar_store
    store.update_job(job["id"], {field:"Former Estimator"})
    sign_in(request, "lead")
    day = "2026-12-03"
    moved = calendar.update_job(request, job["id"], calendar.JobUpdate(date=day, **{field:"Former Estimator"}))["job"]
    assert moved["date"] == day and moved[field] == "Former Estimator"
    denied(calendar.update_job, request, job["id"], calendar.JobUpdate(**{field:"Jason Office"}))
    denied(calendar.update_job, request, job["id"], calendar.JobUpdate(**{field:""}))
    intake = dict(kind="dispatch", date=day, customer="Test")
    denied(calendar.create_job, request, calendar.JobCreate(**intake, **{field:"Jason Office"}))
    sign_in(request, "office")
    for target in ("Drew Hill", "d", "Unknown employee"):
        with pytest.raises(HTTPException) as update:
            calendar.update_job(request, job["id"], calendar.JobUpdate(**{field:target}))
        assert update.value.status_code == 422
        with pytest.raises(HTTPException) as create:
            calendar.create_job(request, calendar.JobCreate(**intake, **{field:target}))
        assert create.value.status_code == 422
    assert store.get_job(job["id"])[field] == "Former Estimator"
    assert calendar.update_job(request, job["id"], calendar.JobUpdate(**{field:"Jason Office"}))["job"][field] == "Jason Office"
    assert calendar.create_job(request, calendar.JobCreate(**intake, **{field:"j"}))["job"][field] == "j"


def test_legacy_serialized_job_items_keep_scope_and_quantities_only(ctx):
    request, _ = ctx
    sign_in(request, "tech")
    source = dict(raw={"Invoice":"987"}, line_items=json.dumps([
        dict(Description="Install closer $987", Qty="2.00", unitCost=987, TAX=987, EXTENDEDAMOUNT=987),
        dict(Description="Fit stop", qty=1, code="DS-22 $987", amount=987)]),
        details='{"tax":987}', shipping=987, trip=987, labor=987, parts_order='{"qty":2,"price":987}')
    result = visible_job(request, source)
    assert "987" not in str(result)
    assert json.loads(result["line_items"]) == [
        {"Description":"Install closer", "Qty":"2.00"}, {"Description":"Fit stop", "qty":1, "code":"DS-22"}]
    assert json.loads(result["parts_order"]) == {"qty":2}
    assert visible_job(request, {"line_items":'[{"unit_price":987'}) == {"line_items":""}
