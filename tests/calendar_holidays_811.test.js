const test = require('node:test');
const assert = require('node:assert/strict');
const holiday = require('../static/calendar_holidays.js');

// Calendar dates, not observed closures. These years include leap days and all
// seven possible dates for the last Monday of May and fourth Thursday in November.
const dates = [
  [2024, 27, 2, 28], [2025, 26, 1, 27], [2026, 25, 7, 26],
  [2027, 31, 6, 25], [2028, 29, 4, 23], [2029, 28, 3, 22],
  [2030, 27, 2, 28], [2031, 26, 1, 27], [2032, 31, 6, 25],
  [2033, 30, 5, 24]
];
for (const [year, memorial, labor, thanksgiving] of dates) {
  test('Only actual holiday dates receive artwork in ' + year, () => {
    const expected = {
      '1/1': ['Happy New Year', 'fireworks', 'plum'],
      ['5/'+memorial]: ['Memorial Day', 'flag', 'blue'],
      '7/4': ['Independence Day', 'flag', 'blue'],
      ['9/'+labor]: ['Labor Day', 'helmet', 'amber'],
      '11/11': ['Veterans Day', 'medal', 'blue'],
      ['11/'+thanksgiving]: ['Happy Thanksgiving', 'pumpkin', 'amber'],
      '12/24': ['Christmas Eve', 'moon', 'night'],
      '12/25': ['Merry Christmas', 'tree', 'pine'],
      '12/31': ['New Year’s Eve', 'clock', 'plum']
    };
    let found = 0;
    for (const day = new Date(year,0,1,12); day.getFullYear() === year; day.setDate(day.getDate()+1)) {
      const key = (day.getMonth()+1)+'/'+day.getDate(), instant = day.getTime();
      const result = holiday(day);
      assert.deepEqual(result, expected[key], key);
      assert.equal(day.getTime(), instant);
      if (result) found++;
    }
    assert.equal(found, 9);
  });
}
