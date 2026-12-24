// Keep the server-rendered storefront and checkout links usable without scripts.
(async () => {
  'use strict';
  const L = window.AtlasLanguage;
  const locale = document.getElementById('catalog-locale')?.value;
  if (!L || !locale || locale === 'en') return;
  const pack = await L.load(locale);
  if (!pack) return;
  const {header:h,lesson} = pack.ui;
  function localize(node) {
    node.lang = locale;
    node.dir = locale === 'ar' ? 'rtl' : 'ltr';
    return node;
  }
  const section = localize(document.getElementById('practice'));
  section.querySelector('.eyebrow').textContent = [h.free,L.names[locale],h.noLogin].join(' · ');
  section.querySelector('h2').textContent = h.title;
  section.querySelector('.practice-intro > p:not(.eyebrow)').textContent = h.blurb;
  section.querySelector('.button').firstChild.textContent = h.open+' ';
  section.querySelector('.plan-link').textContent = h.plan;
  section.querySelector('ol').setAttribute('aria-label',h.modules);
  for (const link of section.querySelectorAll('li a')) {
    const key = link.getAttribute('href').split('#').pop();
    const item = pack.cases[key];
    const line = link.querySelector('small');
    const minutes = line.textContent.match(/(\d+) min$/)?.[1];
    if (!minutes || !item) continue;
    line.textContent = item.area+' · '+minutes+' '+h.min;
    line.nextSibling.textContent = item.title;
  }
  localize(document.querySelector('a[href="#practice"]')).textContent = h.tryCase;
  for (const card of document.querySelectorAll('.course-rows article')) {
    const id = card.id.slice('course-'.length);
    if (!lesson[id]) continue;
    const text = document.createElement('p');
    text.className = 'course-application';
    const label = document.createElement('strong');
    label.textContent = lesson.applied;
    text.append(label,' · '+lesson[id]);
    card.querySelector('.single-copy').append(text);
  }
})();
