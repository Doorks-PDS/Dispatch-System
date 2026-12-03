from datetime import date
from hashlib import sha256
import json
from types import SimpleNamespace
from app.services import pds_mail_workspace as workspace
from test_pds_conversation_615 import ctx


def test_mail_uses_employee_identity_scope_dates_and_delivery_confirmation(ctx):
    request,_=ctx
    viewer=request.state.auth_user
    others=[dict(id="other",name="Other dispatcher")]
    request.app.state.users_store=SimpleNamespace(list_users=lambda:[viewer,*others])
    for user,receipt in [(viewer,"test-a"),(others[0],"test-b")]:
        folder=request.app.state.data_dir/"pds_business_mail"/sha256(user["id"].encode()).hexdigest()
        folder.mkdir(parents=True)
        (folder/"history.json").write_text(json.dumps(dict(subject="July invoice inquiry",status="submitted",
            updated_at="2026-08-01T06:00:00Z",provider_id=receipt,to=["billing@example.test"],**{"from":"office@example.test"})))
    day=date(2026,7,31)
    rows=workspace.activity(request,day,day)
    assert len(rows)==2 and {r["staff_name"] for r in rows}=={viewer["name"],"Other dispatcher"}
    assert all(r["sender"]=="office@example.test" and r["status"]=="Accepted by provider" for r in rows)
    assert not workspace.activity(request,date(2026,8,1),date(2026,8,1))
    request.state.auth_role="lead"
    assert [r["staff_id"] for r in workspace.activity(request,day,day)]==[viewer["id"]]
