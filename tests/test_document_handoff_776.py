from app.services.pds_document_brief import form_parts,proposed_lines
from app.services.pds_technical_library import _catalog
from app.routers.documents import generate_description_from_data
from test_pds_document_brief_655 import ctx
import pytest


@pytest.mark.parametrize('note',["We installed 4040XP. It didn't fit. Took it back off.",
                                 "Test-fitted 4040XP. Returned it to van stock.",
                                 "Installed 4040XP supplied by the customer.",
                                 "The customer installed 4040XP before the visit.",
                                 "Attempted to install 4040XP but could not fit it."])
def test_attempted_hardware_not_billed(ctx,note):
    assert not form_parts(dict(tech_notes=note),_catalog(ctx))[1]


def test_planned_work_in_description_with_used_part(ctx):
    form=dict(tech_notes='Installed one CL-320. Recommend installing 2 4040XP.',time_required='90 minutes · two techs')
    planned=proposed_lines(ctx,[form,dict(form)])
    assert [(row['code'],row['qty']) for row in planned['parts']]==[('4040XP',2)]
    assert planned['labor']=={'crew':True,'hours':1.5}
    assert form_parts(form,_catalog(ctx))[1]=={'b':1}


def test_ambiguous_return_scope_is_reviewable(ctx):
    form=dict(tech_notes='Found the door closer was broken.',parts_required='4040XP or CL-320',time_required='1-3 hours')
    assert not proposed_lines(ctx,[form])['parts']
    assert proposed_lines(ctx,[form])['warnings']
    text=generate_description_from_data({'type':'estimate','completion_forms':[dict(tech_notes=form['tech_notes'])]})
    assert 'broken' in text and 'inspect' in text.lower() and 'replace' not in text.lower()


def test_replacement_prices_the_new_model_and_respects_timing(ctx):
    catalog=_catalog(ctx)
    past='We replaced the failed CL-320 with two new 4040XP closers.'
    future='Recommend replacing the failed CL-320 with two new 4040XP closers.'
    assert form_parts(dict(tech_notes=past),catalog)[1]=={'a':2}
    assert not form_parts(dict(tech_notes=future),catalog)[1]
    assert not form_parts(dict(tech_notes='Replaced the CL-320 with the original 4040XP.'),catalog)[1]
    assert not form_parts(dict(tech_notes="We replaced the CL-320 with 4040XP. It didn't fit."),catalog)[1]
    assert not form_parts(dict(tech_notes='Customer replaced the CL-320 with 4040XP.'),catalog)[1]
    parts=proposed_lines(ctx,[dict(recommendations=future)])['parts']
    assert [(part['code'],part['qty']) for part in parts]==[('4040XP',2)]
