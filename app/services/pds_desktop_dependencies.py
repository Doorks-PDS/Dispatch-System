"""Only an explicitly queued document may follow a confirmed item in the same sync."""
from fastapi import HTTPException
from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_numbers as numbers


def dependencies(record, lines, payload):
    from app.services import pds_desktop_masters as masters
    refs = getattr(payload, 'master_requests', [])
    if not any(refs):
        return []
    if (len(refs) != len(lines) or len(payload.item_ids) != len(lines)
            or payload.use_saved_matches or not payload.item_run):
        raise HTTPException(422, 'Review all pending QuickBooks items before queueing.')
    scope = directory.company_scope(record)
    waiting = []
    for index, (line, request_id) in enumerate(zip(lines, refs)):
        if not request_id:
            continue
        identity = items.reusable_key(line)
        local = line.get('local_id') or 'line-' + numbers.digest(identity.encode())
        key = masters.queue_key(scope, 'parts', local)
        row = record.get('master_queue', {}).get(key, {})
        if (not identity or payload.item_ids[index] or row.get('id') != request_id
                or row.get('scope') != scope or row.get('local') != local
                or row.get('kind') != 'parts' or row.get('name') != line['item']
                or row.get('state') not in ('queued', 'issued', 'created', 'linked')):
            raise HTTPException(409, 'The item request changed. Refresh the document before queueing.')
        waiting.append(dict(key=key, request_id=request_id, name=row['name'], local=local))
    return waiting


def resolve(request, record, post):
    """Never substitute a different request or rely on a typed name alone."""
    expected = dict(post['values']['expected_ids'])
    pending = False
    for ref in post['waiting_items']:
        row = record.get('master_queue', {}).get(ref['key'], {})
        if (row.get('id') != ref['request_id'] or row.get('scope') != post['scope']
                or row.get('name') != ref['name'] or row.get('local') != ref['local']):
            raise ValueError('Item request changed. Reopen the document and verify the item.')
        if row['state'] in ('queued', 'issued'):
            pending = True
            continue
        lid = row.get('list_id')
        name = ref['name']
        if row['state'] not in ('created', 'linked') or not lid:
            raise ValueError(f"Review {name} before posting. " + row.get('detail', 'No confirmed QuickBooks item.'))
        key = 'item:' + name
        if expected.get(key, lid) != lid:
            raise ValueError('Conflicting item references. Review the document.')
        with directory.connection(request) as db:
            if row.get('line_identity'):
                match = db.execute('SELECT remote FROM desktop_charge_matches WHERE company=? AND identity=?',
                                   (post['scope'],row['line_identity'])).fetchone()
                linked = match[0] if match else None
            else:
                linked = directory.link_row(db, post['scope'], 'parts', ref['local'])
            if linked != lid:
                raise ValueError(f'The saved link for {name} changed. Review the document.')
        expected[key] = lid
    if pending:
        return False
    post['values']['expected_ids'] = expected
    post['confirmed_items'] = post.pop('waiting_items')
    post['message'] = 'Items confirmed. Waiting for the QuickBooks document receipt.'
    return True
