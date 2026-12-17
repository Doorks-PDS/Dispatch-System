"""Regression for the 5.64 repair release. No production records or provider sends."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'static' / 'app.js'
CALENDAR = ROOT / 'app' / 'routers' / 'calendar.py'


def _app():
    return APP.read_text(encoding='utf-8')


def test_original_alternate_menu_reuses_five_document_uploads():
    text = _app()
    assert "alternateUpload.textContent='Alternate'" in text
    assert "['Estimate','estimate']" in text
    assert "['Invoice','invoice']" in text
    assert "['Purchase Order','purchase_order']" in text
    assert "['Receipt','Receipt']" in text
    assert "['Packing Slip','Packing Slip']" in text


def test_new_part_action_shared_between_ticket_and_moses():
    text = _app()
    assert "card.querySelector('#helper_new_part').onclick=async()=>" in text
    assert "pdsQuickCatalogEditor('part'" in text


def test_po_editor_prefills_once_and_matches_verified_job_and_supplier_cost():
    text = _app()
    text = text[text.index('async function renderUnifiedPurchaseOrders('):text.index('function renderInvoicePage()')]
    startup = text[text.index('const result=await mosesPOFetch(supplierEndpoint)'):]
    auto_open = "if(canManagePO && ((isPds&&window.__pdsJobPODraft)||openNew))edit(null)"
    assert startup.index(auto_open) < startup.index("await reload();")
    assert startup.count("edit(null)") == 1
    assert "ref=window.__pdsJobPODraft;window.__pdsJobPODraft=null" in text
    assert "form.elements.work_order_number.value=ref.job_number" in text
    assert "customerSearch.value=item?.customer||form.elements.customer.value||''" in text
    assert "part.supplier_cost??part.supplier_rate??part.supplier_price" in text
    assert "Choose a unique saved PDS job number" in text
    assert "data.work_order=data.work_order_number" in text
    assert "data.job_id=data.work_order_number?form.dataset.linkedJobId||'':''" in text


def test_receipt_ai_remains_active_and_authorization_is_prominent():
    text = _app()
    assert 'uploadForm.elements.file.addEventListener("change",readOfficeReceipt)' in text
    assert 'const response=await fetch("/receipts/extract"' in text
    assert 'uploadReceipt.textContent="Upload Receipt / Read with AI"' not in text
    assert "pendingAction.textContent='🔔 Authorize ('" in text
    assert 'data.message||"AI did not return fields.' in text


def test_dispatch_and_sales_lead_quick_date_persists_both_fields():
    text = _app()
    assert "['dispatch', 'sales_lead'].includes(String(job.kind" in text
    assert "window.PdsDispatchVisits.editor(job,ctx?.visitId" in text
    source = CALENDAR.read_text(encoding='utf-8')
    assert "scheduled_date: Optional[str] = None" in source
    assert "scheduled_time: Optional[str] = None" in source

    # Exercise the actual Save date handler, including the distinct per-visit path.
    start = text.index("dateSave.addEventListener('click'")
    save = text[start:text.index('dateGroup.append(', start)]
    program = """
        const assert = require('node:assert/strict');
        async function change(selectedVisit, confirmedDate) {
          const writes = [], rendered = [];
          let job = {id:'job-a'};
          const activePlatform='pds', previousDate='2026-12-01';
          const dateSave = {addEventListener(event, fn){assert.equal(event, 'click'); this.click=fn;}};
          const dateInput={value:'2026-12-03'}, statusSelect={}, dateNote={}, ctx={}, container={};
          const fetchJSON=()=>{throw Error('Unexpected request');};
          const window={PdsDispatchVisits:{write:async (_, ...args)=>writes.push(args)}};
          const apiUpdateJob=async (...args)=>writes.push(args);
          const apiGetJob=async id=>({id, date:confirmedDate, schedule_visits:[{id:'visit-a',date:confirmedDate}]});
          const renderJobDetails=(_, record)=>rendered.push(record.id), refreshBadges=()=>{};
    """ + save + """
          await dateSave.click();
          return {writes, rendered, message:dateNote.textContent};
        }
        (async () => {
          const date='2026-12-03', visit={id:'visit-a'};
          const primary=await change(null, date);
          assert.deepEqual(primary.writes, [['job-a',{date,scheduled_date:date,calendar_date_selected:true}]]);
          assert.deepEqual(primary.rendered,['job-a']);
          const followup=await change(visit, date);
          assert.deepEqual(followup.writes, [['job-a','visit-a',{date},visit]]);
          assert.deepEqual(followup.rendered,['job-a']);
          const stale=await change(null, '2026-12-01');
          assert.deepEqual(stale.rendered, []);
          assert.match(stale.message, /did not confirm/);
        })().catch(error=>{console.error(error); process.exitCode=1;});
    """
    subprocess.run(['node', '-e', program], check=True)


def test_email_templates_and_send_safeguards_not_replaced():
    source = _app()
    assert "heading.textContent = \"Review & Send \"" in source
    assert "Approve & Send via Resend" in source
    assert "Linked job number mismatch" in source


def test_accounting_exports_and_authorization_not_obscured():
    text = _app()
    assert "exportBtn.textContent = \"⬇ Export CSV\"" in text
    assert "authorization_status==='Authorized'" in text
