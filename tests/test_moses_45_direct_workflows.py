"""Moses 4.5: verified office work queues do not depend on failing LLM calls."""
from pathlib import Path
import subprocess

APP = Path(__file__).resolve().parents[1].joinpath('static/app.js').read_text()
DRAFTS = Path(__file__).resolve().parents[1].joinpath('static/moses_drafts.js').read_text()


def test_job_flow_button_opens_office_queue_not_failed_ai_chat():
    assert "batchBtn.onclick=()=>openPdsJobFlowWorkQueue()" in APP
    assert "async function openPdsJobFlowWorkQueue()" in APP
    assert "Review the PDS Job Flow. Identify unassigned Quote jobs" not in APP
    assert "const kinds=[['quotes','Quotes'],['invoices','Invoices'],['pricing','Supplier Pricing']]" in APP
    assert "const count={quotes:quoteJobs().length" in APP
    assert "if(activePlatform!=='pds'||!['office_admin','office','lead'].includes(String(currentUser?.role||'')))return" in APP


def test_todo_actions_use_existing_workflows_and_keep_job_id():
    todo = APP[APP.index('function renderMyAssignments()'):APP.index('// PDS office dispatch board.')]
    assert "openDrawer('Job Details'" in todo
    assert "const types=pdsToDoDocumentTypes(job,isInvoice)" in todo
    assert "pdsQuickSupplierQuoteRequest(job.job_number" in todo
    assert "openEstimateInvoiceHelper(full,type,null" in todo
    assert "pdsJobFlowLinkedDocuments(job,documents,type)" in todo
    assert "openEstimateInvoiceEmail(doc,type" in todo
    assert "◉ Moses" not in todo
    assert "Review this job for an estimate: " not in APP


def test_specific_draft_requires_a_click_and_prepares_exact_record():
    assert "new CustomEvent('moses-center-drafts',{detail:options})" in DRAFTS
    assert "draft.onclick=()=>" in APP and "openMosesDrafts({jobId:String(job.id),prepareIfMissing:true" in APP
    # The Action Center owns the event now. A read-only lookup must never
    # prepare a draft, and an unrelated pending draft must never be selected.
    subprocess.run(['node', '-'], cwd=Path(__file__).resolve().parents[1], check=True, input=r"""
const assert = require('node:assert/strict');
const js = require('node:fs').readFileSync('static/moses_action_center.js','utf8');
const start = js.indexOf("document.addEventListener('moses-center-drafts'");
const end = js.indexOf('const headerActions=', start);
assert.ok(start >= 0 && end > start);
let handler, rows = [{job_id:'other',id:'wrong',state:'pending_review'}];
const posts = [], clicks = [];
const document = {body:{dataset:{platform:'pds'}}, addEventListener(name, fn){handler=fn;}};
const panel={isConnected:true}, area={hidden:false}, status={};
let officeAccess=false, requests=0;
const load=async()=>{}, selectTab=()=>{}, request=async()=>{requests++;return {items:rows};};
const contents={querySelectorAll:()=>rows.map(row=>({
  dataset:{draft:row.id}, click(){clicks.push(row.id);}, scrollIntoView(){}
}))};
async function fetch(path, options) {
  posts.push([path,options.method,JSON.parse(options.body)]);
  const item={job_id:'target',id:'correct',state:'pending_review'};
  rows.push(item);
  return {ok:true,json:async()=>({item})};
}
require('node:vm').runInNewContext(js.slice(start,end), {
  document, panel, area, status, load, selectTab, request, contents, fetch, activeTab:'',
  canManageDocuments:()=>officeAccess && document.body.dataset.platform==='pds'
});
(async()=>{
  const action = {detail:{jobId:'target',prepareIfMissing:true}};
  await handler(action);
  assert.equal(requests,0);
  assert.deepEqual(posts,[]);
  officeAccess=true;
  await handler({detail:{jobId:'target'}});
  assert.equal(requests,1);
  assert.deepEqual(posts,[]);
  assert.deepEqual(clicks,[]);
  await handler(action);
  await handler(action);
  assert.deepEqual(posts,[['/moses-drafts/prepare-job','POST',{record_id:'target'}]]);
  assert.deepEqual(clicks,['correct','correct']);
})();
""", text=True)


def test_customer_directory_index_and_initial_render_limit():
    assert 'byId.get(customer.id)' in APP
    assert 'counts.get(normalized(company))===1' in APP
    assert 'matched++;if(shown++>=60)continue' in APP
    assert 'Search to find any customer or contact.' in APP


def test_direct_actions_do_not_auto_send_or_change_work_records():
    start = APP.index('async function openPdsJobFlowWorkQueue()')
    end = APP.index('function renderJobFlowView(', start)
    queue = APP[start:end]
    assert "apiListJobs({limit:5000})" in queue
    assert "openDrawer('Job Details'" in queue
    assert "openEstimateInvoiceHelper(full,type,null,{mosesJobFlow:true,afterSave:reloadWorkQueue})" in queue
    assert "const full=await apiGetJob(job.id)" in queue
    assert '/resend' not in queue
    assert 'apiUpdateJob(' not in queue
