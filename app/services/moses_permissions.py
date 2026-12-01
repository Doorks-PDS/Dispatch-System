"""Office-admin-scoped Moses capability visibility, without enabling any operation.

Reports what is configured for the active workspace. These checks are NOT
execution authorization, live delivery verification, or substitute approval.
Every individual execution handler retains its own role, record, confirmation,
and provider checks. No business records are read or written here.
"""
from __future__ import annotations

import os
from fastapi import HTTPException

# Verified against the existing action-guard environment variables. Each
# capability maps to its specific implementation, not generic superuser access.
CAPABILITIES = {
    'pds': (
        ('jobs', 'Search saved jobs, completion forms and linked documents', None),
        ('office_records', 'Read saved customers, contacts, suppliers, parts, schedules and approval counts', None),
        ('document_drafts', 'Prepare and revise saved estimate, invoice and purchase-order working drafts', None),
        ('work_plans', 'Save multi-step office work plans and verify their linked results', None),
        ('job_updates', 'Propose scheduling, staff assignments and appended job notes for office approval', None),
        ('status', 'Propose a PDS work-order status update', 'DOORKS_MOSES_PDS_STATUS_ACTIONS_ENABLED'),
        ('parts', 'Propose PDS catalog parts', 'DOORKS_MOSES_PDS_PART_ACTIONS_ENABLED'),
        ('dispatch_email', 'Propose approved customer dispatch email', 'MOSES_DISPATCH_SEND_ENABLED'),
        ('purchase_order_email', 'Propose approved vendor PO email', 'MOSES_PO_SEND_ENABLED'),
        ('document_email', 'Prepare approved PDS estimate and invoice email', 'MOSES_PDS_DOCUMENT_SEND_ENABLED'),
        ('schedule_email', 'Prepare an approved customer schedule email', 'PDS_SCHEDULE_EMAIL_SEND_ENABLED'),
    ),
    'doorks': (
        ('records', 'Search jobs, customers, vendors and documents', None),
        ('operations', 'Propose work orders, scheduling and status changes', 'DOORKS_MOSES_WORK_ORDER_ACTIONS_ENABLED'),
        ('purchasing', 'Propose draft purchase orders', 'DOORKS_MOSES_WORK_ORDER_ACTIONS_ENABLED'),
        ('receiving', 'Propose PO receipts', 'MOSES_RECEIVING_ACTIONS_ENABLED'),
        ('supplier_bills', 'Propose supplier bills for approval', 'MOSES_SUPPLIER_BILL_ACTIONS_ENABLED'),
        ('dispatch_email', 'Propose approved customer dispatch email', 'MOSES_DISPATCH_SEND_ENABLED'),
        ('estimate_email', 'Propose approved estimate delivery', 'MOSES_ESTIMATE_SEND_ENABLED'),
        ('invoice_email', 'Propose approved invoice delivery', 'MOSES_INVOICE_SEND_ENABLED'),
        ('purchase_order_email', 'Propose approved vendor PO email', 'MOSES_PO_SEND_ENABLED'),
        ('stripe_test', 'Propose test-mode Stripe Checkout', 'MOSES_STRIPE_TEST_ENABLED'),
    ),
    'sdc': (
        ('records', 'Search orders, leads, customers, vendors and documents', None),
        ('operations', 'Propose order-status changes', 'DOORKS_SDC_MOSES_ACTIONS_ENABLED'),
        ('purchasing', 'Propose draft purchase orders', 'DOORKS_SDC_MOSES_ACTIONS_ENABLED'),
        ('receiving', 'Propose PO receipts', 'MOSES_RECEIVING_ACTIONS_ENABLED'),
        ('supplier_bills', 'Propose supplier bills for approval', 'MOSES_SUPPLIER_BILL_ACTIONS_ENABLED'),
        ('estimate_email', 'Propose approved estimate delivery', 'MOSES_ESTIMATE_SEND_ENABLED'),
        ('invoice_email', 'Propose approved invoice delivery', 'MOSES_INVOICE_SEND_ENABLED'),
        ('purchase_order_email', 'Propose approved vendor PO email', 'MOSES_PO_SEND_ENABLED'),
        ('stripe_test', 'Propose test-mode Stripe Checkout', 'MOSES_STRIPE_TEST_ENABLED'),
    ),
}
AGENT_FLAGS = {
    'pds': 'DOORKS_MOSES_PDS_AGENT_ENABLED',
    'doorks': 'DOORKS_MOSES_DOORKS_AGENT_ENABLED',
    'sdc': 'DOORKS_SDC_AGENT_ENABLED',
}


def _enabled(flag: str | None) -> bool:
    return flag is None or os.getenv(flag, '').strip().lower() == 'true'


def _guard(request):
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in to use Moses')
    workspace = request.session.get('active_platform')
    if workspace not in CAPABILITIES or getattr(request.state, 'auth_role', None) != 'office_admin':
        raise HTTPException(403, 'Active workspace office-admin access required')
    return workspace


def _email_prerequisites():
    """Configuration hints only; never attempt a send or return a secret."""
    # Moses sends from a single, verified Resend identity in every workspace.
    # Legacy Outlook/SMTP configuration is never sufficient for Moses readiness.
    provider = os.getenv('MOSES_EMAIL_PROVIDER', '').strip().lower()
    return (provider == 'resend'
            and bool(os.getenv('RESEND_API_KEY', '').startswith('re_'))
            and bool(os.getenv('MOSES_DOCUMENTS_FROM', '').strip()))


def inspect(request):
    """Return capability states, never credentials or business records."""
    workspace = _guard(request)
    out = []
    for ident, description, flag in CAPABILITIES[workspace]:
        configured = _enabled(flag)
        provider_configured = True
        if ident.endswith('_email'):
            provider_configured = _email_prerequisites()
        elif ident == 'stripe_test':
            provider_configured = os.getenv('STRIPE_SECRET_KEY', '').startswith('sk_test_')
        state = ('read_only' if flag is None else
                 'disabled' if not configured else
                 'provider_setup_required' if not provider_configured else
                 'proposal_enabled')
        if workspace == 'pds' and ident in ('document_drafts', 'work_plans'):
            state = 'draft_enabled'
        elif workspace == 'pds' and ident == 'job_updates':
            state = 'proposal_enabled'
        out.append({'id': ident, 'description': description,
                    'status': state, 'approval_required': flag is not None or ident == 'job_updates',
                    'configured': configured,
                    'provider_configured': provider_configured,
                    'execution_verified': False})
    return out


def report(request):
    workspace = _guard(request)
    capabilities = inspect(request)
    agent_flag = AGENT_FLAGS[workspace]
    agent_configured = _enabled(agent_flag)
    missing = sorted({flag for _, _, flag in CAPABILITIES[workspace]
                      if flag and not _enabled(flag)})
    if not agent_configured:
        missing.insert(0, agent_flag)
    provider_blockers = [item['id'] for item in capabilities
                         if item['status'] == 'provider_setup_required']
    return {
        'workspace': workspace,
        'agent_enabled': agent_configured,
        'capabilities': capabilities,
        'missing_configuration_flags': missing,
        'provider_setup_required': provider_blockers,
        'all_configured': not missing and not provider_blockers,
        'all_live_actions_verified': False,
        'approval_policy': 'Per-action explicit office-admin review; never direct execution from the model',
        'notes': ('Configured does not mean provider-connected, approved, or live-verified. '
                  'Stripe remains TEST MODE ONLY. PDS accounting and employee payroll updates '
                  'are not authorized by these permissions. PDS financial and receipt reads retain the Accounting Hub unlock. '
                  'Working drafts do not allocate document numbers or send mail. Work plans do not start background automation.'),
    }
