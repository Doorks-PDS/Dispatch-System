from pathlib import Path
import subprocess

ROOT=Path(__file__).resolve().parents[1]

def test_pds_ticket_and_new_dispatch_use_sections():
    source=(ROOT/'static/app.js').read_text(encoding='utf-8')
    assert "card.className = \"card pds-office-intake\"" in source
    assert "card.className = \"card pds-office-ticket\"" in source
    assert "section('Customer & service location'" in source
    assert "section('Work details & references'" in source
    assert "ticketHeading.textContent='Job & contact information'" in source
    assert 'pdsLoadOfficePolish()' in source

def test_ui_preserves_existing_handlers_and_five_inline_fields():
    source=(ROOT/'static/app.js').read_text(encoding='utf-8')
    for marker in ['apiUpdateJob(job.id',"'po_number'","'estimate_number'","'sent_quote_number'","'quote_assigned_to'","'invoice_number'"]:
        assert marker in source
    assert 'Quick Edit Ticket Details' not in source
    assert 'follow.textContent = "Create Follow-Up Job"' not in source

def test_pds_business_hub_reuses_existing_ledger():
    source=(ROOT/'static/app.js').read_text(encoding='utf-8')
    assert 'className=\'card pds-office-business-hub\'' in source
    assert "renderManualAccountingLedger('pds','bills')" in source
    assert (ROOT/'static/pds_office_ticket_polish.css').is_file()


def test_pds_ticket_quick_date_and_receipt_labels():
    source=(ROOT/'static/app.js').read_text(encoding='utf-8')
    assert "label.textContent='Receipt Upload'" in source
    assert "label.textContent='Records Upload'" not in source
    assert "dateInput.setAttribute('aria-label', 'Edit PDS dispatch scheduled date')" in source
    assert "['dispatch', 'sales_lead'].includes(String(job.kind" in source
    assert "dateSave.textContent = 'Save date'" in source


def test_quick_date_saves_and_rechecks_only_the_selected_calendar_entry():
    source = (ROOT / 'static/app.js').read_text(encoding='utf-8')
    start = source.index("dateSave.addEventListener('click'", source.index("Edit PDS dispatch scheduled date"))
    end = source.index("dateGroup.append(", start)
    # Exercise the actual Save handler with local stand-ins for both write APIs.
    script = """
    const assert = require('node:assert/strict');
    async function save(selectedVisit, stale) {
      const activePlatform = 'pds', previousDate = '2026-12-01', day = '2026-12-02';
      let job = {id:'ticket'}, rendered, click;
      const dateSave = {addEventListener: (event, fn) => { if(event === 'click') click = fn; }};
      const dateInput = {value:day}, dateNote = {}, statusSelect = {}, container = {}, ctx = {};
      const writes = [], reads = [], fetchJSON = () => {};
      const apiUpdateJob = (...args) => writes.push(args);
      const window = {PdsDispatchVisits:{write:(...args) => writes.push(args)}};
      const saved = stale ? previousDate : day;
      const response = {id:'ticket', date:selectedVisit ? '2026-11-30' : saved,
        schedule_visits:[{id:'other',date:stale ? day : '2026-12-03'}]};
      if (selectedVisit) response.schedule_visits.push({id:'visit',date:saved});
      const apiGetJob = id => { reads.push(id); return response; };
      const renderJobDetails = (_, value) => { rendered = value; };
      const refreshBadges = () => {};
    """ + source[start:end] + """
      await click();
      assert.deepEqual(writes, [selectedVisit
        ? [fetchJSON, 'ticket', 'visit', {date:day}, selectedVisit]
        : ['ticket', {date:day, scheduled_date:day, calendar_date_selected:true}]]);
      assert.deepEqual(reads, ['ticket']);
      assert.equal(rendered, stale ? undefined : response);
      if (stale) {
        assert.match(dateNote.textContent, /calendar did not confirm/i);
        assert.equal(dateSave.disabled, false);
      }
    }
    (async () => {
      for (const visit of [null, {id:'visit',date:'2026-12-01'}]) {
        await save(visit, false);
        await save(visit, true);
      }
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """
    subprocess.run(['node', '-e', script], check=True, timeout=10)
