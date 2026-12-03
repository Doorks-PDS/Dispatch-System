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
