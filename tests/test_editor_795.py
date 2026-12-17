"""Direct module edits preview the named page and leave the saved layout alone."""
from types import SimpleNamespace

import pytest
from fastapi import Response

from app.routers import platform_layout as layout
from app.services import workspace_editor_chat as editor
from test_pds_conversation_615 import ctx


@pytest.fixture(params=['pds', 'sdc'])
def workspace(ctx, request):
    req, _ = ctx
    platform = request.param
    req.session['active_platform'] = platform
    group = 'Business Hub' if platform == 'sdc' else 'Estimates, invoices & orders'
    boards = [
        dict(name='Service', cards=[dict(key='Estimates'), dict(key='Invoices')]),
        dict(name='Service Desk', cards=[
            dict(key='Estimates'), dict(key='Invoices', label='Billing', hidden=True)
        ])
    ]
    layout.publish(platform, req, layout.Edit(
        revision=0, page=group, layout=dict(cards=[], boards=boards)
    ))
    return req, platform, group


def test_unhide_module_by_name_on_matching_page(workspace):
    req, platform, group = workspace
    result = editor.handle(req, SimpleNamespace(message='Add the “Invoices” button to the Service Desk page'))
    nav = result['navigation'][0]
    assert nav['board'] == 'Service Desk' and nav['group'] == group
    assert result['editor_preview'] == ['Estimates', 'Billing']
    saved = layout.get_layout(platform, req, Response())
    assert saved['revision'] == nav['revision'] == 1
    original = saved['layout'][group]['boards']
    proposed = nav['proposal']['boards']
    assert original[0] == proposed[0]
    assert original[1]['cards'][1]['hidden']
    assert proposed[1]['cards'] == [original[1]['cards'][0], dict(key='Invoices', label='Billing', hidden=False)]


@pytest.mark.parametrize('message', [
    'Remove Estimates from Service Desk page',
    'Remove Invoices from Service Desk West page',
    'Remove Invoices to Service page',
])
def test_no_proposal_for_empty_or_unmatched_page(workspace, message):
    req, _, _ = workspace
    result = editor.handle(req, SimpleNamespace(message=message))
    assert 'proposal' not in result['navigation'][0]


def test_remove_custom_label_without_changing_another_page(workspace):
    req, _, _ = workspace
    result = editor.handle(req, SimpleNamespace(message='Remove Billing from my Service Desk page'))
    boards = result['navigation'][0]['proposal']['boards']
    assert [c['key'] for c in boards[0]['cards']] == ['Estimates', 'Invoices']
    assert [c['key'] for c in boards[1]['cards']] == ['Estimates']
