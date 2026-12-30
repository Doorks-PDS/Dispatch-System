"""Mixed mail must preserve office instructions without posting a duplicate."""
import json

import pytest
from app.services import mail_finance
from test_mail_volume_805 import MOSES, ATLAS, inbox, req, BILL, FUEL
from test_mail_finance_776 import ctx


@pytest.mark.parametrize("recipient", [MOSES, ATLAS])
@pytest.mark.parametrize("kind", ["Supplier invoice", "Fuel receipt"])
def test_standalone_hold_survives_forwarding(req, inbox, recipient, kind):
    sample = BILL.replace("PO # PO-201", "") if kind == "Supplier invoice" else FUEL
    for phrase in ("Hold", "HOLD.", "On hold until next week", "Don’t enter this",
                   "Ignore this invoice", "Please disregard", "This is personal", "I already entered it",
                   "Don't post", "Please do not upload", "Void", "Stop payment", "Needs review"):
        for place in ("cover", "original", "subject"):
            note = phrase if place == "cover" else ""
            text = sample + ("\n" + phrase if place == "original" else "")
            subject = "Fwd: " + kind + (" - " + phrase if place == "subject" else "")
            body = note + "\n---------- Forwarded message ----------\nFrom: Service <service@vendor.test>\nSubject: "+kind+"\n\n"+text
            result = inbox(recipient, subject, body, replay=True)
            assert not result.get("fields", result).get("auto_filing"), (phrase, place, recipient,kind)
            assert result["state"] == "Review"
    for business in ("pds", "sdc"):
        for name in ("expenses", "bills", "payments"):
            path = mail_finance.record_store(req, business, name)[1]
            assert not path.exists() or not json.loads(path.read_text())


def test_packing_slip_from_authenticated_office_is_read_only_evidence(req):
    from io import BytesIO
    from uuid import uuid4
    from reportlab.pdfgen.canvas import Canvas
    from app.routers import pds_moses_center as center, pds_purchase_orders as orders
    from app.services import moses_mail_actions, pds_ticket_mail
    req.session["active_platform"]="pds"
    job = req.app.state.calendar_store.create_job(dict(customer="Sample Site", address="18 Test Street",
              status="Parts on Order", date="2026-12-11"))
    order=dict(id="approved",po_number="PO-76200",status="Ordered",vendor="Sample Parts",job_id=job["id"])
    path=orders._paths(req)[0]
    orders._write(path,[order])
    before=path.read_bytes()
    def slip(*lines):
        original=BytesIO()
        pdf=Canvas(original,invariant=True)
        for i,line in enumerate(lines):
            pdf.drawString(45,760-24*i,line)
        pdf.save()
        return ("Packing slip.pdf",original.getvalue())
    original=slip("Packing slip #1742", "Vendor: Sample Parts", "PO-76200", "Quantity shipped: 2")
    def send(message="Attached.",files=(original,),trust="office"):
        source=str(uuid4())
        ident=center.store(req,center.Input(sender="Office <desk@office.test>",subject="Fwd: Packing slip",
               body=message),source,files,auto_route=True,mail={"mail_trust":trust})
        for _ in range(2):
            moses_mail_actions.process(req,source)
        with center.database(req) as db:
            return json.loads(db.execute("SELECT data FROM cases WHERE id=?",(ident,)).fetchone()[0])
    good=send()
    assert good.get("packing_source")=="approved",good
    assert good["state"]=="Approved" and good["lane"]=="Parts & shipping" and not good.get("auto_filing")
    assert good["order_id"]=="approved" and good["auto_notice"] and good["packing_file"]==good["files"][0]["id"]
    assert pds_ticket_mail.Sources(req).links(good)=={job["id"]:"Packing slip"}
    assert len([r for r in good["history"] if r.get("actor")=="Moses"])==1
    for kwargs in [dict(message=note) for note in ("Hold", "PO-76201", "Vendor: Other", "Disregard",
             "Is this right?", "PO-76200 and 76212", "Partial shipment", "Do not file")]+[
              dict(trust=""),dict(trust="vendor:other"),dict(files=(original,original)),
              dict(files=(slip("Packing slip", "Vendor: Wrong", "PO-76200"),)),
              dict(files=(slip("Packing slip", "PO-76200"),))]:
        row=send(**kwargs)
        assert not row.get("packing_source") and not pds_ticket_mail.Sources(req).links(row)
    assert path.read_bytes()==before
    for name in ("expenses", "bills", "payments"):
        register=mail_finance.record_store(req,"pds",name)[1]
        assert not register.exists() or not json.loads(register.read_text())
    orders._write(path,[dict(order,job_id="moved")])
    assert not pds_ticket_mail.Sources(req).links(good)


@pytest.mark.parametrize("recipient", [MOSES, ATLAS])
def test_door_hardware_product_is_not_a_hold_instruction(inbox, recipient):
    example=BILL.replace("PO # PO-201", "Item: Hold-open arm kit")
    invoice=inbox(recipient,"Supplier invoice",example,replay=True)
    assert invoice.get("fields",invoice)["auto_filing"]["collection"]=="bills"
