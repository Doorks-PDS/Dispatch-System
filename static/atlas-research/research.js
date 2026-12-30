'use strict';

// All measurements, local media and navigation work without a network connection.
const select = (selector) => document.querySelector(selector);
const buttons = [...document.querySelectorAll('[data-mode]')];
const raw = select('#raw');
const svg = select('#velocity');
const observations = [...document.querySelectorAll('#values tbody tr')].map(row => ({
  label: row.cells[0].textContent,
  ...Object.fromEntries(Object.entries(row.dataset).map(([k, v]) => [k, Number(v)]))
}));

// Same Gaia-only Kepler fit as the paper. The independent FEROS spectra never enter this curve.
function prediction(day) {
  const period = 1351.0274830696;
  const k = 0.04327311398647;
  const h = -0.031487829819184;
  const eccentricity = Math.hypot(k, h);
  const omega = Math.atan2(h, k);
  const t = day + 2460817.7273979923 - 2457936.875;
  const mean = 331.4570699423 * Math.PI / 180 - omega + 2 * Math.PI * t / period;
  let E = mean;
  for (let i = 0; i < 10; i++) {
    E -= (E - eccentricity * Math.sin(E) - mean) / (1 - eccentricity * Math.cos(E));
  }
  const f = Math.atan2(Math.sqrt(1 - eccentricity ** 2) * Math.sin(E), Math.cos(E) - eccentricity);
  return 57.35124472818 + 18.273237232234 * (Math.cos(omega + f) + k);
}

const signed = v => (v > 0 ? '+' : '') + v.toFixed(1).replace('-', '−');
function draw() {
  const delta = buttons[1].getAttribute('aria-pressed') === 'true';
  const width = Math.max(240, svg.clientWidth);
  const height = width < 400 ? 234 : 266;
  const left = 40;
  const right = width - 27;
  const bottom = height - 34;
  const x = t => left + (right - left) * t / observations[2].day;
  const y = v => 20 + (bottom - 20) * (delta ? (3 - v) / 6 : (77 - v) / 12);
  const values = observations.map(row => {
    const rv = raw.checked && row.raw ? row.raw : row.rv;
    return delta ? rv - row.pred : rv;
  });
  const label = (n) => delta ? signed(n) : n.toFixed(1);
  svg.setAttribute('viewBox', [0, 0, width, height].join(' '));
  svg.setAttribute('height', height);
  svg.replaceChildren();
  function render(type, attrs, text) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', type);
    for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
    if (text !== undefined) el.textContent = text;
    svg.append(el);
  }

  const title = delta ? 'Measured minus predicted' : 'Radial velocity';
  select('#plot-title').firstChild.textContent = title + ' ';
  render('title', {id:'chart-title'}, title + ' in kilometers per second');
  render('desc', {id:'chart-desc'}, observations.map((r, i) =>
    r.label + ' 2025, ' + (delta ? 'difference ' : 'prediction ' + r.pred.toFixed(1) + ', measured ') + label(values[i])
  ).join('. '));
  const ticks = delta ? [-3, -1.5, 0, 1.5, 3] : [65, 68, 71, 74, 77];
  for (const v of ticks) {
    render('path', {d:'M' + left + ',' + y(v) + 'H' + right, class:'gridline'});
    render('text', {x:left - 11, y:y(v) + 4, 'text-anchor':'end'}, String(v).replace('-', '−'));
  }
  let path = '';
  for (let i = 0; i <= 100; i++) {
    const t = observations[2].day * i / 100;
    path += (i ? 'L' : 'M') + x(t) + ',' + y(delta ? 0 : prediction(t));
  }
  observations.forEach(r => {
    const cx = x(r.day);
    const yy = v => y(delta ? v - r.pred : v);
    render('line', {x1:cx, x2:cx, y1:yy(r.lo), y2:yy(r.hi), class:'interval'});
    for (const v of [r.lo, r.hi]) {
      render('line', {x1:cx - 5, x2:cx + 5, y1:yy(v), y2:yy(v), class:'cap'});
    }
  });
  render('path', {d:path, class:'model'});
  observations.forEach((r, i) => {
    const cx = x(r.day);
    const cy = y(values[i]);
    render('circle', {cx, cy, r:6, class:'point'});
    const end = i === 2;
    render('text', {x:cx + (end ? -9 : 9), y:cy - 12, 'text-anchor':end ? 'end' : 'start', class:'measure'}, label(values[i]));
    render('text', {x:cx, y:height - 8, 'text-anchor':'middle'}, r.label);
  });
  select('.legend .dot').textContent = delta ? 'FEROS minus model' : 'FEROS estimate';
  select('.legend .line').textContent = delta ? 'Zero difference' : 'Gaia prediction';
  const may = raw.checked ? observations[0].raw : observations[0].rv;
  select('#readout').textContent = delta
    ? 'Measured minus predicted in km/s, from May to September. ' + values.map(signed).join(', ') + '.'
    : raw.checked
      ? 'Same method · ' + (may - observations[2].rv).toFixed(1) + ' km/s drop. Forecast 6.7 km/s.'
      : 'Standard May estimate · ' + may.toFixed(1) + ' km/s. Forecast 74.8 km/s.';
}

select('.visual').hidden = false;
select('.switch').hidden = false;
select('#values').open = false;
buttons.forEach(button => button.addEventListener('click', () => {
  buttons.forEach(b => b.setAttribute('aria-pressed', String(button === b)));
  draw();
}));
raw.addEventListener('change', draw);
draw();
if (window.ResizeObserver) new ResizeObserver(draw).observe(svg);
else window.addEventListener('resize', draw);

// Each film is also an ordinary link when JavaScript is unavailable.
const player = select('#films video');
const newReel = select('#lens-video');
newReel.addEventListener('play', () => player.pause());
player.addEventListener('play', () => newReel.pause());
const films = [...document.querySelectorAll('.chapters a')];
const cover = select('.cover');
player.hidden = true;
cover.hidden = false;
cover.addEventListener('click', () => films[0].click());
films.forEach(film => film.addEventListener('click', event => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (!film.hasAttribute('aria-current')) {
    films.forEach(link => link.removeAttribute('aria-current'));
    film.setAttribute('aria-current', 'true');
    player.poster = film.dataset.poster;
    player.src = film.href;
    player.setAttribute('aria-label', film.querySelector('strong').textContent);
    select('#direct-film').href = film.href;
  }
  cover.hidden = true;
  player.hidden = false;
  player.scrollIntoView({block:'nearest'});
  player.focus({preventScroll:true});
  player.play().catch(() => player.focus());
}));

if (location.protocol !== 'file:' && location.pathname === '/static/atlas-research/index.html') {
  select('#atlas-home').hidden = false;
  select('#atlas-home').href = '/software';
  select('.brand').href = '/software';
}

// Locally straight track of the companion center behind the red giant.
// The projected offset in giant radii is not an eclipse depth.
const tilt = select('#tilt');
const presets = [...document.querySelectorAll('[data-angle]')];
function renderTilt() {
  const inclination = Number(tilt.value);
  const separation = 3.709 * Math.cos(inclination * Math.PI / 180) / (0.00465047 * 34.685);
  const y = 204 - 90 * separation;
  select('#center-path').setAttribute('transform', 'translate(0 ' + y + ')');
  select('#offset-line').setAttribute('d', 'M417 ' + y + 'V204');
  const degrees = inclination.toFixed(2) + '°';
  select('#inclination').textContent = degrees;
  tilt.setAttribute('aria-valuetext', degrees);
  const location = Math.abs(separation - 1) < 0.005 ? 'Near the edge'
    : separation > 1 ? 'Outside the disk'
    : separation < 0.005 ? 'Through the center' : 'Behind the disk';
  const distance = separation.toFixed(2);
  select('#impact').textContent = location + ' · Offset of ' + distance +
    (distance === '1.00' ? ' giant radius' : ' giant radii');
  select('#sky-detail').textContent = 'At ' + degrees + ' the center of the pair passes ' +
    location.toLowerCase() + '. The offset in giant radii is ' + distance + '.';
  presets.forEach(button => button.setAttribute('aria-pressed', String(Number(button.dataset.angle) === inclination)));
}
presets.forEach(button => button.addEventListener('click', () => {
  tilt.value = button.dataset.angle;
  renderTilt();
}));
tilt.addEventListener('input', renderTilt);
select('#tilt-controls').hidden = false;
renderTilt();

// The table doubles as a script-free version and the data source for the display.
// Each tile represents one simulation, sorted by outcome rather than observing time.
const trialRows = [...document.querySelectorAll('#trial-table tbody tr')];
const choices = [...document.querySelectorAll('input[name="mutual"]')];
const trialTiles = Array.from({length:256}, () => document.createElement('span'));
select('#trials').append(...trialTiles);
const notes = {
  '0': 'All 256 signals stood out. In 21 trials the search chose a period close to twenty days. One more missed the timing cutoff.',
  '2.5': 'Every pair still eclipsed, but changing the direction of the tilt made some dips too shallow to identify.',
  '5': 'From Earth, 72 pairs passed clear of each other. The search recovered 142 of the 184 pairs that did eclipse.',
  '10': 'Only 104 pairs eclipsed. We recovered 61 and missed or misidentified 43. The other 152 produced no eclipse at all.',
  '20': 'Only 48 pairs eclipsed from our point of view. The search recovered 30 of them.'
};
function renderTrials() {
  const angle = select('input[name="mutual"]:checked').value;
  const row = trialRows.find(item => item.cells[0].textContent === angle + '°');
  const [hits, missed, none] = [...row.cells].slice(1).map(cell => Number(cell.textContent));
  select('#found').textContent = hits;
  select('#lost').textContent = missed;
  select('#outside').textContent = none;
  select('#tilt-note').textContent = notes[angle];
  trialTiles.forEach((tile, i) => {
    tile.className = i < hits ? 'hit' : i < hits + missed ? 'miss' : 'none';
  });
}
choices.forEach(choice => choice.addEventListener('change', renderTrials));
renderTrials();
select('#trial-table').open = false;
select('#blind-interactive').hidden = false;

;(() => {
  function openStudyDetail() {
    const detail = { '#credits':'#credits details', '#transcripts':'#transcripts', '#lensing-script':'#lensing-script' }[location.hash];
    if (!detail) return;
    const node = document.querySelector(detail);
    if (node) { node.open = true; requestAnimationFrame(() => node.scrollIntoView({block:'start'})); }
  }
  window.addEventListener('hashchange',openStudyDetail);
  window.addEventListener('load',openStudyDetail);
  openStudyDetail();
})();
