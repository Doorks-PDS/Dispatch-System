"""Only an explicitly queued document may follow a confirmed item in the same sync."""
from fastapi import HTTPException
from app.services import pds_desktop_directory as directory, pds_desktop_items as items
from app.services import pds_desktop_numbers as numbers


def request_for(record, line):
    """Return one exact request, allowing a unique typed SKU to follow its catalog item."""
    from app.services import pds_desktop_masters as masters
    scope = directory.company_scope(record)
    found = []
    for index, identity in enumerate(items.identities(line)):
        local = identity[5:] if identity.startswith("part:") else "line-" + numbers.digest(identity.encode())
        key = masters.queue_key(scope, "parts", local)
        row = record.get("master_queue", {}).get(key)
        if not row:
            continue
        if (row.get("scope") != scope or row.get("local") != local or row.get("kind") != "parts"
                or (not identity.startswith("part:") and row.get("line_identity") != identity)):
            raise ValueError("The QuickBooks request changed. Review the item.")
        if index and row["state"] not in ("queued", "issued"):
            continue  # Completed aliases use the active link, never the request status.
        kind = line.get("source_type") or (line.get("catalog_type") if index else "")
        if (row["state"] in ("queued", "issued") and kind in items.EXACT_TYPES
                and (row.get("entity") or "") + "Ret" not in items.EXACT_TYPES[kind]):
            raise ValueError("The pending QuickBooks item has a different type. Review the item.")
        found.append((key, row))
    if len(found) > 1:
        raise ValueError("Several QuickBooks requests match this item. Review the saved choices.")
    return found[0] if found else ("", {})


def dependencies(record, lines, payload):
    refs = getattr(payload, 'master_requests', [])
    if not any(refs):
        return []
    if (len(refs) != len(lines) or len(payload.item_ids) != len(lines)
            or payload.use_saved_matches or not payload.item_run):
        raise HTTPException(422, 'Review all pending QuickBooks items before queueing.')
    waiting = []
    for index, (line, request_id) in enumerate(zip(lines, refs)):
        if not request_id:
            continue
        try:
            key, row = request_for(record, line)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if (not row or payload.item_ids[index] or row.get('id') != request_id
                or row.get('name') != line['item']
                or row.get('state') not in ('queued', 'issued', 'created', 'linked')):
            raise HTTPException(409, 'The item request changed. Refresh the document before queueing.')
        ref = dict(key=key, request_id=request_id, name=row['name'], local=row['local'])
        native_local = line.get("local_id") or "line-" + numbers.digest(items.reusable_key(line).encode())
        if line.get("catalog_alias") and row["local"] != native_local:
            ref["alias_index"] = index
        waiting.append(ref)
    return waiting


def resolve(request, record, post):
    """Never substitute a different request or rely on a typed name alone."""
    expected = dict(post['values']['expected_ids'])
    pending = False
    catalog = None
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
            if "alias_index" in ref:
                # The typed code must still identify the same single catalog entry
                # when Desktop returns, even if the office edited the catalog meanwhile.
                from app.services import pds_desktop_masters as masters
                if catalog is None:
                    try:
                        catalog = masters.sources(request, "parts")
                    except (HTTPException, OSError) as exc:
                        raise ValueError("Check the Doorks parts catalog before posting.") from exc
                original = post["values"]["lines"][ref["alias_index"]]
                current = {k: original.get(k) for k in ("code", "local_id", "source_type")}
                items.catalog_aliases([current], catalog)
                if (current.get("catalog_alias") != original["catalog_alias"]
                        or current.get("catalog_type") != original["catalog_type"]):
                    raise ValueError(f'The catalog entry for {name} changed. Review the document.')
                items.suggestions(db, record, {"items": {}}, post["kind"], [current])
                if (current.get("match") or {}).get("id") != lid:
                    raise ValueError(f'The QuickBooks match for {name} changed. Review the document.')
        expected[key] = lid
    if pending:
        return False
    post['values']['expected_ids'] = expected
    post['confirmed_items'] = post.pop('waiting_items')
    post['message'] = 'Items confirmed. Waiting for the QuickBooks document receipt.'
    return True
