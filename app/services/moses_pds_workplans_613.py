"""Durable office work plans that coordinate reviews without executing actions.

Only persisted drafts and existing action receipts can supply a step result.
No model-provided done flag, arbitrary evidence, background worker or external
send is supported. Steps are rechecked on read, so stale receipts stay visible.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from app.services.moses_pds_document_sources_613 import _guard, _verified_job


KINDS = ('review', 'estimate', 'invoice', 'purchase_order', 'job_update', 'customer_message', 'follow_up')
RESULT_KINDS = ('document_draft', 'job_update', 'job_status', 'document_email', 'schedule_email', 'customer_sms')


def _actor(request):
    _guard(request)
    user = request.state.auth_user
    value = str(user.get('id') or user.get('username') or '') if isinstance(user, dict) else ''
    if not value:
        raise HTTPException(403, 'A signed-in office identity is required')
    return value


def _path(request):
    return Path(request.app.state.data_dir) / 'moses_pds' / 'office_workplans_613.json'


def _now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a+b') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read(path):
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('Invalid plans')
        seen = set()
        for row in rows:
            if (not re.fullmatch(r'[a-f0-9]{32}', str(row.get('id') or ''))
                    or row['id'] in seen or not isinstance(row.get('created_by'), str)
                    or not row['created_by'] or not isinstance(row.get('title'), str)
                    or type(row.get('version')) is not int or row['version'] < 1
                    or not isinstance(row.get('steps'), list) or not 1 <= len(row['steps']) <= 12):
                raise ValueError('Invalid saved work plan')
            seen.add(row['id'])
            step_ids = set()
            for step in row['steps']:
                if (not isinstance(step, dict) or step.get('kind') not in KINDS
                        or not re.fullmatch(r'[a-f0-9]{32}', str(step.get('id') or ''))
                        or step['id'] in step_ids or not isinstance(step.get('title'), str)
                        or not isinstance(step.get('job_id'), str)
                        or not (step.get('result') is None or isinstance(step.get('result'), dict))):
                    raise ValueError('Invalid saved work-plan step')
                step_ids.add(step['id'])
        return rows
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, 'Moses work plans could not be verified; existing data was preserved') from exc


def _write(path, rows):
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temp.open('w', encoding='utf-8') as output:
            json.dump(rows, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temp.unlink(missing_ok=True)


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise HTTPException(422, 'Use the exact saved identifier')
    return value


def _find(rows, plan_id, actor):
    _identifier(plan_id)
    matches = [row for row in rows if row.get('id') == plan_id and row.get('created_by') == actor]
    if len(matches) != 1:
        raise HTTPException(404, 'Saved work plan not found for this office user')
    return matches[0]


def _title(value, maximum=240):
    if not isinstance(value, str) or not 3 <= len(value.strip()) <= maximum:
        raise HTTPException(422, 'Provide a short title of 3–240 characters')
    return ' '.join(value.split())


def _card(request, row, *, refresh=True):
    plan = {key: copy.deepcopy(row.get(key)) for key in
            ('id', 'title', 'version', 'state', 'steps', 'created_at', 'updated_at')}
    if refresh:
        for step in plan['steps']:
            result = step.get('result')
            if not result:
                continue
            try:
                verified = _verify_result(request, step, result['kind'], result['id'])
                step['result'] = verified
                step['status'] = verified['step_status']
            except (HTTPException, KeyError, TypeError):
                step['status'] = 'needs_review'
                step['result'] = {'kind': result.get('kind'), 'id': result.get('id'),
                                  'verified': False, 'note': 'Saved result is no longer available or needs review'}
    plan['external_execution'] = False
    plan['note'] = 'This is an office review plan. Saved drafts and approval receipts do not schedule or execute future work.'
    return plan


def _record(request, plan):
    cards = getattr(request.state, 'moses_work_plans', None)
    if not isinstance(cards, list):
        cards = []
        request.state.moses_work_plans = cards
    cards[:] = [item for item in cards if item.get('id') != plan['id']]
    cards.append(plan)


def create_plan(request, title, steps):
    actor = _actor(request)
    title = _title(title)
    if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
        raise HTTPException(422, 'A work plan needs 1–12 review steps')
    clean = []
    for step in steps:
        if not isinstance(step, dict) or set(step) - {'title', 'kind', 'job_id'} or step.get('kind') not in KINDS:
            raise HTTPException(422, 'Unsupported work-plan step')
        job_id = step.get('job_id', '')
        if not isinstance(job_id, str) or len(job_id) > 80:
            raise HTTPException(422, 'Invalid job identifier')
        if job_id:
            _verified_job(request, {'id': job_id})
        clean.append({'title': _title(step.get('title')), 'kind': step['kind'], 'job_id': job_id})
    fingerprint = hashlib.sha256(json.dumps([actor, title, clean], sort_keys=True).encode()).hexdigest()
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        existing = next((row for row in rows if row.get('fingerprint') == fingerprint and row.get('created_by') == actor), None)
        if existing:
            plan = _card(request, existing)
            _record(request, plan)
            return {'workspace': 'pds', 'plan': plan, 'created': False, 'executed': False}
        if sum(row.get('created_by') == actor for row in rows) >= 200:
            raise HTTPException(409, 'Review existing work plans before creating more')
        stamp = _now()
        row = {'id': uuid.uuid4().hex, 'title': title, 'version': 1, 'state': 'open',
               'created_by': actor, 'created_at': stamp, 'updated_at': stamp, 'fingerprint': fingerprint,
               'steps': [{**step, 'id': uuid.uuid4().hex, 'status': 'needs_review', 'result': None} for step in clean]}
        rows.append(row)
        _write(path, rows)
    plan = _card(request, row)
    _record(request, plan)
    return {'workspace': 'pds', 'plan': plan, 'created': True, 'executed': False}


def list_plans(request):
    actor = _actor(request)
    path = _path(request)
    if not path.is_file():
        return {'workspace': 'pds', 'items': [], 'count': 0, 'read_only': True}
    rows = [row for row in _read(path) if row.get('created_by') == actor]
    return {'workspace': 'pds', 'items': [_card(request, row) for row in rows[-50:][::-1]],
            'count': len(rows), 'limited_to': 50, 'read_only': True}


def get_plan(request, plan_id):
    actor = _actor(request)
    return {'workspace': 'pds', 'plan': _card(request, _find(_read(_path(request)), plan_id, actor)),
            'read_only': True}


def _sqlite_receipt(path, result_id):
    if not path.is_file():
        raise HTTPException(404, 'Saved message approval was not found')
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute('SELECT id,job_id,status FROM proposals WHERE id=?', (result_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, 'Saved message approval was not found')
        return dict(row)
    except sqlite3.Error as exc:
        raise HTTPException(503, 'Saved message status could not be verified') from exc


def _verify_result(request, step, result_kind, result_id):
    _actor(request)
    _identifier(result_id)
    if result_kind not in RESULT_KINDS:
        raise HTTPException(422, 'Only a saved document draft or supported action receipt may be attached')
    job_id, state, note = '', '', ''
    if result_kind == 'document_draft':
        from app.services.moses_pds_document_drafts_613 import get_draft
        draft = get_draft(request, result_id)['draft']
        if step['kind'] not in ('review', 'follow_up', draft.get('document_type')):
            raise HTTPException(409, 'Draft type does not match this step')
        job_id = draft.get('job_id') or ''
        state = draft.get('state') or 'unknown'
        saved_document = draft.get('saved_document')
        filed = state == 'filed' and isinstance(saved_document, dict) and saved_document.get('verified') is True
        status = 'document_saved' if filed else 'needs_review' if state in ('archived', 'discarded', 'filed') else 'draft_saved'
        note = ('Official document saved; customer delivery needs separate verification.' if filed else
                'Editable draft saved; no official document was numbered or sent.' if state != 'filed' else
                'Saved document link needs review; the official document could not be verified.')
        outcome = {'missing_fields': draft.get('missing_fields', [])}
        if filed:
            outcome['saved_document'] = {key: saved_document.get(key) for key in
                                         ('id', 'number', 'document_type', 'job_id', 'verified')}
    elif result_kind == 'job_update':
        if step['kind'] not in ('job_update', 'review', 'follow_up'):
            raise HTTPException(409, 'A job-update result does not match this step')
        from app.services.moses_pds_job_actions_613 import get_proposal
        saved = get_proposal(request, result_id)
        proposal = saved['proposal']
        job_id, state = proposal.get('record_id') or '', proposal.get('state') or 'unknown'
        receipt = proposal.get('receipt')
        executed = (saved.get('executed') is True and isinstance(receipt, dict)
                    and receipt.get('executed') is True and receipt.get('state') == 'executed'
                    and receipt.get('proposal_id') == result_id and receipt.get('record_id') == job_id)
        status = 'execution_recorded' if executed else 'awaiting_approval' if state == 'pending' else 'needs_review'
        note = ('Saved job-change receipt records execution. Check the current ticket for later edits.' if executed else
                'Job change requires the saved proposal’s separate office approval.')
        outcome = {'executed': executed}
    elif result_kind == 'job_status':
        if step['kind'] not in ('job_update', 'review', 'follow_up'):
            raise HTTPException(409, 'A job-status result does not match this step')
        from app.services.moses_butler_flow import receipt
        from app.services.moses_pds_office_613 import _rows
        jobs = _rows(request, 'jobs')
        if jobs is None:
            raise HTTPException(503, 'Saved jobs unavailable')
        readonly_store = SimpleNamespace(get_job=lambda jid: next((row for row in jobs if row.get('id') == jid), None))
        proxy = SimpleNamespace(state=request.state, session=request.session,
            app=SimpleNamespace(state=SimpleNamespace(data_dir=request.app.state.data_dir, calendar_store=readonly_store)))
        saved = receipt(proxy, 'job_status', result_id)
        job_id, state = saved.get('record_id') or '', saved.get('state') or 'unknown'
        status = ('execution_recorded' if saved.get('executed') and not saved.get('requires_manual_review')
                  else 'awaiting_approval' if saved.get('approval_required') else 'needs_review')
        note = saved.get('note') or 'Check the saved approval receipt.'
        outcome = {'executed': saved.get('executed') is True}
    else:
        if step['kind'] not in ('customer_message', 'follow_up', 'review'):
            raise HTTPException(409, 'A customer-message result does not match this step')
        root = Path(request.app.state.data_dir)
        if result_kind == 'document_email':
            from app.services.moses_pds_document_email import _guard as mail_guard, _load
            mail_guard(request)
            matches = [row for row in _load(root / 'moses_pds_document_delivery_actions.json') if row.get('id') == result_id]
            if len(matches) != 1:
                raise HTTPException(404, 'Saved document-mail approval was not found')
            saved = matches[0]
            job_id, state = saved.get('snapshot', {}).get('job_id') or '', saved.get('state') or 'unknown'
        else:
            path = (root / 'pds_sms' / 'send_approvals.sqlite3' if result_kind == 'customer_sms'
                    else root / 'pds_schedule_notifications' / 'approvals.sqlite3')
            saved = _sqlite_receipt(path, result_id)
            job_id, state = saved['job_id'], saved['status']
        status = ('execution_recorded' if state in ('sent', 'submitted', 'delivered')
                  else 'awaiting_approval' if state in ('pending', 'needs_review') else 'needs_review')
        note = ('Saved status is ' + state + '. Provider acceptance does not establish customer delivery or reading.')
        outcome = {'saved_message_status': state, 'delivered': state == 'delivered'}
    if step.get('job_id') and job_id != step['job_id']:
        raise HTTPException(409, 'Saved result belongs to a different job')
    return {'kind': result_kind, 'id': result_id, 'job_id': job_id, 'state': state,
            'verified': True, 'step_status': status, 'note': note, **outcome}


def attach_result(request, plan_id, version, step_id, result_kind, result_id):
    actor = _actor(request)
    _identifier(step_id)
    if type(version) is not int or version < 1:
        raise HTTPException(422, 'Current plan version required')
    path = _path(request)
    with _lock(path):
        rows = _read(path)
        plan = _find(rows, plan_id, actor)
        if plan['version'] != version:
            raise HTTPException(409, 'Work plan changed; reopen it before adding a result')
        step = next((item for item in plan['steps'] if item['id'] == step_id), None)
        if step is None:
            raise HTTPException(404, 'Saved work-plan step not found')
        result = _verify_result(request, step, result_kind, result_id)
        step['result'] = result
        step['status'] = result['step_status']
        if not step.get('job_id') and result.get('job_id'):
            step['job_id'] = result['job_id']
        plan['version'] += 1
        plan['updated_at'] = _now()
        _write(path, rows)
    public = _card(request, plan)
    _record(request, public)
    return {'workspace': 'pds', 'plan': public, 'saved': True, 'executed': False}
