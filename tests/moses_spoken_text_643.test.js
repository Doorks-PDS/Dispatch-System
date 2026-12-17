const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm');
const env={window:{}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/moses_spoken_text.js'),'utf8'),env);
const {format,summary}=env.window.MosesSpokenText;
test('job references are spoken in dispatch pairs or digits, without touching dates or amounts',()=>{
  assert.equal(format('Job #1226-2 on 2026-12-02, total $1,226.00.'),'Job twelve twenty six dash two on 2026-12-02, total $1,226.00.');
  assert.equal(format('1226-2','digits'),'one two two six dash two');
  assert.equal(format('0926-02'),'zero nine twenty six dash zero two');
  assert.equal(format('Part AD1226-2 fits.'),'Part AD1226-2 fits.');
  assert.equal(format('QB invoice #000458.'),'QB invoice number zero zero zero four five eight.');
});
test('full chat and compact replies keep the spoken message useful',()=>{
  assert.equal(summary('Scheduled for tomorrow.'),'Scheduled for tomorrow.');
  const long='The first stop is Irvine Company. '+'The next stop is in Oceanside. '.repeat(27);
  assert.ok(summary(long).startsWith('The first stop is Irvine Company.'));
  assert.ok(summary(long).endsWith('The rest is in the chat.'));
  assert.equal(format('**First job**\n[Open the ticket](/calendar)'), 'First job\nOpen the ticket');
});
test('structured schedules give only the count until the dispatcher requests details',()=>{
  const {playback,chunks}=env.window.MosesSpokenText;
  const schedule={title:'PDS · Monday, December 7',total:7};
  const detail='The full visit is at the loading dock. '.repeat(140);
  const result=playback(detail,{schedule_card:schedule});
  assert.match(result.text,/7 visits/);
  assert.doesNotMatch(result.text,/loading dock/);
  assert.match(result.text,/read it/);
  assert.equal(result.label,'Read full schedule');
  assert.equal(chunks(detail).join(''),detail);
  assert.equal(playback('Saved.').text,'Saved.');
  assert.equal(playback(detail).label,'Read full reply');
  assert.equal(playback('',{schedule_card:{...schedule,total:0}}).label,'Read aloud');
});

test('a spoken request to read is distinct from approval',()=>{
  const {wantsFullRead}=env.window.MosesSpokenText;
  for(const text of ['read it','Yes, read it','Read the full schedule please'])assert.ok(wantsFullRead(text));
  for(const text of ['yes','yes confirm','confirm','read the invoice and send it'])assert.ok(!wantsFullRead(text));
});

test('Moses Center speaks actionable counts and keeps customer details on screen',()=>{
  const {playback}=env.window.MosesSpokenText;
  const counts='You have 6 new inquiries. Review 3 potential estimates, 1 potential sales lead and 2 potential dispatches.';
  const answer=counts+'\n1. Private customer · Door repair';
  const spoken=playback(answer,{workspace:'pds',review_summary:counts});
  assert.equal(spoken.text,counts);
  assert.equal(spoken.label,'Read full reply');
  assert.equal(playback(answer,{workspace:'sdc',review_summary:counts}).text,answer);
});
