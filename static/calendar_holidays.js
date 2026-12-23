/* Display-only local calendar dates. Never contribute scheduling, leave or payroll data. */
(() => {
  'use strict';
  const fixed = {
    '01-01': ['Happy New Year', 'fireworks', 'plum'],
    '07-04': ['Independence Day', 'flag', 'blue'],
    '11-11': ['Veterans Day', 'medal', 'blue'],
    '12-24': ['Christmas Eve', 'moon', 'night'],
    '12-25': ['Merry Christmas', 'tree', 'pine'],
    '12-31': ['New Year’s Eve', 'clock', 'plum']
  };
  function holiday(day) {
    const m = day.getMonth()+1, n = day.getDate(), w = day.getDay();
    if (m===5 && w===1 && n>=25) return ['Memorial Day','flag','blue'];
    if (m===9 && w===1 && n<=7) return ['Labor Day','helmet','amber'];
    if (m===11 && w===4 && n>=22 && n<=28) return ['Happy Thanksgiving','pumpkin','amber'];
    return fixed[String(m).padStart(2,'0')+'-'+String(n).padStart(2,'0')];
  }

  // Local artwork only. A single compact silhouette remains legible in the split weekend.
  const star = '<path fill="#f4b744" d="M32 1l3 6 7 1-5 5 1 7-6-4-6 4 1-7-5-5 7-1z"/>';
  const spark = '<path fill="currentColor" d="M8 4l2 6 5 2-5 2-2 6-2-6-5-2 5-2zM55 27l2 5 5 2-5 2-2 5-2-5-5-2 5-2z"/>';
  const art = {
    tree: '<rect x="28" y="45" width="8" height="16" rx="2" fill="#996234"/><path fill="#116051" d="M32 12L13 33h8L7 51q25 9 50 0L43 33h8z"/><path fill="#26845d" d="M32 9L14 31q18 6 36 0z"/><path fill="none" stroke="#f6d483" stroke-width="2.5" d="M18 38q18 5 27-7M14 45q21 10 35-2"/><g fill="#e5393c"><circle cx="25" cy="29" r="3.5"/><circle cx="38" cy="39" r="3.5"/><circle cx="23" cy="49" r="3.5"/></g>'+star+spark,
    moon: '<path fill="#ffc760" d="M43 8a24 24 0 1 0 12 37A26 26 0 0 1 43 8"/><path fill="#23476a" d="M40 23L28 42h6L22 57h37L47 42h6z"/>'+spark+'<circle cx="18" cy="6" r="2" fill="#5074ad"/>',
    fireworks: Array.from({length:12},(_,i)=>'<path transform="rotate('+i*30+' 32 32)" d="M32 21v-'+(i%2?8:14)+'" stroke="'+['#803f91','#ef8954','#4d67bb'][i%3]+'" stroke-width="4.5" stroke-linecap="round"/>').join('')+'<circle cx="32" cy="32" r="6" fill="#efab33"/><path d="M7 6v8M3 10h8M54 48v10M49 53h10" stroke="#cb518b" stroke-width="3"/>',
    clock: '<circle cx="32" cy="33" r="24" fill="#564487"/><circle cx="32" cy="33" r="19" fill="#fff"/><path fill="none" d="M32 18v15l-9-10" stroke="#564487" stroke-width="4" stroke-linecap="round"/><circle cx="32" cy="33" r="3" fill="#f09043"/>'+spark,
    flag: '<path d="M10 58V7" stroke="#213f66" stroke-width="5" stroke-linecap="round"/><path d="M13 10q11-5 22-1t22-1v31q-10 5-22 1t-22 1z" fill="#c6424e"/><path d="M13 19q11-5 22-1t22-1M13 31q11-5 22-1t22-1" fill="none" stroke="#fff" stroke-width="5"/><path d="M13 10q9-4 20-2v18q-10-2-20 2z" fill="#284b7e"/><path d="M17 14h12M17 21h12" stroke="#fff" stroke-width="3" stroke-dasharray="3 2"/>',
    medal: '<path d="M8 5h14l19 28H27z" fill="#bd3949"/><path d="M42 5h14L37 33H23z" fill="#2e5089"/><circle cx="32" cy="41" r="18" fill="#e0922c"/><circle cx="32" cy="41" r="14" fill="#ffe095"/><path d="M32 30l3 7 8 1-6 5 2 8-7-4-7 4 2-8-6-5 8-1z" fill="#a15b15"/>',
    helmet: '<path d="M8 44v-6a24 24 0 1 1 48 0v6" fill="#ec8e1c"/><path d="M16 37V26q2-7 8-9v20M28 38V11h8v27" fill="#ffca49"/><rect x="3" y="42" width="58" height="10" rx="5" fill="#b85614"/><rect x="4" y="41" width="56" height="6" rx="3" fill="#ffb730"/>',
    pumpkin: '<path d="M31 23q2-10 12-15" fill="none" stroke="#65511c" stroke-width="6"/><path fill="#457750" d="M31 19Q18 19 16 5q13 0 15 14"/><ellipse cx="19" cy="37" rx="15" ry="18" fill="#cd541a"/><ellipse cx="45" cy="37" rx="15" ry="18" fill="#cd541a"/><ellipse cx="32" cy="37" rx="13" ry="21" fill="#fa8c22"/><path d="M30 22q-7 11-4 20" stroke="#ffcf63" fill="none" stroke-width="4" stroke-linecap="round"/>'
  };
  function mark(day, cell, button, items) {
    const event = holiday(day);
    if (!event) return;
    const [title, symbol, palette] = event;
    cell.dataset.holiday = palette;
    cell.title = title + ' · ' + cell.title;
    button.setAttribute('aria-label',button.getAttribute('aria-label')+' · '+title);
    const box=document.createElement('div');
    box.className='cal-holiday';
    box.setAttribute('aria-hidden','true');
    box.innerHTML='<div><svg viewBox="0 0 64 64" focusable="false">'+art[symbol]+'</svg><span></span></div>';
    box.querySelector('span').textContent=title;
    items.append(box);
  }
  function daily(date, host) {
    const event=holiday(new Date(date+'T12:00:00'));
    if(!event) return;
    const banner=document.createElement('div');
    banner.className='cal-holiday-daily';
    banner.dataset.holiday=event[2];
    banner.innerHTML='<svg viewBox="0 0 64 64" aria-hidden="true">'+art[event[1]]+'</svg>';
    banner.append(event[0]);
    host.append(banner);
  }
  if (typeof module!=='undefined' && module.exports) module.exports=holiday;
  if (typeof window!=='undefined') window.DoorksHolidays=Object.freeze({mark,daily});
})();
