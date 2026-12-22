const test=require('node:test');
const assert=require('node:assert/strict');
const {recommendedTime,spokenRange,bindRecommendedTime}=require('../static/pds_field_forms.js');

test('voice notes separate visit times from measurements, opening hours and return windows',()=>{
  for(const text of ['Need 15–20 inch screws.','Installed kick plates on doors 14 to 18.',
      'Quote 15 to 20 labor hours.', 'Need the 12-24 screws.','Building hours are 8 AM to 5 PM.',
      'Please come back 8 AM to 10 AM next Tuesday.', 'Return visit from 1 PM to 3 PM.',
      'I was there 8 to 9 AM.', 'First 8 am to 9 am. Then back 2 pm to 3 pm.']){
    assert.equal(spokenRange(text),null,text);
  }
  for(const [text,times] of [
      ['Arrived at eight fifteen AM and left at ten thirty AM.', ['08:15','10:30']],
      ['Time in 815am, time out 1045am. Need 15-20 inch screws.', ['08:15','10:45']],
      ['Worked from 14:15 to 16:45. Return tomorrow 8 AM to 10 AM.', ['14:15','16:45']],
      ['Time in was nine a.m., time out was noon.', ['09:00','12:00']],
      ['Started at 11:45 PM and finished at 1:15 AM.', ['23:45','01:15']]
  ]) assert.deepEqual(spokenRange(text),times,text);
});
test('future work fills a complete time and crew or asks for review',()=>{
  for(const [text,expected] of [
    ['Allow two and a half hours with two guys.','2.5 hours · two guys'],
    ['Allow two hours and a half for two technicians.','2.5 hours · two technicians'],
    ['We need 1 hour and forty five minutes, crew.','1 hour and 45 minutes · crew'],
    ['Took 2 hours yesterday. Should take an hour and a half to fix it.','1.5 hours'],
    ['Budget one hour 30 minutes with a single tech.','1 hour 30 minutes · single tech'],
    ['Allow two techs for 1h 30m.','1h 30m · two techs'],
    ['Time required is forty-five minutes for one tech.','45 minutes · one tech'],
    ['Two guys for 3 hours.','3 hours · two guys'],
    ['Allow an hour for the return visit.','1 hour'],
    ['Allow 45 minutes to adjust a single exit.','45 minutes']
  ])assert.equal(recommendedTime(text),expected,text);
  for(const s of ['Spent two hours onsite.', 'Allow 2 hours each, two techs.',
    'Allow two hours for two techs plus another 30 minutes.', 'Allow two hours unless we need a helper.',
    'Need 1 hour per door with a crew.', 'Do not quote 2 hours for two technicians.',
    'Allow 3 hours with three techs.', 'Allow an hour or two hours for two guys.',
    'We need two technicians for an hour and ninety minutes.', 'Allow 0 hours with a crew.',
    'Time needed 2 hours, actually 3.', '2 hours 30 minutes yesterday.',
    'Quote 1 to 3 hours crew.', 'I need 45 minutes if we get access.',
    'Allow 1.5 hours and 30 minutes, crew.'])assert.equal(recommendedTime(s),'',s);
});
test('correction keeps manual labor edits when the transcript changes',()=>{
  const field=new EventTarget(), transcript=new EventTarget();
  field.value='';transcript.value='Allow two hours.';
  const sync=bindRecommendedTime(transcript,field);
  sync();assert.equal(field.value,'2 hours');
  transcript.value='Allow two hours with three techs.';sync();assert.equal(field.value,'');
  field.value='3 hours with two techs';field.dispatchEvent(new Event('input'));
  transcript.value='Allow 45 min.';sync();assert.equal(field.value,'3 hours with two techs');
});
