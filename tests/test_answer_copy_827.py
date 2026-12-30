"""Review-only resends using the exact previously delivered PDF."""
import base64
import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center
from app.services import pds_business_mail as mail, pds_customer_answers as answers
from test_customer_answers_827 import issue, draft, save, office, ctx


@pytest.mark.parametrize('kind,ask',[
    ('invoice','Can you email me a copy of that invoice?'),
    ('invoice','Please resend the invoice.'),
    ('estimate','Could I get a copy of the estimate for my records?'),
])
def test_resend_after_human_approval_only(office,kind,ask):
    req,out=office
    snap=issue(req,kind)
    result=draft(req,snap,ask)
    info=result['customer_answer']
    assert info['copy']=={'filename':snap['filename'],'sha256':snap['pdf_sha256']}
    assert 'attached a copy' in result['body']
    raw=(req.app.state.documents_store.dir/snap['filename']).read_bytes()
    shown=center.reply_pdf(req,result['case_id'],info['revision'])
    assert shown.body==raw and shown.media_type=='application/pdf'
    assert not out
    reviewed=save(req,result)
    assert not out
    for _ in range(2):
        assert mail.submit(req,reviewed['id'],reviewed['version'])['status']=='submitted'
    sent,=out
    item,=sent['attachments']
    assert item['filename']==snap['filename'] and base64.b64decode(item['content'])==raw
    assert sent['text']==reviewed['body'] and info['copy']['sha256'] not in sent['text']


def test_recheck_pdf_before_submit(office):
    req,out=office
    snap=issue(req)
    row=draft(req,snap,'Please resend the invoice.')
    saved=save(req,row)
    (req.app.state.documents_store.dir/snap['filename']).write_bytes(b'%PDF-1.4 changed')
    with pytest.raises(HTTPException) as gone:
        mail.submit(req,row['id'],saved['version'])
    assert gone.value.status_code==409 and not out
    with pytest.raises(HTTPException):
        center.reply_pdf(req,row['case_id'],row['customer_answer']['revision'])


@pytest.mark.parametrize('message',[
    'Please send a copy of the invoice to ap@example.test',
    'Can you send a copy of the signed invoice?',
    'Do not send an invoice copy.',
    'Can you send the invoice to my manager?',
    'Can you send the invoice with a different amount?',
    'Can you send the estimate instead?',
    'Can you remove the trip charge and resend the invoice?',
    'Can you send me a copy of the receipt for the invoice?',
    'Can you send me a copy of the invoice and your W9?',
])
def test_no_automatic_attachment_for_changes_and_other_requests(office,message):
    req,out=office
    snap=issue(req)
    row=dict(kind='Invoice correspondence',subject='Re: '+snap['subject'],body=message,
             sender='Casey Example <manager@example.test>',contact='manager@example.test')
    plan=answers.prepare(req,row)
    assert not plan or not plan['attachment'] and 'attached a copy' not in plan['body']
    assert not out
