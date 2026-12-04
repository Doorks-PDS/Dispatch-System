const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/pds_door_directory.js'),'utf8'),{window,Intl});
const {group,identities}=window.PdsDoorDirectory;

test('grouping keeps two suites and preserves separate opening records and histories',()=>{
  const rows=[
    {customer:'Example',address:'10 Main St., Suite 6',door_location:'Front',history:[{id:'one'}]},
    {customer:'example',address:'10 Main Street, Ste 6',door_location:'Front',history:[{id:'two'}]},
    {customer:'Example',address:'10 Main Street, Ste 66',door_location:'Front'}
  ];
  const [customer]=group(rows);
  assert.equal(customer.sites.size,2);
  assert.equal(customer.count,3);
  assert.equal(customer.sites.get('10 main st ste 6').records[1],rows[1]);
});

test('search keeps ambiguous historic names separate from same-name account IDs',()=>{
  const rows=[{customer:'Example',customer_id:'A'}, {customer:'Example',customer_id:'B'}, {customer:'Example'}];
  const known=identities(rows);
  assert.equal(group(rows,known).length,3);
  assert.equal(group([rows[0],rows[2]],known).length,2);
  assert.equal(group(rows.slice(1)).length,1);
});
