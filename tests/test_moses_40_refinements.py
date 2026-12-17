"""Regression contract for the PDS 4.0 interface and safe draft lifecycle."""
import csv
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / 'static/app.js').read_text(encoding='utf-8')
DRAFTS = (ROOT / 'static/moses_drafts.js').read_text(encoding='utf-8')
API = (ROOT / 'app/routers/moses_drafts.py').read_text(encoding='utf-8')


def test_pds_context_cards_are_white_with_subtle_outline():
    assert APP.count('border:1px solid #dbe3e9;border-radius:10px;background:#fff;margin:10px 0') == 2
    cards = [line for line in APP.splitlines() if 'className="pds-highlight-notes"' in line]
    assert len(cards) == 2 and all('background:#fffaf5' not in line for line in cards)


def test_staff_plan_compact_and_keeps_workspace_permissions():
    editor = (ROOT/"static/pds_dispatch_visits.js").read_text()
    for name in ("Assigned staff", "Visit date", "Time or stop order", "Notify customer", "Save schedule"):
        assert f"setAttribute('aria-label','{name}')" in editor
    assert "new URLSearchParams({visits_only:'true',job_id:job.id})" in editor
    assert "'/pds-scheduling/assignable-staff'" in editor
    assert "button('Reload staff');retry.onclick=load" in editor


def test_draft_view_job_closes_overlay_and_review_is_reversible():
    assert "h('button','View Job','btn')" in DRAFTS
    assert "document.dispatchEvent(new CustomEvent('moses-open-pds-job'" in DRAFTS
    handler = APP.split("document.addEventListener('moses-open-pds-job',", 1)[1].split("document.addEventListener(", 1)[0]
    assert "openDrawer('Job Details'" in handler and "{stack:true}" in handler
    assert "if(fromChat){" in handler and "panel.hidden=true" in handler and "panel.hidden=false" in handler
    assert "drawer.style.zIndex=String(Math.max(11250,parseInt(drawer.style.zIndex,10)||0))" in handler
    assert "'/reopen'" in DRAFTS
    assert "'/archive'" in DRAFTS
    assert "item.get('state') not in ('ready_for_estimator', 'declined')" in API
    assert "@router.post('/{draft_id}/archive')" in API
    assert 'review_events=events[-30:]' in API


def test_accounting_export_reuses_approved_period_rows():
    overview = APP.split('if (section === "overview")', 1)[1].split('} else if (section === "receipts")', 1)[0]
    assert "PDSFinancialReport.render(host, items, fetchJSON, inPeriod, periodName)" in overview
    # Exercise the actual export button, including CSV quoting and review rows.
    run = subprocess.run(['node', '-'], cwd=ROOT, capture_output=True, text=True, check=True, input=r"""
const assert = require('node:assert/strict');
const elements = [];
let download, file;
global.window = {};
global.document = {createElement(tag) {
  const node = {tag, append(){}, click(){download = this.download;}};
  elements.push(node);
  return node;
}};
URL.createObjectURL = blob => {file = blob; return 'blob:report';};
require('./static/pds_financial_report.js');
(async () => {
  const approved = {date:'2026-12-05', document_type:'Receipt', authorization_status:'Authorized',
    amount:12.5, vendor:'Door, "Supply"', category:'Parts', receipt_number:'A'};
  const receipts = [approved, {...approved, receipt_number:'B', authorization_status:'Pending'},
    {...approved, receipt_number:'C', date:'2026-11-05'}, {...approved, receipt_number:'D', deleted_at:'2026-12-06'},
    {...approved, receipt_number:'E', document_type:'Packing Slip'}];
  await window.PDSFinancialReport.render({isConnected:true, prepend(){}}, receipts,
    async () => ({items:[], invoices:[], connected:true}), date => date.startsWith('2026-12'), '2026-12');
  elements.find(el => el.tag==='button' && el.textContent==='Export report CSV').onclick();
  assert.equal(download, 'PDS_accounting_2026-12.csv');
  process.stdout.write(await file.text());
})();
""")
    rows = list(csv.DictReader(run.stdout.splitlines()))
    expenses = [r for r in rows if r['Measure'] == 'Authorized receipt expenses']
    assert [(r['Basis'], r['Reference'], r['Amount USD']) for r in expenses] == [
        ('Period total', '', '12.50'), ('Period activity', 'A', '12.50')]
    assert expenses[1]['Customer or supplier'] == 'Door, "Supply"'
    assert [r['Reference'] for r in rows if r['Basis'] == 'Review'] == ['B']
