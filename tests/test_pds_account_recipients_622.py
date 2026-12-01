import json
from app.services.pds_account_recipients import directory
from test_pds_staff_email_613 import roster


def test_recipient_suggestions_include_login_only_admin_and_follow_account_edits(tmp_path):
    rows = [{'id':'employee','name':'Office Worker','email':'stale@example.test'}]
    accounts = [
        {'id':'staff','role':'office','name':'Office Worker','email':'office@example.test'},
        {'id':'administrator','role':'office_admin','name':'Office Admin','email':'Admin@example.test'},
        {'id':'duplicate','role':'lead','name':'Same mailbox','email':'admin@example.test'},
        {'id':'x','role':'tech','name':'Former tech','email':'disabled@example.test','active':False},
        {'id':'p','role':'customer','name':'Client','email':'external@example.test'},
    ]
    req, _, logins = roster(tmp_path, rows, accounts)
    assert [r['email'] for r in directory(req)['items']] == ['Admin@example.test','office@example.test']
    data=json.loads(logins.path.read_text());data['items'][0]['email']='new@example.test';logins._save(data)
    assert any(row['email']=='new@example.test' for row in directory(req)['items'])
