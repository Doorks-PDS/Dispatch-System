"""Record status-only provider lookups separately from sent mail and signed events."""
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
from uuid import UUID

STATES = {'delivered':'delivered_to_recipient_server','complaint':'spam_complaint',
          'bounced':'bounced','failed':'failed','suppressed':'suppressed','delayed':'delivery_delayed'}
BAD = {'bounced','failed','suppressed','complaint'}


def path(root):
    return Path(root) / 'email_delivery_observations.sqlite3'


def remember(root, ref, status):
    # Never copy provider response bodies, recipient addresses or customer records.
    if status not in STATES:
        return
    try:
        if str(UUID(str(ref)))!=ref:
            return
        with closing(sqlite3.connect(path(root),timeout=.5)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS observations
                (ref TEXT PRIMARY KEY, state TEXT NOT NULL, checked INTEGER NOT NULL)""")
            db.execute("""INSERT INTO observations VALUES (?,?,unixepoch())
                    ON CONFLICT(ref) DO UPDATE SET state=excluded.state, checked=excluded.checked
                    WHERE observations.state=excluded.state OR
                        (observations.state='delayed' OR
                        (observations.state='delivered' AND excluded.state!='delayed'))""",(ref,status))
    except ValueError:
        return
    except (OSError,sqlite3.Error):
        logging.getLogger(__name__).warning('Could not record a mail status check')


def load(root, ids=None):
    file=path(root)
    if not file.is_file():
        return {}
    try:
        with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as db:
            if ids is None:
                return {k:v for k,v in db.execute('SELECT ref,state FROM observations') if v in STATES}
            selected=list(ids)
            result={}
            for i in range(0,len(selected),400):
                batch=selected[i:i+400]
                marks=','.join('?' for _ in batch)
                result.update((k,v) for k,v in db.execute(
                    'SELECT ref,state FROM observations WHERE ref IN ('+marks+')',batch) if v in STATES)
            return result
    except (OSError,sqlite3.Error):
        logging.getLogger(__name__).warning('Could not read previous mail status checks')
        return {}


def merge(root, ids, events):
    """A query timestamp is not the time a delivery event occurred."""
    for ref,state in load(root,ids).items():
        prior=events.get(ref,{}).get('delivery_status')
        if (not prior or prior=='sent_by_provider' or
                prior=='delivery_delayed' and state!='delayed' or
                prior=='delivered_to_recipient_server' and state in BAD):
            events[ref]=dict(delivery_status=STATES[state],delivery_event_at=None)
    return events
