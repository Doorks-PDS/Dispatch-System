"""Route source documents, reopen prepared work, and file the same field facts through chat."""
from email.message import EmailMessage
from io import BytesIO
import json
import shutil
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw, ImageFont
from app.routers import pds_moses_center as center
from app.services.pds_field_narrative import return_labor
from test_moses_center_741 import decide
from test_moses_daily_work_760 import say
from test_pds_conversation_615 import Conversation, ctx
from test_pds_billing_board_725 import invoice


def test_proposal_is_ready_on_route_and_chat_reads_same_draft(ctx):
    req,_=ctx
    row=center.Input(subject="FW: Quote request",sender="office@example.test",
        body="From: Example Manager <manager@example.test>\nCustomer: Example Shops\nJobsite: 42 Example Way\nRequested work: Replace the rear fire exit brush sweep.")
    ident=center.store(req,row,"quote-source",auto_route=True)
    rows=center.index(req)['items']
    assert not rows[0].get('prepared_estimate')
    routed=decide(req,rows[0],"Approve routing")
    packet=routed["prepared_estimate"]
    assert "Proposal Includes -" in packet['proposal'] and "brush sweep" in packet['proposal']
    assert packet['trip_qty']==packet['fuel_qty']==1
    with center.database(req) as db:
        assert json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])['prepared_estimate']==packet
    c=Conversation(req)
    assert say(c,"Search Moses Center for Quote request")['navigation'][0]['case_id']==ident
    result=say(c,"What's ready for this inquiry?")
    assert packet['proposal'] in result['answer'] and result['read_only'] and result['navigation'][0]['case_id']==ident
    updated=decide(req,routed,"Save review",scope="Replace the lobby closer.")
    assert "lobby closer" in updated['prepared_estimate']['proposal'] and "sweep" not in updated['prepared_estimate']['proposal']
    rerouted=decide(req,updated,"Approve routing",kind="Question")
    assert 'prepared_estimate' not in rerouted and not rerouted['reply_id'] and not rerouted['job_id']


def office_doc(path,xml):
    data=BytesIO()
    with ZipFile(data,'w') as archive:
        archive.writestr(path,xml)
    return data.getvalue()


@pytest.mark.parametrize("ext,path,xml", [
    ("odt","content.xml","<doc xmlns:t='urn:text'><t:p>Supplier Invoice # B-301</t:p><t:p>PO # PO-702</t:p><t:p>Invoice total: $212.50</t:p></doc>"),
    ("ods","content.xml","<doc xmlns:t='urn:text'><t:table-row><t:table-cell>Supplier invoice # B-301</t:table-cell></t:table-row><t:table-row><t:table-cell>PO # PO-702</t:table-cell></t:table-row><t:table-row><t:table-cell>Invoice total: $212.50</t:table-cell></t:table-row></doc>"),
    ("pptx","ppt/slides/slide1.xml","<slide xmlns:a='urn:slide'><a:p><a:t>Supplier Invoice # B-301</a:t></a:p><a:p><a:t>PO # PO-702</a:t></a:p><a:p><a:t>Invoice total: $212.50</a:t></a:p></slide>"),
    ("odp","content.xml","<slide xmlns:t='urn:text'><t:p>Supplier Invoice # B-301</t:p><t:p>PO # PO-702</t:p><t:p>Invoice total: $212.50</t:p></slide>"),
])
def test_attachment_inside_forwarded_email(ctx,ext,path,xml):
    req,_=ctx
    msg=EmailMessage()
    msg['From']="vendor@example.test"
    msg['Subject']="Documents"
    if ext!="odt":
        msg.set_content("Please see attached.")
    msg.add_attachment(office_doc(path,xml),maintype='application',subtype='octet-stream',filename="attachment."+ext)
    center.store(req,center.Input(subject="FW: Documents",body="See attached.",sender="office@example.test"),
                 "source",[("original.eml",msg.as_bytes())],auto_route=True)
    row,=center.index(req)['items']
    assert (row['kind'],row['lane'],row['po_number'],row['bill_number'],row['amount'])==('Supplier bill','Accounting','PO-702','B-301','212.50')
    assert row['routing_pending'] and not row.get('bill_id')


@pytest.mark.parametrize("ext",["png","pdf"])
def test_real_scanned_supplier_invoice(ctx,ext):
    if not shutil.which('tesseract') or ext=='pdf' and not shutil.which('pdftoppm'):
        pytest.skip("Local scan reader unavailable")
    req,_=ctx
    im=Image.new('RGB',(1050,510),'white')
    draw=ImageDraw.Draw(im)
    font=ImageFont.truetype("DejaVuSans.ttf",36)
    draw.multiline_text((40,40),"Supplier Invoice # B-301\nPO # PO-702\nVendor order # V-314\nInvoice total: $212.50",font=font,fill='black',spacing=20)
    raw=BytesIO()
    im.save(raw,format=ext.upper())
    center.store(req,center.Input(subject="FW: Paperwork",body="See attached.",sender="office@example.test"),
                 "scan",[("page."+ext,raw.getvalue())],auto_route=True)
    row,=center.index(req)['items']
    assert (row['kind'],row['bill_number'],row['po_number'],row['vendor_order_number'],row['amount'])==("Supplier bill","B-301","PO-702","V-314","212.50")
    assert row['warnings'] and row['routing_pending']


@pytest.mark.parametrize("subject,body,kind",[
    ("Re: Invoice JS00985","We'd like to pay this invoice.","Payment inquiry"),
    ("FW: Question","Could I get an update on our existing quote?","Estimate correspondence"),
    ("Packing list","Packing slip:\nCarrier: UPS","Shipment"),
    ("Question","Do you service wood doors?","Question"),
])
def test_current_request(subject,body,kind):
    data=center.Input(sender="sender@example.test",subject=subject,body=body)
    extracted=body if subject=="Packing list" else ""
    assert center.classify(data,extracted)['kind']==kind


def test_field_chat_preserves_visit_and_future_labor(ctx):
    req,_=ctx
    store=req.app.state.calendar_store
    job=store.create_job(dict(customer="Field Example",kind="sales_lead",date="2026-12-11"))
    store.update_job(job['id'],{'assigned_employee_ids':['d'],'status':'Scheduled'})
    c=Conversation(req,job['id'])
    msg=("Create a recommendation form for this job. Technician: Drew Hill. On 2026-12-11 from 8 AM to 9 AM. "
         "Inspected the rear fire exit storefront door. Found the brush sweep was obstructing the door. "
         "Recommend replacing the brush sweep. Allow an hour for the return visit. No parts were used.")
    draft=say(c,msg)
    assert "needed" in draft['answer'] and not store.get_job(job['id']).get('completion_forms'),draft
    review=say(c,"Parts required: one new brush sweep")
    assert 'Estimated return labor: 1 hour' in review['answer'] and 'obstructing' in review['answer'],review
    adjusted=say(c,"Actually, make that 90 minutes for the return visit.")
    assert "90 minutes" in adjusted["answer"] and "obstructing" in adjusted["answer"]
    saved=say(c,"yes")
    forms=store.get_job(job['id'])['completion_forms']
    assert len(forms)==1,saved
    assert forms[0]['time_required']=='90 minutes' and 'brush sweep' in forms[0]['parts_required']
    assert 'Found' in forms[0]['recommendations'] and 'Recommend' in forms[0]['recommendations']


def test_future_labor_is_not_time_on_site():
    assert return_labor("Spent two hours on site. Allow 45 minutes for the return visit.")=="45 minutes"
    assert return_labor("It took an hour yesterday.")==""
    assert return_labor("Allow one hour or budget two hours.")==""

def test_quoted_return_time_flows_to_priced_labor(invoice):
    from app.services import pds_moses_batch
    req,job=invoice
    labor=return_labor("Allow 90 minutes with two technicians for the return visit.")
    assert labor=="90 minutes · two technicians"
    form={"form_kind":"recommendation","recommendations":"Replace the rear exit sweep.","time_required":labor}
    editor,issues=pds_moses_batch.build(req,{**job,"recommendation_forms":[form]},"estimate")
    assert {i['code']:i['qty'] for i in editor['items']}=={'TRIP':1,'FUEL':1,'CREW':1.5}
    form["time_required"]="1 hour"
    _,issues=pds_moses_batch.build(req,{**job,"recommendation_forms":[form]},"estimate")
    assert any("1 hour" in issue for issue in issues)
