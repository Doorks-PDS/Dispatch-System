"""Standalone PO browsing and sales inquiries forwarded to the PDS office."""
import pytest
from app.routers.pds_moses_center import classify, Input
from app.services.pds_po_estimate_parts import approved_parts
from test_pds_po_estimate_parts_718 import JOB, DOC, PART


def test_standalone_all_estimates_does_not_approve_or_expose_selling_prices():
    approvals = {"estimate:RE001": {"approved": False}}
    docs = [DOC, dict(DOC, number="RE002", job_id="", job_number="", customer="Inquiry",
                      reference="Front gate", address="42 Example Drive"),
            dict(DOC, number="RE003", platform="sdc"), dict(DOC, number="RE004", deleted=True),
            dict(DOC, number="RE005", job_id="missing", job_number="0"),
            dict(DOC, number="RE006", items=[dict(kind="labor", code="labor")]),
            dict(DOC, number="RE007", _read_only_pdf_fallback=True),
            dict(DOC, number="RE008"), dict(DOC, number="RE008")]
    def search(job):
        return approved_parts(job, [JOB], docs, approvals, [PART],
                              include_sales=True, all_jobs=True, browse=True)
    results = {x["number"]: x for x in search(None)}
    assert sorted(results) == ["RE001","RE002","RE005","RE006","RE007","RE008"]
    assert results["RE001"]["approved"] is False
    assert results["RE002"]["reference"] == "Front gate"
    assert results["RE002"]["address"] == "42 Example Drive"
    for number in ("RE001","RE002"):
        line, = results[number]["lines"]
        assert (line["part_id"],line["quantity"],line["supplier_rate"]) == ("lock","3","24.50")
        assert "rate" not in line and "price" not in line
    for number in ("RE005","RE006","RE007","RE008"):
        assert results[number]["blocked"] and not results[number]["lines"]
    assert not {"RE001", "RE002"} & {x["number"] for x in search(JOB)}
    assert approvals == {"estimate:RE001": {"approved": False}}


@pytest.mark.parametrize("phrase,new", [
    ("Could you give us a ballpark on a new storefront door?",True),
    ("Can we get a bid to replace the exit device?",True),
    ("Need pricing to replace two locks.",True),
    ("Can I get a price on changing out the closer?",True),
    ("Can you send someone out to give me an estimate?",True),
    ("Do not send a tech. Could you send an estimate?",True),
    ("Please quote the attached.",True),
    ("Could you provide a proposal for the entrance?",True),
    ("I already received your estimate. Don't send another one.",False),
    ("Is there any update on our estimate?",False),
    ("Please send an updated price for estimate RE00987.",False),
    ("Do not send an estimate for the storefront.",False),
    ("Our estimate is not approved.",False),
    ("Could you give me a price on an ad?",False),
])
def test_forwarded_inquiries(phrase, new):
    message=Input(sender="Office <qa@office.test>",subject="Fwd: Request",
        body=("FYI\n---------- Forwarded message ----------\nFrom: Client <request@client.test>\n"
              "Subject: Request\n\n"+phrase+"\nJob site: 12 Example Way, Example City, CA 92011"))
    result=classify(message,"")
    assert (result["kind"]=="Estimate request") is new, result["kind"]
