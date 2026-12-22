"""Private, revision-safe cross-hub shortcuts in real chat turns and platform settings."""
from uuid import uuid4

import pytest
from fastapi import Response, HTTPException

from app.routers import platform_layout as layouts, doorks_assistant as chat
from app.services import workspace_editor_chat as editor
from app.services.workspace_tabs import GROUP, PRESETS, MODULES
from test_pds_conversation_615 import ctx


def talk(req):
    history=[]
    thread=uuid4().hex
    def ask(message):
        arguments=(dict(saved_thread=thread,saved_turn=uuid4().hex) if req.session['active_platform']=='sdc'
                   else dict(history=history[-10:],task_context=dict(thread=thread,turn=uuid4().hex,version=0)))
        answer=chat.saved_chat(chat.Message(message=message,**arguments),req)
        history.extend([dict(role="user",content=message),dict(role="assistant",content=answer["answer"])])
        return answer
    return ask


def save(req, action):
    return layouts.publish(req.session["active_platform"],req,layouts.Edit(
        page=action["group"],revision=action["revision"],layout=action["proposal"]))


def nav(reply):
    assert reply["read_only"] and reply["navigation"][0]["group"]==GROUP
    return reply["navigation"][0]


@pytest.mark.parametrize('platform,start,extra,top',[
    ('sdc','Atlas, make a workspace tab called Studio with learning modules, products and software inquiries','course setup','Learning settings'),
    ('pds','Moses, please create a tab called Studio with purchase orders, parts and inventory','AP','Accounts Payable')
])
def test_private_tab_followup_approval_history_and_stale_draft(ctx,platform,start,extra,top):
    req,_=ctx
    req.session["active_platform"]=platform
    send=talk(req)
    first=nav(send(start))
    assert first['board']=='Studio'
    assert len(first['proposal']['boards'][0]['cards'])==3
    assert nav(send('Also add '+extra))['proposal']['boards'][0]['cards'][-1]['key']==top
    assert nav(send('Move '+extra+' first'))['proposal']['boards'][0]['cards'][0]['key']==top
    draft=nav(send('Actually, call it Operations'))
    assert draft['board']=='Operations'
    assert layouts.get_layout(platform, req, Response())['layout']=={}
    assert save(req,draft)['revision']==1
    assert 'proposal' not in nav(send('Remove '+extra))
    with pytest.raises(HTTPException) as stale:
        save(req,first)
    assert stale.value.status_code==409
    opened=nav(send("Open the Operations tab"))
    assert opened["open_tab"]=="Operations" and 'proposal' not in opened
    changed=nav(send('Remove '+extra+' from the Operations tab'))
    assert len(changed['proposal']['boards'][0]['cards'])==3
    save(req,changed)
    restored=layouts.revert(platform,req,layouts.Restore(revision=2,restore=1))
    assert restored['layout'][GROUP]['boards'][0]['cards'][0]['key']==top
    req.session["active_platform"]='sdc' if platform=='pds' else 'pds'
    assert layouts.get_layout(req.session["active_platform"],req,Response())['layout']=={}


@pytest.mark.parametrize("platform",["sdc","pds"])
def test_template_and_private_access_boundaries(ctx,platform):
    req,_=ctx
    req.session["active_platform"]=platform
    def ask(text, history=None):
        return editor.handle(req,chat.Message(message=text, history=history or []))
    for name, keys in PRESETS[platform].items():
        reply=ask("Create a tab for "+name)
        draft=nav(reply)
        assert [c["key"] for c in draft["proposal"]["boards"][-1]["cards"]]==keys
        save(req,draft)
        assert 'proposal' not in nav(ask("Create a tab for "+name))
    foreign=next(x for x in MODULES["pds" if platform=="sdc" else "sdc"] if x not in MODULES[platform])
    for invalid in [foreign, 'Missing tool', 'https://example.test', 'delete jobs', 'payroll PIN', 'Invoices and bypass login']:
        assert 'proposal' not in nav(ask('Build a tab named Desk with '+invalid))
    saved=layouts.get_layout(platform,req,Response())
    assert len(saved["layout"][GROUP]["boards"])==len(PRESETS[platform])
    draft=nav(ask("Add a new tab called My desk with invoices and customers"))
    draft["proposal"]["boards"][-1]["cards"][0]["key"]=foreign
    with pytest.raises(HTTPException) as unknown:
        save(req,draft)
    assert unknown.value.status_code==422
    req.state.auth_role="office"
    assert ask('Create a tab named Unauthorized with Invoices') is None
    with pytest.raises(HTTPException) as denied:
        save(req,draft)
    assert denied.value.status_code==403
    if platform=="pds":
        visible=layouts.get_layout(platform, req, Response())
        assert GROUP not in visible["layout"] and not visible["tab_templates"]


def test_tab_shortcuts_are_isolated_from_other_intents(ctx):
    req,_=ctx
    first=editor.handle(req,chat.Message(message='Make a workspace tab called Trip with invoices and estimates'))
    assert len(nav(first)['proposal']['boards'])==1
    previous=[dict(role="assistant",content=first["answer"])]
    for text in ('Send these now','yes','go ahead','I want to update the payroll PIN','New work order for a broken door'):
        assert editor.handle(req,chat.Message(message=text,history=previous)) is None
    req.session['active_platform']='sdc'
    assert editor.handle(req,chat.Message(message='Also add Suppliers',history=previous)) is None


@pytest.mark.parametrize("prompt",["How do I create a new tab?", "Can I edit my workspace pages?", "Show our sidebar tabs"])
def test_editor_discovery(ctx,prompt):
    req,_=ctx
    answer=editor.handle(req,chat.Message(message=prompt))
    assert 'proposal' not in nav(answer)
    assert 'Purchasing' in answer['editor_preview']


def test_ordinary_navigation_is_not_diverted_into_tab_editor(ctx):
    req,_=ctx
    assert editor.handle(req,chat.Message(message='Open the payroll tab')) is None
    assert editor.handle(req,chat.Message(message='Open the sales tax tab')) is None
    assert editor.handle(req,chat.Message(message='Sketch a storefront page for a bakery')) is None


@pytest.mark.parametrize("platform",["pds","sdc"])
def test_name_first_tools_later_and_no_silent_fallback(ctx,platform):
    req,_=ctx
    req.session['active_platform']=platform
    send=talk(req)
    first=nav(send("Please create a new Outreach tab"))
    assert first["board"]=="Outreach"
    assert not first["proposal"]["boards"][0]["cards"]
    filled=nav(send("Add customers, estimates and invoices"))
    assert filled["board"]=="Outreach"
    assert [c["key"] for c in filled["proposal"]["boards"][0]["cards"]]==["Customers","Estimates","Invoices"]
    assert layouts.get_layout(platform,req,Response())["revision"]==0
    assert save(req,filled)["revision"]==1
    assert 'proposal' not in nav(send("Create a tab with customers and a tool that does not exist"))
