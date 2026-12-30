"""Index explicitly saved estimate editor copies for the PDS draft boards."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path


def identity(owner, context):
    return hashlib.sha256(json.dumps([owner, context]).encode()).hexdigest()


def context_parts(context):
    try:
        parts = json.loads(context)
    except (TypeError, ValueError):
        return None
    if not isinstance(parts, list) or len(parts) not in (5, 6) or parts[0] not in ('estimate','invoice'):
        return None
    if any(v is not None and not isinstance(v, str) for v in (parts[1],parts[2],parts[4])):
        return None
    if parts[3] is not None and (type(parts[3]) is not int or not 0 <= parts[3] < 50):
        return None
    return parts


def legacy_contexts(jobs, documents, folder):
    def key(filename=None, job=None, slot=None):
        return json.dumps(['estimate',filename,job,slot,None], separators=(',',':'), ensure_ascii=False)
    yield key()
    for job in jobs:
        yield key(job=job)
        plan = folder/'estimate_tabs'/(job+'.json')
        if plan.is_file():
            for index,_ in enumerate(json.loads(plan.read_text()).get('rows',[])):
                yield key(job=job,slot=index)
    for doc in documents:
        if doc.get('type')=='estimate' and doc.get('filename'):
            yield key(doc['filename'], doc.get('job_id') or None)


def board_rows(request, jobs):
    folder = Path(request.app.state.data_dir)
    current = request.state.auth_user
    office = request.state.auth_role in ('office','office_admin')
    found, legacy = [], {}
    def include(path, copy, user, context):
        parts=context_parts(context)
        if not parts or identity(user['id'],context)!=path.stem:
            return
        content=copy['content']
        values=content.get('values') or {}
        job=jobs.get(parts[2],{})
        mine=user['id']==current['id']
        if not (mine or office):
            return
        # An author can expand their saved description in place. Keep the
        # existing excerpt boundary for another person's editor recovery.
        scope=values.get('doc_work') or ''
        if not mine and len(scope)>400:
            scope=scope[:399].rstrip()+'…'
        found.append(dict(id=path.stem,origin='editor',kind='estimate',job_id=parts[2] or '',
                          job_number=job.get('job_number',''),customer=values.get('doc_customer') or job.get('customer',''),
                          address=values.get('doc_address') or job.get('address',''),title=scope,
                          created_by_id=user['id'],created_by=user.get('name') or '',context=context if mine else '',
                          updated_at=copy['updated_at']))
    for path in (folder/'pds_editor_drafts').glob('*.json'):
        try:
            with path.open() as handle:
                copy=json.load(handle)
                if not copy.get('updated_at'):
                    copy['updated_at']=datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime,timezone.utc).isoformat()
        except FileNotFoundError:
            continue
        content=copy.get('content')
        if not isinstance(content,dict) or content.get('type')!='estimate' or not isinstance(content.get('values'),dict):
            continue
        if copy.get('owner') and copy.get('context'):
            include(path,copy,{'id':copy['owner'],'name':copy.get('owner_name')},copy['context'])
        else:
            legacy[path.stem]=(path,copy)
    if legacy:
        users=getattr(request.app.state,'users_store',None)
        owners=users.list_users() if office and users else [current]
        docs=request.app.state.documents_store.list_indexed_documents()
        for context in legacy_contexts(jobs,docs,folder):
            for user in owners:
                hit=legacy.pop(identity(user['id'],context),None)
                if hit:
                    include(*hit,user,context)
            if not legacy:
                break
    return sorted(found,key=lambda r:r['updated_at'],reverse=True)
