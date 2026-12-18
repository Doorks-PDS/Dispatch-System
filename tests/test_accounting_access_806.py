"""The account must have a private unlock value. New deployments have no shared default."""
import secrets

import pytest
from test_pds_accounting_scope_604 import client


@pytest.mark.parametrize('setting', [None, '', '   '])
def test_unset_private_configuration_stays_locked(client, monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv('DOORKS_ACCOUNTING_PIN', raising=False)
    else:
        monkeypatch.setenv('DOORKS_ACCOUNTING_PIN',setting)
    for value in ('', '   ', secrets.token_hex(4)):
        response=client.post('/accounting/unlock',json={'pin':value})
        assert response.status_code==503
        assert not client.get('/accounting/access').json()['unlocked']
        assert client.get('/accounting/receiving').status_code==403


def test_rotating_configuration_changes_the_next_unlock(client,monkeypatch):
    old=secrets.token_hex(6)
    new=secrets.token_hex(6)
    monkeypatch.setenv('DOORKS_ACCOUNTING_PIN',old)
    assert client.post('/accounting/unlock',json={'pin':old}).status_code==200
    assert client.post('/accounting/lock').status_code==200
    monkeypatch.setenv('DOORKS_ACCOUNTING_PIN',new)
    assert client.post('/accounting/unlock',json={'pin':old}).status_code==403
    assert client.post('/accounting/unlock',json={'pin':new}).status_code==200
    assert client.get('/accounting/receiving').status_code==200
