"""Combine crew paperwork while keeping independent openings, visits and user edits distinct."""
from copy import deepcopy
from types import SimpleNamespace

from app.services.pds_document_brief import prepare
from app.services.pds_invoice_description import invoice_description
from test_pds_document_brief_655 import ctx


def report(who, location, notes, **extra):
    return {"technician_name":who,"form_date":"2026-11-12","door_type":"Automatic Door",
            "door_location":location,"tech_notes":notes,"form_kind":"completion",
            "time_in":"08:30","time_out":"10:30",**extra}


def test_two_names_for_one_opening_and_one_crew_charge(ctx):
    a = report("Technician A","Auto Door by Bar","Adjusted the rollers and realigned the breakout panel.",visit_id="primary")
    b = report("Technician B","Slider by the Bar","Adjusted rollers. Tested opening and closing.")
    job = {"completion_forms":[a,b],"status":"Complete"}
    before = deepcopy(job)
    text, _ = invoice_description(job)
    assert text.splitlines()[0] == "Invoice Includes - Bar Automatic Door Repairs"
    assert text.lower().count("adjusted") == 1 and "breakout panel" in text and "opening and closing" in text
    assert "\nDescription\n" not in text and "Trip " not in text
    result = prepare(ctx,job)
    assert [(v["hours"],v["crew"]) for v in result["labor"]] == [(2,True)]
    assert len(result["labor_reports"][0]) == 2 and job == before
    selected = prepare(ctx,job,SimpleNamespace(id="",index=1,identity=["2026-11-12","Technician B","Slider by the Bar"]))
    assert len(selected["forms"]) == 1 and selected["labor"] == result["labor"]


def test_separate_visits_and_separate_openings(ctx):
    a = report("Tech A","North entry","Traced a broken wire at the photo eye.",visit_id="am")
    b = report("Tech A","South entry","Reconnected the photo eye.",visit_id="pm",time_in="13:00",time_out="14:00")
    c = report("Tech B","South entry","Tested closing and latching.",form_date="11/13/2026")
    job = {"completion_forms":[c,b,a]}
    text, _ = invoice_description(job)
    assert text.count("Invoice Includes -") == 1 and text.count("Trip ") == 3
    assert text.index("Trip 1 · 2026-11-12 · North entry Automatic Door") < text.index("Trip 2 · 2026-11-12 · South entry Automatic Door") < text.index("Trip 3 · 2026-11-13")
    assert [v["hours"] for v in prepare(ctx,job)["labor"]] == [2,1,2]
    a["door_location"]=b["door_location"]="Bar"
    a["door_id"]="A"; b["door_id"]="B"
    text,_=invoice_description({"completion_forms":[a,b]})
    assert "Bar Automatic Door A" in text and "Bar Automatic Door B" in text


def test_disjoint_legacy_visits_and_conflicting_times(ctx):
    early=report("Tech A","Lobby","Cleaned the track.")
    late=report("Tech B","Lobby","Replaced the roller.",time_in="14:00",time_out="15:00")
    billed=prepare(ctx,{"completion_forms":[late,early]})
    assert [(r["crew"],r["hours"]) for r in billed["labor"]] == [(False,2),(False,1)]
    late.update(time_in="08:30", time_out="10:30", time_onsite_hours=1.5)
    billed=prepare(ctx,{"completion_forms":[early,late]})
    assert [(r["crew"],r["hours"]) for r in billed["labor"]] == [(True,2)]
    assert any("reported hours differ" in warning for warning in billed["warnings"])


def test_crew_stock_duplicates_use_visit_and_opening():
    # Same catalog record, same visit, two technicians. A real second opening or return adds a unit.
    from tempfile import TemporaryDirectory
    from pathlib import Path
    import json
    from types import SimpleNamespace
    from app.services.pds_document_brief import prepare

    def report(key, tech, location, **values):
        return dict(dict(id=key, technician_name=tech, door_location=location, door_type="Automatic Doors",
                         form_kind="completion", form_date="12/04/2026", time_in="09:00", time_out="11:00",
                         parts_used="Van stock used: 1 × Axle Sensor [sensor]"), **values)

    with TemporaryDirectory() as directory:
        path = Path(directory)
        (path/"parts_catalog.json").write_text(json.dumps({"items":[dict(id="sensor",part_number="AXLE",description="Axle sensor",price=125)]}))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=path)))
        a=report("a","Tech A","Auto Door by Bar",door_id="one")
        b=report("b","Tech B","Slider by the Bar",time_in="09:05")
        def draft(*forms,selection=None):
            return prepare(request,dict(completion_forms=list(forms)),selection)
        for result in (draft(a,b), draft(a,b,selection=SimpleNamespace(id="a"))):
            assert result["parts"][0]["quantity"]==1
            assert [r["quantity"] for r in result["part_reports"]["sensor"]]==[1,1]
            assert result["warnings"]
        assert draft(a,dict(b,door_location="Lobby"))["parts"][0]["quantity"]==2
        assert draft(a,dict(b,door_id="two"))["parts"][0]["quantity"]==2
        assert draft(a,dict(b,time_in="15:00",time_out="16:00"))["parts"][0]["quantity"]==2
        assert draft(a,dict(b,parts_used="Van stock used: 2 × Axle Sensor [sensor]"))["parts"][0]["quantity"]==2
        legacy=dict(b,id="")
        chosen=SimpleNamespace(id="",index=0,identity=["12/04/2026","Tech B","Slider by the Bar"])
        assert draft(legacy,selection=chosen)["parts"][0]["quantity"]==1
