from datetime import date, timedelta
from types import SimpleNamespace

from app.routers import pds_moses_center as center
from app.services import pds_inquiry_jobs as jobs


def read(subject,body,files=(),attachment=""):
    return center.classify(center.Input(sender='tech@example.test',subject=subject,body=body),attachment,files)


def test_forwarded_status_and_brand_separate_from_title():
    row=read('FW: Introduction','From: Client <person@corporate.test>\nSubject: Introduction\nHi team,\n'
        'Checking back in to see if the ballroom upgrades were completed.\nThank you!\n'
        'Sam Reid\nDirector of Conferences & Events\nHARBOR HOUSE EAST\n101 Ocean St\n')
    assert (row['kind'],row['customer'],row['suggested_work'])==('Job status inquiry','HARBOR HOUSE EAST','')
    assert not row['address']


def test_bid_scope_deadline_exclusions_and_real_approval():
    row=read('Last call for quotes','Invited to submit pricing for a two-phase remodel.',
        attachment='Doors, Frames and Hardware\nSupply frames per plan.\nExclude storefront doors.\nBids due December 21.')
    assert row['kind']=='Large-scale bid' and 'Exclude storefront doors' in row['scope']
    assert center.destination(row['kind'])=='Large-scale bids'
    assert read('Bid request','Requesting bids for an interior renovation.')['kind']=='Large-scale bid'
    assert read('Project rebid','General contractor: bids due Thursday.')['kind']=='Large-scale bid'
    assert read('Completed: maintenance','Attached is the final agreement for reference. See payment terms.',
        ['audit.pdf','maintenance - signed.pdf'])['kind']=='Signed agreement'
    assert read('Door pricing','Please provide a quote to replace one closer.')['kind']=='Estimate request'
    assert read('RE: Purchase order PO-123','Can you confirm the hinge finish?')['kind']=='Purchase order correspondence'


def test_job_matches_and_reviewed_reply():
    future=(date.today()+timedelta(days=8)).isoformat()
    items=[dict(id='a',job_number='1226-1',customer='Harbor House East',status='Scheduled',date=future,description='Ballroom sweep'),
           dict(id='b',job_number='1226-2',customer='Harbor House East',status='Dispatch',date=future,description='Front closer'),
           dict(id='c',job_number='1226-3',customer='Different customer',status='Complete',description='Ballroom sweep')]
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=SimpleNamespace(list_jobs=lambda:items))))
    row={'kind':'Job status inquiry','customer':'Harbor House East','scope':'Were the ballroom doors completed?'}
    assert [j['id'] for j in jobs.matches(request,row)]==['a']
    assert 'on the schedule' in jobs.reply(request,row)
    assert 'on the schedule' not in jobs.reply(request,{**row,'reply_job_id':''})
    row['scope']='Checking on this job.'
    assert len(jobs.matches(request,row))==2 and 'on the schedule' not in jobs.reply(request,row)
    assert 'still open' in jobs.reply(request,{**row,'reply_job_id':'b'})


def test_existing_quote_thread_contact_and_eta():
    row=read('FW: Lobby inspection and quote at 1200 Example Road',
             'From: Site Rep <rep@example.test>\nThank you.\nI’ll be the onsite point of contact. '
             'You can reach me at (555) 010-1200. Please let me know once you have a date and time confirmed.\n'
             'From: Office <office@example.test>\nWe will try early next week.')
    assert row['kind']=='Schedule inquiry' and row['site_contact']=='Site Rep'
    assert row['phone']=='(555) 010-1200' and not row['suggested_work']
    row=read('FW: 1800 WR doors','From: Tenant <rep@example.test>\nDo you have an ETA on this repair?\n'
             'From: Office <office@example.test>\nDouble doors at 1800 West Ridge are sticking.')
    assert row['kind']=='Schedule inquiry' and row['address']=='1800 West Ridge'


def test_forwarded_staff_nte_is_a_change_request_and_carrier_tracking_is_separate():
    row=read('FW: Dispatch from FM','From: Dispatch <dispatch@prioritydoors.com>\nTo: Service <service@client.test>\n'
             'Subject: Re: Dispatch from FM\nPlease increase NTE to $400. We will try Thursday.\n'
             'From: fm@client.test\nA work order was issued.')
    assert row['kind']=='Work order correspondence' and row['contact']=='service@client.test' and not row['suggested_work']
    shipment=read('Order has shipped','Reference number: 00008\nTracking information: https://www.fedex.com/fedextrack/?trknbr=123456789012')
    assert shipment['kind']=='Shipment' and shipment['tracking']=='123456789012' and not shipment['po_number']


def test_assessment_request_and_building_number_conflict():
    subject = "Fw: 9171-5th floor patio door"
    inquiry = read(subject, "I need to replace a concealed closer. Could we have someone look at it?")
    assert (inquiry["kind"], inquiry["estimate_review"]) == ("Estimate request", "site_visit")
    job = dict(id="sample", job_number="1226-1", customer="Example", email="rep@example.test",
               address="9191 Example Road", description="Patio door concealed closer", status="Quote Sent")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=SimpleNamespace(list_jobs=lambda:[job]))))
    assert not jobs.matches(request, {**inquiry,"subject":subject,"contact":job["email"]})
