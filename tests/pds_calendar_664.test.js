const test = require('node:test');
const assert = require('node:assert/strict');
global.window = {};
require('../static/pds_calendar_rail.js');
for (const office of [true,false]) {
  test('Every date occurs once in '+(office?'Saturday–Friday':'Sunday–Saturday')+' rows across 24 years', () => {
    for (let y=2017;y<=2040;y++) for (let m=0;m<12;m++) {
      const month=new Date(y,m,1,12);
      const [start,end]=window.PdsCalendarRail.bounds(month,office);
      assert.equal(start.getDay(),office?6:0);
      assert.equal(end.getDay(),office?5:6);
      const days=[];
      let cells=0;
      for(const d=new Date(start);d<=end;d.setDate(d.getDate()+1)) {
        if(d.getMonth()===m)days.push(d.getDate());
        cells++;
      }
      assert.deepEqual(days,Array.from({length:new Date(y,m+1,0).getDate()},(_,i)=>i+1));
      assert.equal(cells%7,0);assert.ok(cells>=28 && cells<=42);
    }
  });
}
