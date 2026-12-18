/* Atlas public storefront: real demos and a short inquiry. No business-data access. */
(() => {
  'use strict';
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
    form.elements.landing_page.value = (location.pathname + location.search).slice(0, 300);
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
  if ([...form.elements.package.options].some(o => o.value === topic)) form.elements.package.value = topic;
  if (topic === 'Atlas Learning' && notes.dataset.learningNote && !notes.value) notes.value = notes.dataset.learningNote + '\n';
  updateNotesPrompt();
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
    submit.disabled = true;
    submit.textContent = 'Sending…';
    status.dataset.state = 'pending';
    status.textContent = 'Saving your inquiry…';
    try {
      const payload = Object.fromEntries(new FormData(form).entries());
      if (payload.package === 'Atlas Learning' && !payload.company) payload.company = payload.contact;
      const response = await fetch(form.dataset.endpoint, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
      let body;
      try { body = await response.json(); } catch (_) { throw new Error('We couldn’t confirm your inquiry was saved. Your details are still here; please try again.'); }
      if (!body || typeof body !== 'object') throw new Error('We couldn’t confirm your inquiry was saved. Please try again.');
      if (!response.ok) throw new Error(errorText(body, response));
      if (typeof body.reference !== 'string' || !body.reference.trim()) throw new Error('We couldn’t confirm your inquiry was saved. Your details are still here; please try again.');
      document.getElementById('inquiry-reference').textContent = body.reference;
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
      status.textContent = error instanceof TypeError ? 'We couldn’t connect. Your details are still here; check your connection and try again.' : (error.message || 'We couldn’t save your inquiry. Please try again.');
      status.focus();
    } finally {
      sending = false;
      submit.disabled = false;
      submit.textContent = 'Send inquiry';
    }
  });
  document.getElementById('inquiry-another').addEventListener('click', () => {
    confirmation.hidden = true;
    fields.hidden = false;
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
