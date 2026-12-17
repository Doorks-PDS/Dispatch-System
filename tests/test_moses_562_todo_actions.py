"""5.62: PDS To-Do gives direct job, supplier and estimate/invoice actions.

Source-level and isolated pure policy tests. No email, document or RFQ is sent.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP = (Path(__file__).resolve().parents[1] / 'static/app.js').read_text()


def section(a, b):
    start=APP.index(a)
    return APP[start:APP.index(b,start)]


def test_todo_shows_direct_actions_and_reuses_existing_verified_flows():
    text=section('function renderMyAssignments()', '// PDS office dispatch board.')
    assert "supplier.textContent='Request Supplier Quote'" in text
    assert "const isInvoice=heading!=='My Assigned Quotes'" in text
    assert "if(!isInvoice){" in text
    assert 'pdsQuickSupplierQuoteRequest(job.job_number' in text
    assert "if(saved?.id)note.textContent='Supplier request saved as Draft.'" in text
    assert "draft.textContent='Draft '+noun" in text
    assert 'openEstimateInvoiceHelper(full,type,null' in text
    assert 'edit.textContent=doc.number' in text
    assert 'edit.onclick=()=>openEstimateInvoiceDrawer({...job,__docEdit:doc},type,null,' in text
    assert 'buttons.append(edit,email)' in text
    assert "email.textContent='Email '+noun" in text
    assert 'pdsJobFlowLinkedDocuments(job,documents,type)' in text
    assert 'openEstimateInvoiceEmail(doc,type,{onSent:officeTasks._refresh})' in text
    assert '◉ Moses' not in text
    assert 'apiUpdateJob(' not in text


def test_job_ticket_is_drawer_and_does_not_navigate_away():
    text=section('function renderMyAssignments()', '// PDS office dispatch board.')
    assert "openDrawer('Job Details'" in text
    assert 'renderJobDetails(local,full,{visitId:job.visit_id,afterSave:refresh,afterDelete:refresh})' in text
    assert 'workspaceBody.replaceChildren(root)' in text
    assert 'officeTasks._refresh' in text


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js not installed')
def test_todo_type_selection_never_infers_invoice_from_quote_alone():
    helper=section('function pdsToDoDocumentTypes(', '// Personal work tickets;')
    code=helper+'''
      const examples=[
       [{status:'Quote'},false],
       [{status:'Complete/Quote'},false],
       [{status:'Complete/Quote'},true],
       [{status:'Complete'},true],
       [{status:'To Be Invoiced'},true]
      ];
      console.log(JSON.stringify(examples.map(([job,queue])=>pdsToDoDocumentTypes(job,queue))));
    '''
    out=subprocess.run(['node','-e',code],text=True,capture_output=True,check=True)
    assert json.loads(out.stdout)==[
        ['estimate'],['estimate','invoice'],['estimate','invoice'],['invoice'],['invoice']
    ]


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js not installed')
def test_personal_invoices_resolve_only_one_owner_and_respect_unassignment():
    helpers=section('function initialsForName(', 'function qbReferenceLabel(')
    js=helpers+'''
      const assert=require('node:assert/strict');
      const staff=[{id:'j1',name:'Jason Brewster'}, {id:'j2',name:'James Brown'},{id:'d',name:'Dave Thomas'}];
      const owner=(job)=>personalInvoiceOwner(job,staff);
      assert.equal(owner({invoice_assigned_to:'JB'}),'');
      assert.equal(owner({invoice_assigned_to:'Jason Brewster'}),'jason brewster');
      assert.equal(owner({invoice_assigned_to:'j1'}),'jason brewster');
      assert.equal(owner({invoice_assigned_to:'DT'}),'dave thomas');
      assert.equal(owner({invoice_assignee:'Dave'}),'dave thomas');
      assert.equal(owner({invoice_assigned_to:'',invoice_assignee:'DT'}),'');
    '''
    subprocess.run(['node','-e',js],check=True)
