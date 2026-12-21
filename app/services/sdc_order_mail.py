"""Show verified correspondence on both SDC records without copying or changing mail."""
from collections import defaultdict
import json
from pathlib import Path
import re

from fastapi import HTTPException

from app.services import pds_inquiry_reading as reader, sdc_order_documents as docs
from app.services.sdc_inquiry_review import ORDER_REFERENCE, email


def addresses(record):
    return {email(record.get(k)) for k in ('email','customer_email','contact_email')} - {''}


class Index:
    def __init__(self,request):
        self.owners=defaultdict(list)
        self.refs=defaultdict(list)
        self.ids=defaultdict(list)
        self.profiles=defaultdict(list)
        for customer in docs._rows(docs.workspace_path(request,'customers')):
            self.profiles[customer.get('id')].append(customer)
            for address in addresses(customer):
                self.owners[address].append(customer)
        for order in docs._orders(request):
            if not order.get('id'):
                continue
            self.ids[order['id']].append(order)
            for ref in {docs._norm(order.get(k)) for k in docs.ORDER_REF_FIELDS}-{''}:
                self.refs[ref].append(order)

    def match(self,row):
        f=row['fields']
        if (row['kind']!='Inquiry' or row.get('inbox_folder')=='Trash'
                or any(f.get(k) for k in ('purchase_notice','mail_signal','reply_example'))
                or not (f.get('office_forward') or f.get('auto_intake') in ('pending','checked'))):
            return
        address=email(row['original_sender'])
        if not address or len(self.owners.get(address,[]))>1:
            return
        forwarded,_,_=reader.forward(row['subject'],row['body'],row['sender'])
        if f.get('direct_delivery'):
            if forwarded or email(row['sender'])!=address:
                return
        elif email(forwarded.get('original_sender'))!=address:
            return
        source=row['subject']+'\n'+reader.reply_request(row['subject'],row['body'],row['sender'])
        refs={hit.casefold() for hit in ORDER_REFERENCE.findall(source)}
        # A bare date, street number or amount is insufficient for a numeric order.
        refs.update(ref for ref in re.findall(r'[a-z0-9]+(?:[-/][a-z0-9]+)*',source.casefold())
                    if ref in self.refs and len(ref)>=3 and any(c.isdigit() for c in ref)
                    and any(c.isalpha() for c in ref))
        if len(refs)!=1:
            return
        ref=next(iter(refs))
        if len(self.refs.get(ref,[]))!=1:
            return
        order=self.refs[ref][0]
        if len(self.ids[order['id']])!=1 or order.get('deleted') or order.get('deleted_at'):
            return
        contact=addresses(order)
        owner=order.get('customer_id')
        if owner:
            if len(self.profiles[owner])!=1 or self.owners[address]!=self.profiles[owner]:
                return
        if (contact and address not in contact) or (not contact and not owner):
            return
        return dict(id=order['id'],number=docs.order_reference(order))


def linked_order(request,row):
    if row['kind']!='Inquiry' or row['fields'].get('purchase_notice'):
        return
    try:
        return Index(request).match(row)
    except HTTPException:
        return None


def related(request,order_id):
    from app.services import sdc_mail_intake as mail
    if not (Path(request.app.state.data_dir)/'business_workspaces/sdc/atlas_inbox.sqlite').is_file():
        return []
    try:
        index=Index(request)
    except HTTPException:
        return []
    links=[]
    with mail.database(request) as db:
        rows=db.execute("""SELECT t.id,t.kind,t.subject,t.body,t.original_sender,t.sender,t.received,t.fields
            FROM tickets t WHERE t.kind='Inquiry' AND NOT EXISTS (
                SELECT 1 FROM inbox_folders f WHERE f.ticket=t.id AND f.folder='Trash')
            AND json_extract(t.fields,'$.purchase_notice') IS NULL ORDER BY t.received DESC""")
        for saved in rows:
            row=dict(saved)
            row['fields']=json.loads(row['fields'])
            match=index.match(row)
            if match and match['id']==order_id:
                links.append(dict(id=row['id'],subject=row['subject'],received=row['received']))
    return links
