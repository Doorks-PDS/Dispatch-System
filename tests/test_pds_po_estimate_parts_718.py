import json

import pytest
from fastapi import HTTPException

from app.routers.pds_purchase_orders import _clean, _order_data
from app.services.pds_po_estimate_parts import approved_parts

JOB = dict(id='a', job_number='1226-24', customer='Customer', approved=True, estimate_number='RE001')
OTHER = dict(JOB, id='b', job_number='1226-25')
PART = dict(id='lock', part_number='L-1', description='Catalog description', supplier='Hardware',
            supplier_rate='24.50', price=115)
LINE = dict(kind='part', code='L-1', qty=3, rate=115, description='Brushed brass lock')
DOC = dict(type='estimate', number='RE001', filename='RE001.pdf', job_id='a',
           customer='Customer', job_number='1226-24', items=[LINE])


def test_link_approval_and_explicit_revocation():
    docs = [DOC, dict(DOC, number='RE002'), dict(DOC, number='RE003', job_id='b'),
            dict(DOC, number='RE004', platform='sdc'), dict(DOC, number='RE005', customer='Old tenant'),
            dict(DOC, number='RE006', job_id=''), dict(DOC, number='RE007', type='invoice')]
    approvals = {'estimate:RE%03d' % i:{'approved':i != 1} for i in range(1, 8)}
    call = lambda jobs: [e['number'] for e in approved_parts(JOB, jobs, docs, approvals, [PART])]
    assert call([JOB, OTHER]) == ['RE002', 'RE006']
    assert call([JOB, OTHER, dict(OTHER, job_number=JOB['job_number'])]) == ['RE002']
    assert [e['number'] for e in approved_parts(JOB, [JOB], docs, {}, [PART])] == ['RE001']


def test_materials_and_quantities_use_only_identified_purchase_costs():
    items = [LINE, dict(LINE, kind='other'), dict(LINE, catalog_part_id='missing'),
             dict(LINE, code='CUSTOM', qty=None), dict(LINE, kind='labor'), dict(LINE, code='FUEL'),
             dict(LINE, kind='service'), dict(LINE, kind='other',code='unknown'),
             dict(LINE, code='CUT', catalog_part_id='service'), dict(LINE, code='DUP')]
    catalog = [PART, dict(PART, id='service', part_number='CUT', item_type='service'),
               dict(PART, id='dup1',part_number='DUP'), dict(PART, id='dup2',part_number='DUP')]
    lines, = approved_parts(JOB, [JOB], [dict(DOC, items=items)], {}, catalog)
    assert [line['index'] for line in lines['lines']] == [0,1,2,3,9]
    assert [line['supplier_rate'] for line in lines['lines']] == ['24.50','24.50',None,None,None]
    assert lines['lines'][0]['description'] == 'Brushed brass lock'
    assert lines['lines'][0]['quantity'] == '3' and lines['lines'][3]['quantity'] is None
    assert '115' not in json.dumps(lines)


def test_large_itemized_po_and_cross_job_rejection():
    def payload(job_id):
        return json.dumps([dict(estimate_source=json.dumps([job_id,'RE001',i]), item='L-1', description='Closer'*10,
                                rate=20, quantity=2) for i in range(55)])
    assert len(payload('b')) > 4000 and _clean({'line_items':payload('b')})['line_items'] == payload('b')
    with pytest.raises(HTTPException, match='another job'):
        _order_data(None, {'line_items':payload('b')}, verified_job=JOB)


def test_preview_checks_access_and_leaves_source_files_untouched(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.routers.pds_purchase_orders import job_estimate_parts
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    state = SimpleNamespace(project_root=tmp_path, data_dir=tmp_path,
                            calendar_store=SimpleNamespace(path=tmp_path/'jobs.json'),
                            documents_store=SimpleNamespace(index_path=tmp_path/'docs.json'),
                            document_approvals_store=SimpleNamespace(path=tmp_path/'approvals.json'))
    for path, obj in [(state.calendar_store.path, {'jobs':[JOB]}),
                      (state.documents_store.index_path, {'items':[DOC]}),
                      (tmp_path/'parts_catalog.json', {'items':[PART]})]:
        path.write_text(json.dumps(obj))
    request = SimpleNamespace(app=SimpleNamespace(state=state), session={'active_platform':'pds'},
                              state=SimpleNamespace(auth_user={'role':'tech'}, auth_role='tech'))
    def snapshot():
        return {p:(p.read_bytes(),p.stat().st_mtime_ns) for p in tmp_path.iterdir() if p.is_file()}
    before = snapshot()
    with pytest.raises(HTTPException) as caught:
        job_estimate_parts('a',request)
    assert caught.value.status_code == 403
    request.state.auth_role = 'office'
    with pytest.raises(HTTPException) as caught:
        job_estimate_parts('a',request)
    assert caught.value.status_code == 403
    request.state.auth_user['role'] = 'office'
    request.session['active_platform'] = 'sdc'
    with pytest.raises(HTTPException) as caught:
        job_estimate_parts('a',request)
    assert caught.value.status_code == 403
    request.session['active_platform'] = 'pds'
    assert job_estimate_parts('a',request)['estimates'][0]['lines'][0]['supplier_rate']=='24.50'
    assert snapshot() == before


def test_standalone_search_lists_verified_job_and_sales_sources_with_location():
    jobs = [{**JOB,'address':'20 Example Lane'}, OTHER]
    sales = {**DOC, 'number':'RE010','job_id':'','job_number':'','service_address':'30 Fixture Court'}
    foreign = {**DOC,'number':'RE011','customer':'Former customer'}
    declined = {**DOC,'number':'RE012'}
    older_decline = {**DOC,'number':'RE014'}
    duplicate = {**DOC,'number':'RE013'}
    docs = [sales,foreign,declined,older_decline,duplicate,duplicate,DOC]
    def search(job):
        return approved_parts(job,jobs,docs,{'estimate:RE012':{'approved':False},'estimate:RE014':{'approved':'no'}},[PART],include_sales=True,all_jobs=not job)
    rows = search(None)
    assert [(r['number'],r['source'],r['address']) for r in rows] == [
        ('RE001','job','20 Example Lane'),('RE010','sales','30 Fixture Court')]
    assert rows[0]['job_id']==JOB['id'] and len(rows[0]['lines'])==1
    assert [r['number'] for r in search(OTHER)] == ['RE010']
