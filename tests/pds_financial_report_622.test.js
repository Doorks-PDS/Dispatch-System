const {test} = require('node:test');
const assert = require('node:assert/strict');
global.window = {};
require('../static/pds_office_review_635.js');
require('../static/pds_financial_report.js');

const inDecember = date => date.startsWith('2026-12');
test('period totals keep issued tax, receipts, bills, and payments distinct', () => {
  const invoice={number:'JS00123',date:'2026-12-01',customer:'Client',calculation_verified:true,
    resend_accepted:true,pdf_verified:true,subtotal:'240.00',total:'243.10',tax:'3.10',
    taxable_sales:'40.00',nontaxable_sales:'200.00',tax_rate:'7.75'};
  const receipt={amount:9.99,date:'2026-12-01',authorization_status:'Authorized',document_type:'Receipt'};
  const bill={date:'',bill_date:'2026-12-02',bill_number:'123',supplier:'Vendor',amount:40,balance:30,status:'Open'};
  const payment={party:'Vendor',date:'2026-12-02',reference_id:'123',amount:10,direction:'sent'};
  const {totals,review}=window.PDSFinancialReport.summarize({
    invoices:[invoice,{...invoice,resend_accepted:false},{...invoice,date:'2026-11-01'}],
    receipts:[receipt,{...receipt,authorization_status:'Pending'},{...receipt,document_type:'Packing Slip'},{...receipt,deleted_at:'2026-12-08'}],
    bills:[bill,{...bill,status:'Voided'},{...bill,bill_date:'2026-11-12',balance:5}],
    payments:[payment,{...payment,direction:'received',amount:19},{...payment,date:'2026-11-06'}],
    receivables:[{invoice_total:50,paid_amount:20,invoice_date:'2026-10-01'}]
  },inDecember);
  assert.deepEqual(totals,{sales:24000,tax:310,taxable:4000,nontaxable:20000,expenses:999,bills:4000,incoming:1900,outgoing:1000,ar:3000,ap:3500});
  assert.equal(review.length,2);
});
test('a missing source differs from a loaded empty register',()=>{
  const {totals}=window.PDSFinancialReport.summarize({receipts:[],receivables:[]},inDecember);
  assert.equal(totals.tax,null);
  assert.equal(totals.incoming,null);
  assert.equal(totals.expenses,0);
  assert.equal(totals.ar,0);
});

test('a split receipt keeps discounts and the unallocated remainder in the correct categories',()=>{
  const receipt={vendor:'Mixed Supply',date:'2026-12-02',authorization_status:'Authorized',amount:52.25,category:'Parts',
    expense_lines:[{description:'Arm',amount:40},{description:'Drill bit',category:'Tools',amount:12},
                   {description:'Tool discount',category:'Tools',amount:-2}]};
  const {totals,entries}=window.PDSFinancialReport.summarize({receipts:[receipt]},inDecember);
  assert.equal(totals.expenses,5225);
  assert.deepEqual(entries.map(e=>[e.category,e.amount]),[['Parts',4225],['Tools',1000]]);
});
