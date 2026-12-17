"""Office-only recap of completed inbox actions since the last morning review."""
from datetime import datetime, timedelta, timezone
import json


def activity(db, actor, now):
    db.execute('CREATE TABLE IF NOT EXISTS morning_activity(actor TEXT PRIMARY KEY, cutoff TEXT NOT NULL)')
    prior=db.execute('SELECT cutoff FROM morning_activity WHERE actor=?',(actor,)).fetchone()
    end=now.astimezone(timezone.utc)
    start=datetime.fromisoformat(prior[0]) if prior else end-timedelta(days=1)
    groups={}
    for (raw,) in db.execute("""SELECT data FROM cases WHERE
            (data LIKE '%"auto_notice"%' OR data LIKE '%"auto_shipment"%' OR data LIKE '%"auto_filing"%')
            ORDER BY rowid DESC"""):
        row=json.loads(raw)
        if row.get('state') not in ('Approved','Resolved') or row.get('inbox_folder')=='Trash':
            continue
        filing=row.get('auto_filing') or {}
        if row.get('auto_shipment'):
            label='PO shipment update'
        elif row.get('auto_notice'):
            label='Will-call notice' if row['kind']=='Will-call pickup' else 'Order confirmation'
        elif filing:
            label=({'bills':'Supplier bill','expenses':'Receipt','statements':'Statement'}.get(filing.get('collection'),'Document')
                   if filing.get('created') else 'Existing record linked')
        else:
            continue
        event=next((h for h in reversed(row.get('history',[])) if h.get('actor')=='Moses' and
                    h.get('action','').startswith(('Updated tracking on ','Filed accounting record','Linked existing accounting record',
                                                    'Will-call pickup linked to ','Order confirmation linked to '))),{})
        try:
            if not start<datetime.fromisoformat(event['at'])<=end:continue
        except (KeyError,TypeError,ValueError):
            continue
        title=' · '.join(filter(None,[row.get('po_number'),row.get('subject')])) or label
        groups.setdefault(label,[]).append(dict(id=row['id'],title=title[:125]))
    db.execute('INSERT OR REPLACE INTO morning_activity VALUES(?,?)',(actor,end.isoformat()))
    return dict(since=start.isoformat(),first=not prior,groups=[
        dict(label=label if len(items)==1 else 'Existing records linked' if label=='Existing record linked' else label+'s',
             items=items) for label,items in groups.items()])
