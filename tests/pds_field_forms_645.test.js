const {test} = require('node:test');
const assert = require('node:assert/strict');
const {parseTime, spokenRange} = require('../static/pds_field_forms.js');

test('typed clock preserves explicit periods and validates a 24-hour clock', () => {
  for (const [value, period, expected] of [
    ['830','AM','08:30'],['815','PM','20:15'],['12','AM','00:00'],['12:05','PM','12:05'],
    ['16:45','','16:45'],['00:10','','00:10'],['9 p.m.','','21:00'],['2440','',''],
    ['1130','',''],['12:73','AM',''],['1.5h','AM',''],['18pm','','']
  ]) assert.equal(parseTime(value,period),expected,value);
});
test('extracts one unambiguous actual visit range', () => {
  assert.deepEqual(spokenRange('Worked from 8:15 AM to 10:30 AM.'),['08:15','10:30']);
  assert.deepEqual(spokenRange('8 a.m. and 10 a.m.'),['08:00','10:00']);
  assert.deepEqual(spokenRange('Arrived at 9 PM and left at 01:15 AM.'),['21:00','01:15']);
  assert.deepEqual(spokenRange('We worked 14:10–16:25.'),['14:10','16:25']);
  for(const s of ['2 hours.','8 to 10 AM','Return tomorrow from 8 a.m. to 10 a.m.',
                  '9 am to 11 am and 1 pm to 3 pm','8 am to 8 am','Cost range 15 to 20 hours.', '8 AM to 10 AM tomorrow.'])
    assert.equal(spokenRange(s),null,s);
});

test('Now rounds on the quarter-hour boundaries, across noon and midnight', () => {
  const {roundedClock} = require('../static/pds_field_forms.js');
  for (const [hour, minute, expected] of [
    [8, 14, '08:00'], [8, 15, '08:30'], [8, 44, '08:30'], [8, 45, '09:00'],
    [11, 45, '12:00'], [23, 59, '00:00'], [0, 0, '00:00']
  ]) assert.equal(roundedClock(new Date(2026, 11, 4, hour, minute, 59)), expected);
});
