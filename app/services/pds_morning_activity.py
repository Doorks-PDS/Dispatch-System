"""Office-only recap of completed inbox actions since the last morning review."""
from datetime import datetime, timedelta, timezone
import json


def activity(db, actor, now):
    db.execute('CREATE TABLE IF NOT EXISTS morning_activity(actor TEXT PRIMARY KEY, cutoff TEXT NOT NULL)')
    prior=db.execute('SELECT cutoff FROM morning_activity WHERE actor=?',(actor,)).fetchone()
    end=now.astimezone(timezone.utc)
    start=datetime.fromisoformat(prior[0]) if prior else end-timedelta(days=1)
    result=completed(db,start,end)
    db.execute('INSERT OR REPLACE INTO morning_activity VALUES(?,?)',(actor,end.isoformat()))
    return dict(first=not prior,**result)


def completed(db,start,end):
    """Only count actions supported by a surviving link and a matching history entry."""
    groups={}
    filings={}
    targets={'bills': ('bill_id', 'Supplier bill', 'Saved in Payables'),
             'expenses': ('expense_id', 'Receipt', 'Saved in Expenses'),
             'statements': ('statement_id', 'Statement', 'Saved for charge matching'),
             'payments': ('payment_id', 'Payment record', 'Saved in Payments')}
    for (raw,) in db.execute("""SELECT data FROM cases WHERE
            (data LIKE '%"auto_visit"%' OR data LIKE '%"auto_open_work"%' OR data LIKE '%"auto_notice"%' OR data LIKE '%"auto_shipment"%' OR data LIKE '%"auto_filing"%')
            ORDER BY rowid DESC"""):
        row=json.loads(raw)
        if row.get('state') not in ('Approved','Resolved') or row.get('inbox_folder')=='Trash':
            continue
        filing=row.get('auto_filing') or {}
        identity=None
        if row.get('auto_visit') and row.get('job_number') and row.get('job_id') and row.get('visit_delivery',{}).get('receipt'):
            label='Estimating visit'
        elif row.get('auto_open_work') and row.get('job_id') and row.get('job_number'):
            label='Job in Open Work'
        elif row.get('packing_source') and row.get('order_id') and row.get('auto_notice'):
            label='Packing slip'
        elif row.get('auto_shipment') and row.get('order_id') and row.get('po_number'):
            label='PO shipment update'
        elif row.get('auto_notice') and row.get('order_id') and row.get('po_number'):
            label={'Will-call pickup':'Will-call notice','Shipment':'PO shipment update'}.get(row['kind'],'Order confirmation')
        elif filing and not filing.get('approved_by'):
            collection=filing.get('collection')
            if collection not in targets or not filing.get('record'):
                continue
            field,noun,description=targets[collection]
            if row.get(field)!=filing['record'] or type(filing.get('created')) is not bool:
                continue
            identity=(collection,filing['record'])
            label=noun if filing['created'] else ('Payment confirmation matched' if collection=='payments' else 'Existing record linked')
            if not filing['created']:
                description=('Matched to an existing payment. No new payment recorded.' if collection=='payments'
                             else noun+' already on file. No duplicate created.')
        else:
            continue
        evidence = {
            'Estimating visit': ('Scheduled estimating visit ' + str(row.get('job_number') or '') + ' ',),
            'Job in Open Work': ('Prepared Open Work ' + str(row.get('job_number') or '') + ' ',),
            'PO shipment update': ('Updated tracking on ',),
            'Order confirmation': ('Order confirmation linked to ',),
            'Will-call notice': ('Will-call pickup linked to ',),
        }
        prefixes = evidence.get(label, ('Filed accounting record' if filing.get('created') else 'Linked existing accounting record',))
        event = next((h for h in reversed(row.get('history', [])) if h.get('actor') == 'Moses'
                      and h.get('action', '').startswith(prefixes)), {})
        try:
            if not start<datetime.fromisoformat(event['at'])<=end:continue
        except (KeyError,TypeError,ValueError):
            continue
        title=' · '.join(filter(None,[row.get('po_number'),row.get('subject')])) or label
        item = dict(id=row['id'],title=title[:125])
        if label in ('Job in Open Work','Estimating visit'):
            item.update(job_id=row['job_id'], title=f"Job {row['job_number']} · {row.get('customer') or row['subject']}"[:125])
        if identity:
            # Consolidate forwards by ledger identity. If created in this window,
            # show the original filing rather than each later copy of that mail.
            if identity not in filings or filing['created']:
                filings[identity]=(label,dict(item,description=description))
        else:
            groups.setdefault(label,[]).append(item)
    for label,item in filings.values():
        groups.setdefault(label,[]).append(item)
    plurals = {'Job in Open Work': 'Jobs in Open Work', 'Existing record linked': 'Existing records linked',
               'Payment confirmation matched': 'Payment confirmations matched'}
    return dict(since=start.isoformat(), groups=[
        dict(label=label if len(items)==1 else plurals.get(label, label+'s'), items=items)
        for label, items in groups.items()])


def received(db,start,end,groups,waiting=None):
    """Recent inbound mail, including messages awaiting action. Exclude manual and phone cases."""
    from app.services.pds_inquiry_reading import reminder_case
    from app.services.pds_shipment_inbox import pickup_view
    actions={item['id']:group['label'] for group in groups for item in group['items']}
    items=[]
    count=0
    # The delivery envelope is persisted only by the inbound mail handler.
    for (raw,) in db.execute("""SELECT data FROM cases
            WHERE json_type(data,'$.mail_to') IS NOT NULL
            AND json_extract(data,'$.channel')='Email'
            AND COALESCE(json_extract(data,'$.inbox_folder'),'')!='Trash'
            AND json_extract(data,'$.state')!='Trash' ORDER BY rowid DESC"""):
        row=json.loads(raw)
        try:
            if not start < datetime.fromisoformat(row['created']) <= end:
                continue
        except (KeyError,TypeError,ValueError):
            continue
        count+=1
        if len(items)>=50:
            continue
        row=pickup_view(reminder_case(row))
        if row['id'] in actions:
            status='Handled by Moses'
        elif row.get('inbox_folder')=='Reviewed':
            status='Reviewed'
        elif row['state']=='Review':
            status='Awaiting PO sync' if waiting and row['id'] in waiting else 'Needs review'
        else:
            status=row['state']
        item=dict(id=row['id'],title=row.get('subject','')[:125] or row['kind'],
                  kind=row['kind'],status=status,at=row['created'])
        if status=='Needs review' and row.get('auto_reason'):
            item['reason']=str(row['auto_reason'])[:180]
        items.append(item)
    return dict(count=count,items=items)
