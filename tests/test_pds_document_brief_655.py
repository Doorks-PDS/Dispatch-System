import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import pds_document_brief as brief, pds_invoice_description as wording


@pytest.fixture
def ctx(tmp_path,monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    (tmp_path/'parts_catalog.json').write_text(json.dumps({'items':[
        dict(id='a',part_number='4040XP',description='Closer',price=150),
        dict(id='b',part_number='CL-320',description='Closer arm',price=80),
        dict(id='c',part_number='XX-3',description='Unpriced arm',price='')]}))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))


def form(key,who,hours,day="2026-12-02",**kw):
    return dict(id=key,technician_name=who,time_onsite_hours=hours,form_date=day,form_kind="completion",**kw)


def test_mixed_visits_use_longest_once_and_actual_parts_only(ctx):
    a=form('1','First',4.5,time_in='09:00',time_out='13:30',parts_used='Van stock used: 2 × Closer [a]',tech_notes='Installed 2x 4040XP.')
    b=form('2','Second',4,parts_used='2x 4040XP',additional_recommendations='Replace CL-320.')
    c=form('3','First',1.25,day='2026-12-03',parts_used='1x XX-3')
    job=dict(id='test',completion_forms=[a,b,c],recommendation_forms=[{'parts_required':'CL-320','time_required':'5 hours'}])
    r=brief.prepare(ctx,job)
    assert [(v['hours'],v['crew']) for v in r['labor']]==[(4.5,True),(1.25,False)]
    assert [(p['Item'],p['quantity'],p['Price']) for p in r['parts']]==[('4040XP',2,150)]
    assert r['days']==2 and any('differ' in x for x in r['warnings']) and any('price missing' in x for x in r['warnings'])
    chosen=brief.prepare(ctx,job,SimpleNamespace(id='2'))
    assert len(chosen['forms'])==1 and chosen['labor']==r['labor'][:1] and chosen['parts']==r['parts']
    assert '4.5 hr' in brief.answer(r,'How long were they on site?',[])


def test_distinct_visits_same_day_and_missing_time(ctx):
    f=form('a','First',None,time_in='9:00 AM',time_out='10:15 AM',visit_id='morning')
    g=form('b','First',None,time_in='13:00',time_out='14:00',visit_id='afternoon')
    h=form('c','Second',None,time_in='14:00',visit_id='afternoon')
    j={'completion_forms':[f,g,h]}
    r=brief.prepare(ctx,j)
    assert {v['visit']:v['hours'] for v in r['labor']}=={'morning':1.25,'afternoon':1}
    assert r['days']==1 and any('missing time' in w for w in r['warnings'])
    with pytest.raises(HTTPException,match='changed'):brief.prepare(ctx,j,SimpleNamespace(id='missing'))


def test_repeated_report_by_one_person_is_single_and_never_duplicates_material(ctx):
    f=form('a','Tech One',2,parts_used='2x 4040XP')
    r=brief.prepare(ctx,dict(completion_forms=[f,dict(f,id='b')]))
    assert r['labor'][0]['crew'] is False and r['labor'][0]['hours']==2
    assert r['parts'][0]['quantity']==2
    assert brief.prepare(ctx,{'completion_forms':[]})['labor']==[]


def test_front_entry_forms_keep_scope_and_use_four_and_a_half_crew_hours(ctx):
    first=form('a','Tech A',4.5,door_type='Herculite Door',door_location='Front entry pair osli left door',
        tech_notes='Arrived on site got access, then took door off and started removing rail.')
    second=form('b','Tech B',4.5,door_type='Herculite Door',door_location='Main entry LSLI herc door',
        tech_notes='We had to wait to get busy entrance closed off then took door off and set it in saw horses to take off top rain which was set in concrete. It took us time to take off rail and all the set concrete in the rail. Then we set up to stand door on even ground and set the door in the fresh rockite and aligned door in new position. We cleaned up the door of the concrete and set the door back up and rested the door until we found good alignment with the side light and its pairing door.')
    job={'completion_forms':[first,second]}
    text=wording.invoice_fallback(job)
    for passage in ('left Herculite door','sawhorses','top rail','old setting cement','fresh Rockite','rehung','adjacent sidelight'):assert passage in text
    for forbidden in ('requires review','herc door Herculite','top rain','9 hours'):assert forbidden not in text
    assert brief.prepare(ctx,job)['labor']==[dict(date='2026-12-02',visit='',hours=4.5,crew=True)]


def test_verified_polish_and_conservative_fallback(monkeypatch):
    from app.services.pds_invoice_wording import polished_copy
    class Response:
        def __init__(self,value):self.value=value
        def raise_for_status(self):pass
        def json(self):return {'output':[{'content':[{'type':'output_text','text':json.dumps(self.value)}]}]}
    import httpx
    monkeypatch.setenv('OPENAI_API_KEY','local-test')
    for ok in (True,False):
        replies=iter([{'paragraphs':[{'opening':'Left door','work':'Reset the rail.'}]},{'supported':ok,'complete':True}])
        monkeypatch.setattr(httpx,'post',lambda *a,**kw:Response(next(replies)))
        result,used=polished_copy({'openings':[{'opening':'Left door','completed_work':['Reset the rail.']}]},
                                  [{'notes':'Reset the rail. '*22}],'Original')
        assert used is ok and (result.endswith('Reset the rail.') if ok else result=='Original')
