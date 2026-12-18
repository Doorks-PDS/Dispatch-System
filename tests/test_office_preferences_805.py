"""Admin-mediated draft guidance, scoped to the current workspace."""
from types import SimpleNamespace as NS

from fastapi import HTTPException,Response
from pydantic import ValidationError
import pytest

from app.routers import platform_layout as api
from app.services import office_preferences as prefs, workspace_editor_chat as chat, reply_windows


@pytest.fixture(params=["pds","sdc"])
def office(request,tmp_path):
    return NS(session=dict(active_platform=request.param),app=NS(state=NS(data_dir=tmp_path)),
              state=NS(auth_user=dict(id="owner"),auth_role="office_admin")),request.param


def test_chat_preview_follow_up_save_restore(office):
    req,p=office
    initial=api.preference_read(p,req,Response())
    first=chat.handle(req,NS(message="Set scheduling lead time to five days"))
    assert first["navigation"][0]["proposal"]["values"]["lead_days"]==5
    second=chat.handle(req,NS(message="Actually make that a week",
                              history=[dict(role="assistant",content=first["answer"])]))
    proposal=second["navigation"][0]["proposal"]
    assert proposal["values"]["lead_days"]==7
    assert api.preference_read(p,req,Response())==initial
    assert chat.handle(req,NS(message="Actually make that six")) is None
    api.preference_edit(p,req,api.PreferenceEdit(**proposal))
    assert "week" in reply_windows.question(req,p)
    with pytest.raises(HTTPException) as conflict:
        api.preference_edit(p,req,api.PreferenceEdit(**proposal))
    assert conflict.value.status_code==409
    assert prefs.scheduling(req, "sdc" if p=="pds" else "pds")==prefs.DEFAULTS
    assert api.preference_version(p,req,0)["data"]==initial["values"]
    assert api.preference_restore(p,req,api.Restore(revision=1,restore=0))==dict(revision=2,values=initial["values"])


def test_controlled_wording_and_scope(office):
    req,p=office
    result=chat.handle(req,NS(message="Disable morning preference and enable learned reply style"))
    proposal=result["navigation"][0]["proposal"]
    assert proposal["values"]==dict(lead_days=3,prefers_mornings=False,adapt_style=True)
    api.preference_edit(p,req,api.PreferenceEdit(**proposal))
    assert "morning" not in reply_windows.question(req,p)
    assert not prefs.propose(req,p,"The customer would prefer mornings for this job",[])
    assert not prefs.propose(req,p,"Actually make that six",[dict(role="assistant",content="Unrelated question")])
    assert not prefs.propose(req,p,"Make that six",[dict(role="assistant",content="Review the draft preferences for OTHER. Scheduling lead time")])
    assert not prefs.propose(req,p,"Turn that invoice into a scheduling draft",[])


@pytest.mark.parametrize("values",[dict(lead_days=0),dict(lead_days=15),dict(lead_days="7"),
                                  dict(adapt_style="false"),dict(auto_send=True),dict(prefers_mornings=2)])
def test_invalid_preferences(values):
    with pytest.raises(ValidationError):
        api.PreferenceEdit(revision=0,values=values)


@pytest.mark.parametrize("role",["tech","office","lead","hybrid"])
def test_access(office,role):
    req,p=office
    req.state.auth_role=role
    assert chat.handle(req,NS(message="Open draft preferences")) is None
    for action in (lambda: api.preference_read(p,req,Response()),
                   lambda: api.preference_edit(p,req,api.PreferenceEdit(revision=0,values={})),
                   lambda: api.preference_versions(p,req),
                   lambda: api.preference_restore(p,req,api.Restore(revision=0,restore=0))):
        with pytest.raises(HTTPException) as exc:
            action()
        assert exc.value.status_code==403
