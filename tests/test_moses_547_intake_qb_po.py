"""PDS intake keeps internal job numbers separate from customer references."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_node(source):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not available')
    run = subprocess.run(
        [node, '-'], input=source, cwd=ROOT, capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


# Only DOM operations used by the actual review component; no application logic.
DOM = r"""
class Element {
  constructor(tag='input', value='') {
    this.tagName=tag; this.value=value; this.children=[]; this.events=[];
    this.listeners={}; this.dataset={}; this.style={}; this.attributes={};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children=[...children]; }
  setAttribute(name,value) { this.attributes[name]=value; }
  addEventListener(name,handler) { this.listeners[name]=handler; }
  dispatchEvent(event) { this.events.push(event.type); this.listeners[event.type]?.(event); }
  querySelector() { return null; }
}
const descendants=node=>node.children.flatMap(child=>[child,...descendants(child)]);
global.document={createElement:tag=>new Element(tag)};
global.Event=class { constructor(type) { this.type=type; } };
global.fetch=()=>{throw Error('Review must not save or send a request');};
"""


def test_document_intake_assigns_an_internal_number_and_preserves_review():
    js = (ROOT / 'static/app.js').read_text()
    assert 'id="nj_job_number" placeholder="Assigned when saved"' in js
    assert "const manual=activePlatform!=='pds' && intakeKind()==='dispatch' && !scheduled" in js
    assert 'newJobNumberInput.required=manual' in js
    assert 'Customer PO / Work Order #' in js
    assert 'pdsDispatchOneReview' in js
    assert 'window.MosesIdentityReview.fillDispatch' in js


@pytest.mark.parametrize('reference_key', [
    'po_number', 'purchase_order_number', 'work_order_number',
    'customer_job_number', 'job_number',
])
def test_extracted_customer_reference_never_populates_internal_job_number(reference_key):
    result = run_node(DOM + r"""
const fs=require('node:fs'), vm=require('node:vm');
const app=fs.readFileSync('static/app.js','utf8');
const start=app.indexOf('// pdsDispatchOneReview:');
const end=app.indexOf('// Preserve the document as a job attachment when Save is clicked.',start);
if(start<0 || end<=start)throw Error('Dispatch intake review block missing');
const block=app.slice(start,end);
function review(internal, existingPo) {
  const inputs={
    '#nj_job_number':new Element('input',internal), '#nj_po':new Element('input',existingPo),
    '#nj_date':new Element('input',''),
    '#nj_contact':new Element('input','Staff-entered contact'), '#nj_phone':new Element(),
    '#nj_email':new Element('input','staff@example.com'), '#nj_office_notes':new Element(),
  };
  inputs['#nj_job_number'].required=false; // PDS assigns a number on save.
  let identityMounts=0, matchMounts=0;
  const fields={contact:'Extracted contact',phone:' 555-0100 ',email:'extracted@example.com',
    office_notes:' Leave at reception ',job_notes:' Check closer ',date:'2026-12-05'};
  fields[REFERENCE_KEY]=' CUSTOMER-123 ';
  const ta=new Element('textarea',internal?'Existing technician instructions':'');
  const statusBox={textContent:''};
  const context={activePlatform:'pds',directive:'',result:{fields},fields,ta,statusBox,document,Event,fetch,customers:[],contacts:[],knownAddresses:[],
    newJobCustomerInput:new Element(),addressInput:new Element(),
    card:{querySelector:id=>inputs[id]||null},aiPanel:new Element('section'),
    window:{MosesIdentityReview:{fillDispatch:()=>identityMounts++},MosesDocumentMatch:{mount:()=>matchMounts++}}};
  vm.runInNewContext(block,context);
  return {job:inputs['#nj_job_number'].value,required:inputs['#nj_job_number'].required,
    jobEvents:inputs['#nj_job_number'].events,po:inputs['#nj_po'].value,
    contact:inputs['#nj_contact'].value,phone:inputs['#nj_phone'].value,
    email:inputs['#nj_email'].value,officeNotes:inputs['#nj_office_notes'].value,
    date:inputs['#nj_date'].value,notes:ta.value,status:statusBox.textContent,identityMounts,matchMounts};
}
console.log(JSON.stringify([review('',''),review('PDS-456','STAFF-PO')]));
""".replace('REFERENCE_KEY', json.dumps(reference_key)))
    blank, existing = result
    assert blank['job'] == ''
    assert existing['job'] == 'PDS-456'
    assert blank['po'] == 'CUSTOMER-123'
    assert existing['po'] == 'STAFF-PO'
    assert blank['notes'] == 'Check closer'
    assert existing['notes'] == 'Existing technician instructions'
    for reviewed in result:
        assert reviewed['required'] is False
        assert reviewed['date'] == ''  # No explicit scheduling instruction.
        assert reviewed['jobEvents'] == []
        assert reviewed['contact'] == 'Staff-entered contact'
        assert reviewed['email'] == 'staff@example.com'
        assert reviewed['phone'] == '555-0100'
        assert reviewed['officeNotes'] == 'Leave at reception'
        assert 'No job has been saved.' in reviewed['status']
        assert reviewed['identityMounts'] == reviewed['matchMounts'] == 1


def test_pds_po_create_and_import_are_distinct_actions():
    js = (ROOT / 'static/app.js').read_text()
    assert "poButton.textContent='Purchase Order'" in js
    assert "alternateUpload.textContent='Alternate'" in js
    assert "renderDocumentVault('pds',type," in js
    assert "['Packing Slip','Packing Slip']" in js
    assert "form.elements.job_number.value=ref.job_number||''" in js
    assert "form.elements.document_number.value=ref.po_number||''" in js
    assert "if(!item&&platform==='pds'&&window.__pdsJobPODraft)" in js
    assert "if(canManagePO && ((isPds&&window.__pdsJobPODraft)||openNew))edit(null)" in js


def test_identity_review_search_and_apply_require_user_action():
    result = run_node(DOM + r"""
const match=require('./static/moses_identity_review.js');
const records=[{company_name:'The Irvine Company'},{company_name:'Irvine Construction'},{company_name:'North Italia'}];
const candidates=match.companyCandidates('Irvine Company',records);
const host=new Element('section'), customerInput=new Element(), addressInput=new Element();
const statusBox={textContent:''};
global.confirm=()=>{throw Error('Empty identity fields do not need replacement confirmation');};
match.mount({host,fields:{customer:'Irvine Company',address:'100 Main Street'},customers:records,
  addresses:[{customer:'The Irvine Company',address:'100 Main St'},{customer:'North Italia',address:'200 Oak St'}],
  customerInput,addressInput,statusBox});
const nodes=descendants(host), searches=nodes.filter(x=>x.tagName==='input');
const button=nodes.find(x=>x.dataset.mosesIdentityApply==='true');
const before={customer:customerInput.value,address:addressInput.value};
const lists=nodes.filter(x=>x.tagName==='datalist');
const suggestions=lists.map(list=>list.children.map(x=>x.value));
button.dispatchEvent(new Event('click'));
console.log(JSON.stringify({candidates,before,suggestions,types:searches.map(x=>x.type),
  buttonType:button.type,customer:customerInput.value,address:addressInput.value,
  customerEvents:customerInput.events,addressEvents:addressInput.events,status:statusBox.textContent}));
""")
    assert result['candidates'][0]['value'] == 'The Irvine Company'
    assert all(x['value'] != 'North Italia' for x in result['candidates'])
    assert result['before'] == {'customer': '', 'address': ''}
    assert result['types'] == ['search', 'search']
    assert result['buttonType'] == 'button'
    assert 'North Italia' in result['suggestions'][0]
    assert '100 Main St' in result['suggestions'][1]
    assert '200 Oak St' not in result['suggestions'][1]
    assert result['customer'] == 'The Irvine Company'
    assert result['address'] == '100 Main Street'
    assert result['customerEvents'] == ['input', 'change']
    assert result['addressEvents'] == ['input', 'change']
    assert 'No customer record created.' in result['status']


@pytest.mark.parametrize('answers, expected', [
    ([False], ['Original customer', 'Original address']),
    ([True, False], ['Original customer', 'Original address']),
    ([True, True], ['New customer', '100 New Street']),
])
def test_identity_review_preserves_existing_details_when_replacement_is_declined(answers, expected):
    result = run_node(DOM + r"""
const match=require('./static/moses_identity_review.js');
const host=new Element('section'), customerInput=new Element('input','Original customer');
const addressInput=new Element('input','Original address'), prompts=[],answers=ANSWERS;
global.confirm=message=>{prompts.push(message);return answers.shift();};
match.mount({host,fields:{customer:'New customer',address:'100 New Street'},customers:[],addresses:[],
  customerInput,addressInput,statusBox:{textContent:''}});
const button=descendants(host).find(x=>x.dataset.mosesIdentityApply==='true');
button.dispatchEvent(new Event('click'));
console.log(JSON.stringify({values:[customerInput.value,addressInput.value],prompts,
  events:customerInput.events.concat(addressInput.events)}));
""".replace('ANSWERS', json.dumps(answers)))
    assert result['values'] == expected
    assert len(result['prompts']) == len(answers)
    if not all(answers):
        assert result['events'] == []
