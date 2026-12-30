/* Atlas public storefront: real demos and a short inquiry. No business-data access. */
(() => {
  'use strict';
  const studyNotes = document.querySelector('#research .atlas-evidence');
  studyNotes?.addEventListener('toggle', () => {
    if (!studyNotes.open) studyNotes.querySelector('video')?.pause();
  });
  const form = document.getElementById('lead');
  if (location.pathname === '/software' && location.hash) {
    const key = location.hash.slice(1);
    const page = ['lead','inquire'].includes(key) ? 'contact' :
      ['learning','paths','course-list','on-site-training'].includes(key) ? 'learning' :
      ['software','features','screens','how-it-works','atlas-moses-workflows','quickbooks-desktop'].includes(key) ? 'custom' : '';
    if (page) { location.replace('/software/' + page + location.search + location.hash); return; }
  }
  function revealSection() {
    const target = document.getElementById(location.hash.slice(1));
    if (!target) return;
    let detail = target.closest('details');
    while (detail) { detail.open = true; detail = detail.parentElement.closest('details'); }
    target.scrollIntoView();
  }
  // On small screens a floating chat button covers course actions and form controls.
  const chat = document.getElementById('atlas-moses-chat-widget');
  const header = document.querySelector('.site-header .nav');
  if (header && chat) {
    const mobile = window.matchMedia('(max-width:720px)');
    function positionChat() {
      const parent = mobile.matches ? header : document.body;
      if (chat.parentElement !== parent) parent.append(chat);
    }
    positionChat();
    mobile.addEventListener('change',positionChat);
  }
  const finder = document.getElementById('course-finder');
  if (finder) {
    const search = document.getElementById('course-search');
    const level = document.getElementById('course-level');
    const cards = Array.from(document.querySelectorAll('.course-rows [data-level]'));
    const normalize = text => text.toLocaleLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'');
    const corpus = cards.map(card => normalize(card.id+' '+card.querySelector('.single-copy').textContent+' '+card.querySelector('ul').textContent));
    function filterCourses() {
      const words = normalize(search.value.trim()).split(/\s+/);
      let count = 0;
      cards.forEach((card,i) => {
        card.hidden = Boolean(level.value && card.dataset.level !== level.value) || !words.every(word => corpus[i].includes(word));
        if (!card.hidden) count++;
      });
      document.getElementById('course-count').textContent = count+' of '+cards.length+' courses';
      document.getElementById('no-courses').hidden = count > 0;
    }
    function clearCourses() {
      search.value = '';
      level.value = '';
      filterCourses();
    }
    search.addEventListener('input',filterCourses);
    level.addEventListener('change',filterCourses);
    document.getElementById('course-clear').addEventListener('click',()=>{clearCourses();search.focus();});
    for(const link of document.querySelectorAll('[data-course-link]')) link.addEventListener('click',clearCourses);
    window.addEventListener('hashchange',()=>{
      const target = document.getElementById(location.hash.slice(1));
      if (cards.includes(target) && target.hidden) clearCourses();
    });
    filterCourses();
    finder.hidden = false;
  }
  if (location.hash) revealSection();
  window.addEventListener('hashchange', revealSection);
  if (form) {
  const status = document.getElementById('result');
  const fields = document.getElementById('inquiry-fields');
  const confirmation = document.getElementById('inquiry-success');
  const submit = form.querySelector('[type="submit"]');
  const query = new URLSearchParams(location.search);
  let sending = false;
  const attribution = () => {
    for (const name of ['utm_source', 'utm_medium', 'utm_campaign']) {
      form.elements[name].value = (query.get(name) || '').slice(0, 100);
    }
    // Never send arbitrary URL parameters (e.g. an accidentally pasted access key).
    const params = new URLSearchParams();
    for (const name of ['topic','product','locale','utm_source','utm_medium','utm_campaign']) {
      if (query.has(name)) params.set(name, query.get(name));
    }
    form.elements.landing_page.value = (location.pathname + (params.size ? '?' + params : '')).slice(0, 300);
  };
  attribution();
  const notes = form.elements.notes;
  const defaultNotesPrompt = notes.placeholder;
  function updateNotesPrompt() {
    const learning = form.elements.package.value === 'Atlas Learning';
    form.elements.company.required = !learning;
    document.getElementById('learner-optional').hidden = !learning;
    if (!learning && notes.value.trim() === notes.dataset.learningNote) notes.value = '';
    notes.placeholder = learning ? 'Ask about a course, enrollment or access. Never share your access key.'
      : form.elements.package.value === 'On-site AI training'
      ? 'City, team size, and an office task you’d like to practice.'
      : defaultNotesPrompt;
  }
  form.elements.package.addEventListener('change', updateNotesPrompt);
  const topic = query.get("topic");
  function restoreTopic() {
    if ([...form.elements.package.options].some(o => o.value === topic)) form.elements.package.value = topic;
    if (topic === 'Atlas Learning' && notes.dataset.learningNote && !notes.value) notes.value = notes.dataset.learningNote + '\n';
    updateNotesPrompt();
  }
  restoreTopic();
  const website = form.elements.company_website;
  function normalizeWebsite() {
    const value = website.value.trim();
    if (/^[a-z0-9-]+(?:[.][a-z0-9-]+)+(?:[/?#][^\s]*)?$/i.test(value)) website.value='https://'+value;
  }
  website.addEventListener('change',normalizeWebsite);
  website.addEventListener('keydown',event=>{if (event.key==='Enter') normalizeWebsite();});
  form.addEventListener('invalid', event => {
    const extra = event.target.closest('details');
    if (extra) extra.open=true;
  }, true);
  for (const link of document.querySelectorAll('[data-learning]')) {
    link.addEventListener('click', event => {
      if (link.dataset.checkout || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      confirmation.hidden = true;
      fields.hidden = false;
      form.elements.package.value = link.dataset.learning;
      updateNotesPrompt();
      if (location.hash !== link.hash) history.pushState(null, '', link.hash);
      document.getElementById('inquire').scrollIntoView();
      form.elements.contact.focus({preventScroll: true});
    });
  }
  const fieldNames = {company: 'Business name', contact: 'Your name', email: 'Email', phone: 'Phone', company_website: 'Website', notes: 'Project description'};
  function errorText(body, response) {
    if (typeof body.detail === 'string') return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map(item => {
      const key = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : '';
      return (fieldNames[key] ? fieldNames[key] + ': ' : '') + (item.msg || 'Please check this field.');
    }).join(' ');
    return response.status === 429 ? 'Please wait before sending another inquiry.' : 'We couldn’t save your inquiry. Please try again.';
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (sending) return;
    for (const key of ['company', 'contact', 'email', 'phone', 'company_website']) form.elements[key].value = form.elements[key].value.trim();
    if (!form.reportValidity()) return;
    sending = true;
    const payload = Object.fromEntries(new FormData(form).entries());
    if (payload.package === 'Atlas Learning' && !payload.company) payload.company = payload.contact;
    const controls = Array.from(fields.querySelectorAll('input:not([type=hidden]),textarea,select,button'));
    for (const control of controls) control.disabled = true;
    form.setAttribute('aria-busy','true');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    submit.textContent = 'Sending…';
    status.dataset.state = 'pending';
    status.textContent = 'Saving your inquiry…';
    try {
      const response = await fetch(form.dataset.endpoint, {signal: controller.signal, method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
      let body;
      try { body = await response.json(); } catch (_) { throw new Error('We couldn’t confirm your inquiry was saved. Your details are still here; please try again.'); }
      if (!body || typeof body !== 'object') throw new Error('We couldn’t confirm your inquiry was saved. Please try again.');
      if (!response.ok) throw new Error(errorText(body, response));
      if (typeof body.reference !== 'string' || !body.reference.trim()) throw new Error('We couldn’t confirm your inquiry was saved. Your details are still here; please try again.');
      document.getElementById('inquiry-reference').textContent = body.reference;
      document.getElementById('inquiry-heading').textContent = body.duplicate ? 'We already received this inquiry.' : 'Your inquiry is in.';
      const back = document.getElementById('inquiry-return');
      back.hidden = !['Atlas Learning','On-site AI training','Agency licensing','Practical AI','Responsible AI','Atlas Learning team bundle'].includes(payload.package);
      back.querySelector('a').href = '/software/learning?locale='+encodeURIComponent(query.get('locale') || 'en');
      status.textContent = '';
      status.dataset.state = '';
      fields.hidden = true;
      confirmation.hidden = false;
      confirmation.focus();
      form.reset();
      updateNotesPrompt();
      attribution();
    } catch (error) {
      status.dataset.state = 'error';
      status.textContent = error.name==='AbortError' ? 'We couldn’t confirm your inquiry in time. Your details are still here. Retry once your connection is back.' : error instanceof TypeError ? 'We couldn’t connect. Your details are still here; check your connection and try again.' : (error.message || 'We couldn’t save your inquiry. Please try again.');
      status.focus();
    } finally {
      sending = false;
      clearTimeout(timeout);
      form.removeAttribute('aria-busy');
      for (const control of controls) control.disabled = false;
      submit.textContent = 'Send inquiry';
    }
  });
  submit.disabled = false;
  document.getElementById('inquiry-another').addEventListener('click', () => {
    confirmation.hidden = true;
    fields.hidden = false;
    restoreTopic();
    form.elements.contact.focus();
  });
  }
  document.querySelector('[data-open-product-chat]')?.addEventListener('click', () => {
    const opener = document.querySelector('[data-moses-open]');
    if (opener && opener.getAttribute('aria-expanded') !== 'true') opener.click();
    const question = document.querySelector('[data-moses-panel] input');
    if (question) question.focus();
  });
  const gallery = document.getElementById('atlas-real-stage');
  if (!gallery) return;
  const slides = Array.from(gallery.querySelectorAll('[data-real-slide]'));
  let slide = 0;
  function showSlide(index) {
    slide = (index + slides.length) % slides.length;
    slides.forEach((item, i) => { item.hidden = i !== slide; });
    document.getElementById('atlas-real-count').textContent = String(slide + 1).padStart(2, '0') + ' / ' + String(slides.length).padStart(2, '0');
  }
  document.getElementById('atlas-real-prev').addEventListener('click', () => showSlide(slide - 1));
  document.getElementById('atlas-real-next').addEventListener('click', () => showSlide(slide + 1));
  gallery.addEventListener('keydown', event => {
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      event.preventDefault();
      showSlide(slide + (event.key === 'ArrowRight' ? 1 : -1));
    }
  });
  const video = document.getElementById('atlas-demo-video');
  const tabs = Array.from(document.querySelectorAll('[data-demo]'));
  const panel = document.getElementById('atlas-demo-panel');
  const videoError = document.getElementById('demo-error');
  let currentDemo = 'quote';
  function selectDemo(tab) {
    const key = tab.dataset.demo;

    tabs.forEach(item => {
      item.setAttribute('aria-selected', String(item === tab));
      item.tabIndex = item === tab ? 0 : -1;
    });
    panel.setAttribute('aria-labelledby', tab.id);
    if (currentDemo === key) return;
    currentDemo = key;
    video.pause();
    videoError.hidden = true;
    video.poster = '/static/atlas_workflows/' + key + '.webp';
    video.src = '/static/atlas_workflows/' + key + '.mp4';
    video.setAttribute('aria-label', tab.textContent + ' screen recording');
    video.querySelector('a').href = video.src;
    video.querySelector('a').textContent = 'Open the ' + tab.textContent.toLowerCase() + ' recording';
    video.load();
    document.getElementById('demo-title').textContent = tab.dataset.title;
    document.getElementById('demo-description').textContent = tab.dataset.description;
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectDemo(tab));
    tab.addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = tabs.length - 1;
      else return;
      event.preventDefault();
      tabs[next].focus();
      selectDemo(tabs[next]);
    });
  });
  video.addEventListener('error', () => { videoError.hidden = false; });
  document.addEventListener('visibilitychange', () => { if (document.hidden) video.pause(); });
})();
