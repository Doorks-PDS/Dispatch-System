"""Office setup and QBWC SOAP exchange with simulated Desktop responses."""
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.routers.pds_quickbooks_bridge import router
from app.services import pds_qbwc as qbwc

BASE = '/pds-quickbooks/desktop'
FILE = r'\\office\Books Data\Contractor Inc.QBW'
SERVER_FILE = r'D:\Books Data\Contractor Inc.QBW'


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv('DOORKS_SESSION_SECRET', 'office-test-session-secret-for-local-use')
    monkeypatch.setenv('RENDER_EXTERNAL_URL', 'https://office.example.test')
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION', 'desktop')
    monkeypatch.delenv('PDS_QBWC_PUBLIC_URL', raising=False)
    app = FastAPI()
    app.state.data_dir = tmp_path

    @app.middleware('http')
    async def users(request: Request, call_next):
        role = request.headers.get('office-role', '')
        request.state.auth_user = {'id': 'test-user'} if role else None
        request.state.auth_role = role
        request.scope['session'] = {'active_platform': request.headers.get('workspace', 'pds')}
        return await call_next(request)

    app.include_router(router)
    return TestClient(app, headers={'office-role':'office_admin'})


def rpc(client, method, **args):
    envelope = ET.Element('{%s}Envelope' % qbwc.SOAP)
    body = ET.SubElement(envelope, '{%s}Body' % qbwc.SOAP)
    call = ET.SubElement(body, method, {'xmlns':qbwc.INTUIT})
    for key, value in args.items():
        ET.SubElement(call, key).text = value
    result = client.post(BASE+'/service', content=ET.tostring(envelope),
                         headers={'Content-Type':'text/xml; charset=utf-8', 'office-role':'',
                                  'SOAPAction':'"' + qbwc.INTUIT + method + '"'})
    assert result.status_code == 200
    operation = ET.fromstring(result.content).find('{%s}Body' % qbwc.SOAP)[0]
    assert operation.tag == '{%s}%sResponse' % (qbwc.INTUIT, method)
    value = operation[0]
    assert value.tag == '{%s}%sResult' % (qbwc.INTUIT, method)
    if method == 'authenticate':
        return [v.text or '' for v in value.findall('{%s}string' % qbwc.INTUIT)]
    return value.text or ''


def setup(client):
    result = client.post(BASE+'/pair', json={'company_file':FILE})
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    password = result.json()['password']
    file = client.get(BASE+'/company.qwc')
    assert file.status_code == 200 and '.qwc' in file.headers['content-disposition']
    root = ET.fromstring(file.content)
    assert root.tag == 'QBWCXML'
    assert root.findtext('IsReadOnly') == 'false'  # QBWC must register its FileID.
    assert root.findtext('PersonalDataPref') == 'pdpNotNeeded'
    assert root.findtext('AppURL') == 'https://office.example.test'+BASE+'/service'
    assert password not in file.text and FILE not in file.text
    return {'strUserName':root.findtext('UserName'), 'strPassword':password}


def result_xml(name='Contractor & Company', code='0', request_id='1'):
    doc = ET.Element('QBXML')
    row = ET.SubElement(ET.SubElement(doc,'QBXMLMsgsRs'),'CompanyQueryRs',
                        statusCode=code, requestID=request_id)
    ret = ET.SubElement(row,'CompanyRet')
    ET.SubElement(ret,'CompanyName').text = name
    return ET.tostring(doc, encoding='unicode')


def desktop_status(client):
    return client.get('/pds-quickbooks/status').json()['desktop']


def test_registration_can_check_certificate_at_profile_url(client, tmp_path):
    setup(client)
    profile = ET.fromstring(client.get(BASE + '/company.qwc').content)
    path = urlsplit(profile.findtext('AppURL')).path
    pairing = tmp_path / 'pds_quickbooks_desktop.json'
    saved = pairing.read_bytes()
    guest = {'office-role': ''}
    probe = client.get(path, headers=guest, follow_redirects=False)
    assert probe.status_code == 200
    assert probe.headers['content-type'].startswith('text/plain')
    head = client.head(path, headers=guest, follow_redirects=False)
    assert head.status_code == 200 and head.content == b''
    assert pairing.read_bytes() == saved


def test_correct_existing_network_path_to_server_drive(client):
    user = setup(client)
    profile = client.get(BASE + '/company.qwc').content
    old_ticket, _ = rpc(client, 'authenticate', **user)
    assert rpc(client, 'sendRequestXML', ticket=old_ticket, strCompanyFileName=FILE) == qbwc.QUERY
    assert rpc(client, 'receiveResponseXML', ticket=old_ticket, response=result_xml()) == '100'
    assert desktop_status(client)['verified_at']

    url = BASE + '/company-file'
    change = {'previous_file': FILE, 'company_file': SERVER_FILE}
    assert client.post(url, json=change).json() == {'file': SERVER_FILE}
    assert client.get(BASE + '/company.qwc').content == profile
    state = desktop_status(client)
    assert state['file'] == SERVER_FILE and not any(state[k] for k in ('company', 'verified_at', 'error'))
    assert rpc(client, 'receiveResponseXML', ticket=old_ticket, response=result_xml()) == '-1'
    ticket, target = rpc(client, 'authenticate', **user)
    assert target == SERVER_FILE
    assert client.post(url, json=change).status_code == 200  # Retry preserves the new session.
    assert rpc(client, 'sendRequestXML', ticket=ticket, strCompanyFileName=FILE) == ''
    assert rpc(client, 'getLastError', ticket=ticket) == qbwc.WRONG_FILE
    ticket, _ = rpc(client, 'authenticate', **user)
    assert rpc(client, 'sendRequestXML', ticket=ticket, strCompanyFileName=SERVER_FILE) == qbwc.QUERY
    assert rpc(client, 'receiveResponseXML', ticket=ticket, response=result_xml()) == '100'
    assert desktop_status(client)['verified_at']
    stale = dict(change, company_file=r'E:\QB\Different.QBW')
    assert client.post(url, json=stale).status_code == 409
    assert desktop_status(client)['file'] == SERVER_FILE
    assert client.post(url, json={'previous_file': SERVER_FILE, 'company_file': FILE}).status_code == 200
    assert client.get(BASE + '/company.qwc').content == profile


def test_new_connector_can_use_server_drive_and_rejects_invalid_edits(client):
    url = BASE + '/company-file'
    change = {'previous_file': FILE, 'company_file': SERVER_FILE}
    assert client.post(url, json=change).status_code == 409
    assert client.post(BASE + '/pair', json={'company_file': SERVER_FILE}).status_code == 200
    for value in ('Contractor.QBW', r'D:Contractor.QBW', r':\foo.QBW', r'D:\..\foo.QBW',
                  r'\\.\D:\foo.QBW', r'\\?\D:\foo.QBW', r'D:\sub\file.QBB', r'\file.QBW'):
        assert client.post(url, json={'previous_file': SERVER_FILE, 'company_file': value}).status_code == 422
        assert desktop_status(client)['file'] == SERVER_FILE


def test_reset_keeps_installed_profile_and_rotates_only_credentials(client, tmp_path):
    old = setup(client)
    profile = client.get(BASE + '/company.qwc').content
    ticket, file = rpc(client, 'authenticate', **old)
    assert rpc(client, 'sendRequestXML', ticket=ticket, strCompanyFileName=file) == qbwc.QUERY
    assert rpc(client, 'receiveResponseXML', ticket=ticket, response=result_xml()) == '100'
    previous = desktop_status(client)
    assert previous['verified_at']
    result = client.post(BASE + '/reset-password', json={'confirm': True})
    assert result.status_code == 200 and result.headers['Cache-Control'] == 'no-store'
    new_password = result.json()['password']
    assert len(new_password) >= 32 and new_password != old['strPassword']
    assert client.get(BASE + '/company.qwc').content == profile
    assert desktop_status(client) == previous
    assert rpc(client, 'getLastError', ticket=ticket) == qbwc.EXPIRED
    assert rpc(client, 'authenticate', **old) == ['', 'nvu']
    user = {'strUserName': old['strUserName'], 'strPassword': new_password}
    new_ticket, file = rpc(client, 'authenticate', **user)
    assert new_ticket and file == FILE
    assert rpc(client, 'sendRequestXML', ticket=new_ticket, strCompanyFileName=file) == qbwc.QUERY
    assert new_password not in (tmp_path / 'pds_quickbooks_desktop.json').read_text()


def test_password_reset_requires_existing_pairing_and_confirmation(client):
    url = BASE + '/reset-password'
    assert client.post(url, json={'confirm': True}).status_code == 409
    user = setup(client)
    assert client.post(url, json={'confirm': False}).status_code == 422
    assert rpc(client, 'authenticate', **user)[1] == FILE


def test_read_only_handshake_and_repeat(client, tmp_path):
    user = setup(client)
    assert rpc(client, 'serverVersion') == '6.21'
    assert rpc(client, 'clientVersion', strVersion='34.0.10010.76') == ''
    assert not desktop_status(client)['verified_at']
    ticket, file = rpc(client,'authenticate', **user)
    assert ticket and file == FILE
    assert rpc(client,'authenticate',**user)[1] == 'none'
    req = rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=file.lower(),
              strHCPResponse='<QBXML>ignored</QBXML>',qbXMLCountry='US',qbXMLMajorVers='16',qbXMLMinorVers='0')
    rows = ET.fromstring(req).find('QBXMLMsgsRq')
    assert [row.tag for row in rows] == ['CompanyQueryRq']
    assert [x.text for x in rows[0]] == ['CompanyName','LegalCompanyName']
    assert rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=file) == req
    for n in range(2):
        assert rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml()) == '100'
        state = desktop_status(client)
        assert state['company'] == 'Contractor & Company'
        if n == 0:
            first_timestamp = state['verified_at']
        assert first_timestamp and state['verified_at'] == first_timestamp
    assert rpc(client,'closeConnection',ticket=ticket) == 'Done'
    assert rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml()) == '-1'
    assert client.get('/pds-quickbooks/status').json()['automatic_sync_enabled'] is False
    saved = (tmp_path/'pds_quickbooks_desktop.json').read_text()
    assert user['strPassword'] not in saved and ticket not in saved and '<QBXML' not in saved
    assert rpc(client,'authenticate',**user)[0] != ticket


def test_retry_wrong_company_revocation_and_expiry(client, monkeypatch):
    user = setup(client)
    assert client.post(BASE+'/pair',json={'company_file':FILE}).status_code == 409
    assert rpc(client,'authenticate',strUserName=user['strUserName'],strPassword='incorrect')[1] == 'nvu'
    ticket, _ = rpc(client,'authenticate',**user)
    assert rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=r'Z:\Other.QBW') == ''
    assert rpc(client,'getLastError',ticket=ticket) == qbwc.WRONG_FILE
    assert rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml()) == '-1'
    assert not desktop_status(client)['verified_at']
    retry, file = rpc(client,'authenticate',**user)
    assert retry != ticket
    assert rpc(client,'connectionError',ticket=retry,hresult='test',message='sample') == 'done'
    assert desktop_status(client)['error'] == qbwc.NO_ACCESS
    ticket, file = rpc(client,'authenticate',**user)
    assert rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=file)
    monkeypatch.setattr(qbwc.time,'time',lambda: 9000000000.0)
    assert rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml()) == '-1'
    assert client.post(BASE+'/disconnect',json={'confirm':True}).status_code == 200
    assert rpc(client,'authenticate',**user)[1] == 'nvu'
    assert client.get(BASE+'/company.qwc').status_code == 409


@pytest.mark.parametrize('response',[result_xml(code='1'),result_xml(name=''),result_xml(request_id='9'),'<QBXML/>'])
def test_failed_or_out_of_order_response_never_verifies(client, response):
    user = setup(client)
    ticket, file = rpc(client,'authenticate',**user)
    assert rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml()) == '-1'
    assert rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=file)
    assert rpc(client,'receiveResponseXML',ticket=ticket,response=response) == '-1'
    assert desktop_status(client)['error'] and not desktop_status(client)['company']


@pytest.mark.parametrize('role,workspace',[('office','pds'),('office_admin','sdc'),('','pds')])
def test_only_pds_admin_can_manage_profile(client, role, workspace):
    headers={'office-role':role, 'workspace':workspace}
    assert client.post(BASE+'/pair',json={'company_file':FILE},headers=headers).status_code == 403
    assert client.get(BASE+'/company.qwc',headers=headers).status_code == 403
    assert client.post(BASE+'/disconnect',json={'confirm':True},headers=headers).status_code == 403
    assert client.post(BASE+'/reset-password',json={'confirm':True},headers=headers).status_code == 403
    assert client.post(BASE+'/company-file',json={'previous_file':FILE,'company_file':SERVER_FILE},
                       headers=headers).status_code == 403


def test_requires_absolute_path_https_and_production_session_secret(client, monkeypatch):
    assert client.post(BASE+'/pair',json={'company_file':'wrong.qbw'}).status_code == 422
    monkeypatch.setenv('PDS_QBWC_PUBLIC_URL','http://unsupported.example.test')
    assert client.post(BASE+'/pair',json={'company_file':FILE}).status_code == 503
    monkeypatch.delenv('PDS_QBWC_PUBLIC_URL')
    monkeypatch.setenv('DOORKS_SESSION_SECRET','')
    assert 'DOORKS_SESSION_SECRET' in desktop_status(client)['setup_issue']
    assert client.post(BASE+'/pair',json={'company_file':FILE}).status_code == 503
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION','online')
    assert client.post(BASE+'/pair',json={'company_file':FILE}).status_code == 409
