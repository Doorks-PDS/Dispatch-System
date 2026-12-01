"""PDS employee email directory and explicit, non-destructive default review.

Reads never initialize or repair an employee/login store. The office may fill
uniquely identified blank employee emails, or edit one email after reviewing its
current value. No login identity, name, role, credential or email is rewritten.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from fastapi import HTTPException

from app.services.moses_delivery import _email
from app.services.employees_store import employee_transaction


PROVIDED_EMAILS = (
    ('Jason Brewster', ('Jason Brewster',), 'jason@prioritydoors.com'),
    ('David / Dave Cresswell', ('David Cresswell', 'Dave Cresswell'), 'service@prioritydoors.com'),
    ('Nicholas Serrano', ('Nicholas Serrano',), 'estimates@prioritydoors.com'),
    ('Stephen / Steven Carpenter', ('Stephen Carpenter', 'Steven Carpenter'), 'steve@prioritydoors.com'),
    ('Drew Watson', ('Drew Watson',), 'drew@prioritydoors.com'),
    ('Aurelio Valvez', ('Aurelio Valvez',), 'aurelio@prioritydoors.com'),
    ('Victoria Williamson', ('Victoria Williamson',), 'office@prioritydoors.com'),
    ('Caleb', ('Caleb',), 'caleb@prioritydoors.com'),
    ('Richard Ebert', ('Richard Ebert',), 'richard@prioritydoors.com'),
)


def _guard(request, *, edit=False):
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in to use the employee email directory')
    role = getattr(request.state, 'auth_role', None)
    allowed = ('office_admin',) if edit else ('office_admin', 'office', 'lead', 'tech')
    if request.session.get('active_platform') != 'pds' or role not in allowed:
        raise HTTPException(403, 'PDS office administrator access required' if edit else 'PDS employee access required')


def _name(value):
    return ' '.join(str(value or '').split()).casefold()


def _canonical(value):
    key = _name(value)
    for _, aliases, _ in PROVIDED_EMAILS:
        if len(aliases) > 1 and key in {_name(alias) for alias in aliases}:
            return _name(aliases[0])
    return key


def _valid_email(value):
    if not isinstance(value, str):
        return ''
    address = value.strip()
    if (not address or len(address) > 254 or _email(address) != address
            or re.search(r'[\s<>;,\x00-\x1f\x7f-\uffff]', address)):
        return ''
    return address


def _read_store(store, label):
    if store is None:
        return {'items': []}
    path = getattr(store, 'path', None)
    if path is not None:
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(503, label + ' cannot be read; review Employee Settings') from exc
        if (not isinstance(data, dict) or not isinstance(data.get('items'), list)
                or any(not isinstance(row, dict) for row in data['items'])):
            raise HTTPException(503, label + ' is invalid; review Employee Settings')
        return data
    # Pathless in-memory adapters are supported; production stores use the
    # strict file path above because their list methods can write on reads.
    method = getattr(store, 'list', None) or getattr(store, 'list_users', None)
    if not callable(method):
        return {'items': []}
    rows = method()
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(503, label + ' is invalid')
    return {'items': rows}


def _active(row):
    return row.get('active') is not False and str(row.get('status', 'Active')).casefold() == 'active'


def _state(request):
    store = getattr(request.app.state, 'employees_store', None)
    payload = _read_store(store, 'Employee directory')
    users = _read_store(getattr(request.app.state, 'users_store', None), 'Login directory')['items']
    employees = payload['items']
    records = []
    for employee in employees:
        emp_id = str(employee.get('id') or '')
        name = str(employee.get('name') or '').strip()
        if not emp_id or not name:
            continue
        same_ids = [e for e in employees if str(e.get('id') or '') == emp_id]
        same_names = [e for e in employees if _canonical(e.get('name')) == _canonical(name)]
        explicit = str(employee.get('login_user_id') or '')
        matches = [u for u in users if (str(u.get('id') or '') == explicit if explicit
                   else _canonical(u.get('name') or u.get('username')) == _canonical(name))]
        linked = matches[0] if len(matches) == 1 and len(same_names) == 1 else None
        saved = str(employee.get('email') or '').strip()
        login_email = str(linked.get('email') or '').strip() if linked else ''
        email = _valid_email(saved) if saved else _valid_email(login_email)
        issue = ''
        if len(same_ids) != 1:
            email, issue = '', 'Duplicate employee ID; review the employee records.'
        elif saved and not _valid_email(saved):
            issue = 'Saved email is invalid; review it before using it.'
        elif saved and login_email and saved.casefold() != login_email.casefold():
            issue = 'Employee and login emails differ. The employee email is used; neither was changed.'
        elif not saved and len(matches) > 1:
            issue = 'More than one login matches this employee; no login email was selected.'
        active = _active(employee) and (linked is None or _active(linked))
        records.append({'id': emp_id, 'name': name, 'role': str(employee.get('role') or ''),
                        'email': email, 'saved_email': saved, 'login_email': login_email,
                        'source': 'employee' if saved else 'linked_login' if email else '',
                        'active': active, 'issue': issue, 'editable': len(same_ids) == 1})
    records.sort(key=lambda row: (_name(row['name']), row['id']))
    # Hash only the fields relevant to matching and the intended email write.
    fingerprint = hashlib.sha256(json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    suggestions = []
    for display, aliases, email in PROVIDED_EMAILS:
        keys = {_name(alias) for alias in aliases}
        matched = [row for row in records if (_name(row['name']).split()[0] == 'caleb'
                   if display == 'Caleb' else _name(row['name']) in keys)]
        suggestion = {'name': display, 'email': email, 'employee_id': '',
                      'matches': [{'id': row['id'], 'name': row['name']} for row in matched]}
        if len(matched) != 1:
            suggestion.update(state='ambiguous' if matched else 'unmatched',
                message='Choose the correct employee below; no email will be filled automatically.')
        else:
            row = matched[0]
            suggestion['employee_id'] = row['id']
            suggestion['employee_name'] = row['name']
            if not row['editable'] or not row['active']:
                suggestion.update(state='review', message='This employee record requires review before an email can be filled.')
            elif row['saved_email']:
                suggestion.update(state='already_saved' if row['saved_email'].casefold() == email.casefold() else 'different',
                    message='Already saved.' if row['saved_email'].casefold() == email.casefold() else 'A different employee email is saved; it will be preserved.')
            elif row['issue'] or (row['login_email'] and row['login_email'].casefold() != email.casefold()):
                suggestion.update(state='different', message='A different or ambiguous login email needs review; nothing will be overwritten.')
            else:
                suggestion.update(state='ready', message='Unique employee match with a blank employee email.')
        suggestions.append(suggestion)
    return store, payload, records, suggestions, fingerprint


def directory(request, *, review=False):
    _guard(request, edit=review)
    _, _, records, suggestions, fingerprint = _state(request)
    items = [{'employee_id': row['id'], 'name': row['name'], 'email': row['email'],
              'label': row['name'] + ' · Staff', 'source': row['source']}
             for row in records if row['active'] and row['email']]
    result = {'workspace': 'pds', 'items': items, 'count': len(items)}
    if review:
        result.update(records=records, suggestions=suggestions, fingerprint=fingerprint,
                      ready_count=sum(s['state'] == 'ready' for s in suggestions))
    return result


@contextmanager
def _locked_store(request):
    store = getattr(request.app.state, 'employees_store', None)
    raw_path = getattr(store, 'path', None)
    if not raw_path or not callable(getattr(store, '_save', None)):
        raise HTTPException(503, 'Employee directory is not available for editing')
    path = Path(raw_path)
    with employee_transaction(path):
        if not path.is_file():
            raise HTTPException(503, 'Employee directory is missing; no file was created')
        yield


def apply_provided(request, fingerprint):
    _guard(request, edit=True)
    with _locked_store(request):
        store, payload, _, suggestions, current = _state(request)
        if not isinstance(fingerprint, str) or fingerprint != current:
            raise HTTPException(409, 'The employee directory changed. Refresh and review before applying emails.')
        updates = {row['employee_id']: row['email'] for row in suggestions if row['state'] == 'ready'}
        changed = []
        for item in payload['items']:
            emp_id = str(item.get('id') or '')
            if emp_id in updates:
                item['email'] = updates[emp_id]
                item['updated_at'] = datetime.now(timezone.utc).isoformat()
                changed.append({'employee_id': emp_id, 'name': str(item.get('name') or ''), 'email': item['email']})
        if changed:
            store._save(payload)
    return {'ok': True, 'updated': changed, 'count': len(changed), 'sent': False}


def update_email(request, employee_id, email, expected_email):
    _guard(request, edit=True)
    if not isinstance(email, str) or (email.strip() and not _valid_email(email)):
        raise HTTPException(422, 'Enter one valid employee email address, or leave it blank')
    with _locked_store(request):
        store, payload, _, _, _ = _state(request)
        matches = [row for row in payload['items'] if str(row.get('id') or '') == str(employee_id)]
        if len(matches) != 1:
            raise HTTPException(409 if matches else 404, 'Employee record must be uniquely identified')
        row = matches[0]
        if str(row.get('email') or '').strip() != expected_email:
            raise HTTPException(409, 'This employee email changed. Refresh and review the saved address.')
        row['email'] = email.strip()
        row['updated_at'] = datetime.now(timezone.utc).isoformat()
        store._save(payload)
    return {'ok': True, 'employee_id': str(employee_id), 'email': email.strip(), 'sent': False}
