/* Original, fictional practice. No API calls, learner IDs, cookies or persistent drafts. */
(() => {
  'use strict';
  const baseCases = window.ATLAS_CASES;
  const L = window.AtlasLanguage;
  const {format,escape:esc} = L;
  let cases = baseCases, locale, catalog, group, steps, home, words, t;
  if (!Array.isArray(cases) || !cases.length) return;
  const el = id => document.getElementById(id);
  const main = el('main');
  // Hashes select cases. The keyboard shortcut should only move focus.
  document.querySelector('.skip').onclick = e => {
    e.preventDefault();
    main.focus();
    main.scrollIntoView();
  };
  const selector = el('language');
  const firstLocale = new URLSearchParams(location.search).get('locale');
  selector.innerHTML = Object.entries(L.names).map(([key, label]) =>
    `<option value="${key}" lang="${key}" dir="auto">${esc(label)}</option>`).join('');
  // Preserve the task, answer, rubric and in-memory draft when switching languages.
  async function setLanguage(requested, updateURL) {
    selector.disabled = true;
    const id = Object.hasOwn(L.names,requested) ? requested : 'en';
    const loaded = id === "en" ? {ui:L.ui(id)} : await L.load(id);
    el('language-notice').hidden = !!loaded;
    if (!loaded && locale) {
      selector.value = locale;
      selector.disabled = false;
      return;
    }
    locale = loaded ? id : 'en';
    words = L.ui(locale);
    t = L.labels(words,'header','home','steps','write','slide');
    cases = baseCases.map(c => {
      const data = loaded?.cases?.[c.id];
      return data ? {...c,...data,options:c.options.map((o,i) =>
        ({...data.options[i],correct:o.correct}))} : c;
    });
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr';
    selector.value = locale;
    selector.disabled = false;
    if (updateURL) {
      const path = new URL(location.href);
      path.searchParams.set('locale',locale);
      history.replaceState(null,'',path.href);
    }
    catalog = '/software/learning?locale=' + encodeURIComponent(locale);
    el('brand').href = el('catalog').href = catalog;
    el('courses').href = catalog + '#course-list';
    el('language-title').textContent = words.header.language;
    el('book').textContent = words.header.book;
    el('catalog').textContent = words.header.center;
    el('courses').textContent = words.header.explore;
    document.querySelector('.skip').textContent = words.header.skip;
    group = [t.brief,t.evidence,t.vote,t.debrief,t.writeSlide,t.compareSlide,t.discussSlide];
    steps = [t.read,t.decide,t.write,t.review];
    home = `<a href="#workshop" class="back">${back()} ${t.all}</a>`;
    navigate();
  }
  const back = () => locale === 'ar' ? '→' : '←';
  const arrow = () => locale === 'ar' ? '←' : '→';
  const minutes = n => `${n} ${t.min}`;
  const pad = i => String(i + 1).padStart(2, '0');
  const num = c => pad(cases.indexOf(c));
  const list = values => '<ul>' + values.map(item => '<li>' + esc(item) + '</li>').join('') + '</ul>';
  const states = new Map();
  let current, presenting = false, slide = 0;
  const caseNav = c => `<div class="crumbs">${home}<div class="tools">
    <button class="outline" id="worksheet">${t.sheet}</button>
    <button id="present">${t.present}</button></div></div>
    <p class="tag">${format(t.caseNo,num(c))} · ${esc(c.area)} · ${minutes(c.minutes)}</p>
    <h1>${esc(c.title)}</h1>`;
  function show(markup, title) {
    document.title = title + ' · Atlas Learning';
    main.innerHTML = markup;
    document.body.classList.toggle('presenting', presenting);
    main.focus({preventScroll:true});
    window.scrollTo(0, 0);
  }
  function landing() {
    const total = cases.reduce((sum, c) => sum + c.minutes, 0);
    const finished = cases.filter(c => states.get(c.id)?.done).length;
    show(`<section class="opening">
      <div>
        <p class="tag">${t.free} · ${minutes(total)} · ${esc(L.names[locale])}</p>
        <h1>${locale === 'en' ? 'Business AI <em>in practice.</em>' : t.title}</h1>
        <p class="lead">${t.lead}</p>
        <p class="actions"><a class="btn" href="#${cases[0].id}">${t.first} ${arrow()}</a>
          <a href="#plan">${t.plan}</a></p>
      </div>
      <aside class="meeting">
        <p class="tag">${t.meetings}</p><h2>${t.leadTeam}</h2>
        <p>${t.instruct}</p>
        <p>${t.noAccount}</p>
        <button id="pack">${t.pack}</button>
      </aside>
    </section>
    <div class="section-line"><h2>${t.choose}</h2><span>${format(t.reviewed,finished,cases.length)}</span></div>
    <div class="cases">${cases.map(c => {
      const state = states.get(c.id);
      return `<a class="case-link" href="#${c.id}"><div class="line"><span class="number">${num(c)}</span>
        <span class="tag">${esc(c.area)}</span><span>${minutes(c.minutes)}</span></div>
        <h3>${esc(c.title)}</h3><p>${esc(c.outcome)}</p>
        <b>${state?.done ? t.revisit : state ? t.resume : t.begin} ${arrow()}</b></a>`;
    }).join('')}</div>
    <section class="next"><div><p class="tag">${t.apply}</p><h2>${t.design}</h2>
      <p>${t.rules}</p></div>
      <a class="btn" href="#plan">${t.plan} ${arrow()}</a></section>
    <p class="quiet">${t.temporary}</p>`, words.header.title);
    el('pack').onclick = () => printCase();
  }
  const evidence = c => `<dl>${c.evidence.map(row =>
    `<div><dt>${esc(row.label)}</dt><dd>${esc(row.text)}</dd></div>`).join('')}</dl>`;
  const draft = c => `<div class="draft"><p class="tag">${t.draft}</p><blockquote>${esc(c.draft)}</blockquote></div>`;
  function renderCase() {
    const c = current, state = states.get(c.id);
    const selected = c.options[state.picked];
    const next = cases[cases.indexOf(c) + 1];
    const review = state.stage === 3;
    let panel;
    if (!state.stage) {
      panel = `<p class="tag">${t.role} · ${esc(c.role)}</p><h2>${t.decision}</h2><p>${esc(c.brief)}</p>
        ${draft(c)}<h3>${t.how}</h3><p>${esc(c.principle)}</p>
        <div class="actions"><button id="decide">${t.make} ${arrow()}</button></div>`;
    } else if (state.stage === 1) {
      panel = `${draft(c)}<fieldset><legend>${esc(c.question)}</legend>
        ${c.options.map((o,i) => `<label class="option"><input type="radio" name="choice" value="${i}" ${state.picked === i ? 'checked' : ''}>
        <span>${esc(o.text)}</span></label>`).join('')}</fieldset>
        <div id="feedback" tabindex="-1" role="status"></div>
        <div class="actions"><button id="check">${t.check}</button><button id="write" hidden>${t.respond} ${arrow()}</button></div>`;
    } else {
      panel = `<p class="tag">${t.deliver}</p><h2><label for="response">${esc(c.artifact)}</label></h2>
        <p id="task">${esc(c.task)}</p>
        <textarea id="response" maxlength="2000" aria-describedby="task privacy" rows="6" autocomplete="off" placeholder="${t.placeholder}">${esc(state.text)}</textarea>
        <p id="privacy" class="quiet">${t.privacy}</p>
        ${review ? `<h3>${t.answer}</h3><div class="model">${esc(c.example)}</div>
          <fieldset class="rubric"><legend>${t.selfCheck}</legend>
          ${c.rubric.map((r,i) => `<label><input type="checkbox" data-item="${i}" ${state.checked[i] ? 'checked' : ''}><span>${esc(r)}</span></label>`).join('')}</fieldset>
          <p class="quiet">${t.revise}</p>
          <div class="actions"><button id="finish">${t.finish}</button><button id="print" class="outline">${t.print}</button></div>
          <div id="takeaway" tabindex="-1" ${state.done ? '' : 'hidden'}>
            <p class="tag">${t.done}</p><h3>${t.transfer}</h3><p>${esc(c.transfer)}</p>
            <h3>${t.prompt}</h3><p class="model">${esc(c.prompt)}</p>
            <p class="quiet">${t.safety}</p>
            <details class="prompt"><summary>${t.tryPrompt}</summary>
              <p class="quiet">${t.useTool}</p>
              <textarea aria-label="${t.exerciseText}" id="prompt-copy" rows="6" readonly></textarea>
              <button id="copy" class="outline">${t.select}</button>
            </details>
            <p class="actions"><a class="btn" href="${next ? '#' + next.id : '#plan'}">${next ? t.nextCase : t.plan} ${arrow()}</a>
            <a href="${esc(catalog)}#course-${c.course}" target="_blank" rel="noopener">${t.related} · ${c.course} ↗</a></p>
          </div>` : `<h3>${t.include}</h3>${list(c.rubric)}
          <div class="actions"><button id="compare">${t.compare} ${arrow()}</button></div>`}
        <p class="notice" role="status" id="notice"></p>`;
    }
    show(`${caseNav(c)}
      <nav class="steps" aria-label="${t.steps}">${steps.map((label,i) =>
        `<button data-step="${i}" ${state.stage === i ? 'aria-current="step"' : ''} ${i > state.unlocked ? 'disabled' : ''}><span>${i+1}</span> ${label}</button>`).join('')}</nav>
      <div class="workspace">
        <aside class="records"><p class="tag">${t.file}</p><h2>${t.source}</h2>${evidence(c)}</aside>
        <section class="desk">${panel}</section>
      </div>`, c.title);
    const advance = n => {
      state.stage = n;
      state.unlocked = Math.max(n, state.unlocked);
      renderCase();
      const focus = main.querySelector('.desk');
      focus.tabIndex = -1;
      focus.focus({preventScroll:true});
      if (window.innerWidth <= 800) focus.scrollIntoView({block:'start'});
    };
    main.querySelectorAll('[data-step]').forEach(b => b.onclick = () => advance(+b.dataset.step));
    el('present').onclick = () => {presenting = true; slide = 0; present();};
    el('worksheet').onclick = () => printCase(c);
    if (el('decide')) el('decide').onclick = () => advance(1);
    if (el('check')) {
      const feedback = () => {
        const choice = c.options[state.picked];
        el('feedback').className = choice?.correct ? 'right' : 'revise';
        el('feedback').innerHTML = choice ? `<strong>${choice.correct ? t.right : t.again}</strong>
          <p>${esc(choice.feedback)}${choice.correct ? '' : ' '+t.retry}</p>` : t.chooseOne;
        el('write').hidden = !choice?.correct;
        el('check').hidden = !!choice?.correct;
      };
      if (selected && state.checkedChoice) feedback();
      main.querySelectorAll('input[name="choice"]').forEach(b => b.onchange = () => {
        state.picked = +b.value;
        state.checkedChoice = false;
        el('feedback').replaceChildren();
        el('feedback').className = '';
        el('write').hidden = true;
        el('check').hidden = false;
        state.unlocked = 1;
        state.done = false;
        main.querySelectorAll('[data-step]').forEach(b => b.disabled = +b.dataset.step > 1);
      });
      el('check').onclick = () => {
        state.checkedChoice = true;
        if (c.options[state.picked]?.correct) {
          state.unlocked = Math.max(state.unlocked, 2);
          main.querySelector('[data-step="2"]').disabled = false;
        }
        feedback();
        el('feedback').focus();
      };
      el('write').onclick = () => advance(2);
    }
    if (el('response')) {
      const clearReview = () => {
        state.done = false;
        el('notice').textContent = '';
        if (el('takeaway')) el('takeaway').hidden = true;
      };
      el('response').value = state.text;
      el('response').oninput = e => {
        state.text = e.target.value;
        clearReview();
        state.checked = [];
        if (!review) {
          state.unlocked = 2;
          main.querySelector('[data-step="3"]').disabled = true;
        }
        main.querySelectorAll('[data-item]').forEach(b => b.checked = false);
      };
      const hasText = () => {
        if (state.text.trim()) return true;
        el('notice').textContent = words.write.firstWrite;
        el('response').focus();
        return false;
      };
      if (el('compare')) el('compare').onclick = () => { if (hasText()) advance(3); };
      if (review) {
        main.querySelectorAll('[data-item]').forEach(b => b.onchange = () => {
          state.checked[+b.dataset.item] = b.checked;
          clearReview();
        });
        el('finish').onclick = () => {
          if (!hasText()) return;
          const missing = c.rubric.findIndex((_,i) => !state.checked[i]);
          if (missing >= 0) {
            el('notice').textContent = words.write.incomplete;
            main.querySelector(`[data-item="${missing}"]`).focus();
            return;
          }
          state.done = true;
          el('notice').textContent = '';
          el('takeaway').hidden = false;
          el('takeaway').focus();
        };
        // The onboarding case explicitly excludes the retired and restricted records.
        const sources = c.id === 'people' ? c.evidence.slice(0, 1) : c.evidence;
        el('prompt-copy').value = [
          c.prompt, ...sources.map(r => r.label + ' — ' + r.text),
          ...(c.id === 'sales' ? [words.write.draftLabel + ' — ' + c.draft] : [])
        ].join('\n\n');
        el('copy').onclick = () => { el('prompt-copy').focus(); el('prompt-copy').select(); };
        el('print').onclick = () => printCase(c, state);
      }
    }
  }
  function worksheet(c, state) {
    return `<article><p class="tag">Atlas Learning · ${format(t.caseNo,num(c))} · ${esc(c.area)} · ${minutes(c.minutes)}</p>
      <h1>${esc(c.title)}</h1><p><strong>${esc(c.role)}</strong> · ${esc(c.brief)}</p>
      <h2>${t.fictional}</h2>${evidence(c)}${draft(c)}<h2>${esc(c.question)}</h2>
      <ol type="A">${c.options.map((o, i) => `<li>${esc(o.text)}${state?.picked === i ? ' ✓' : ''}</li>`).join('')}</ol>
      <h2>${esc(c.artifact)}</h2><p>${esc(c.task)}</p>
      ${state ? `<p class="paper-answer">${esc(state.text)}</p>` : '<div class="space"></div>'}
      <h2>${t.selfReview}</h2>${list(c.rubric)}<p><strong>${t.discuss}</strong> · ${esc(c.discussion)}</p>
      ${state ? `<h2>${t.answer}</h2><p class="paper-answer">${esc(c.example)}</p>
        <h2>${t.tryWork}</h2><p>${esc(c.transfer)}</p><p>${esc(c.prompt)}</p>` : ''}
      <p class="quiet">Atlas Learning · Saddleback Design Co. · ${t.ungraded}</p></article>`;
  }
  function printCase(c, state) {
    el('handout').innerHTML = c ? worksheet(c, state) : cases.map(item => worksheet(item)).join('');
    document.body.classList.add('printing-case');
    window.print();
  }
  window.addEventListener('afterprint', () => {
    document.body.classList.remove('printing-case');
    el('handout').replaceChildren();
  });
  function present() {
    const c = current;
    const answer = c.options.find(o => o.correct);
    const slides = [
      `<h1>${esc(c.title)}</h1><p>${esc(c.brief)}</p><p class="cue">${format(t.cue,esc(c.role))}</p>`,
      `<h1>${t.records}</h1>${evidence(c)}`,
      `${draft(c)}<h2>${esc(c.question)}</h2><ol type="A">${c.options.map(o => '<li>'+esc(o.text)+'</li>').join('')}</ol>`,
      `<h1>${esc(answer.text)}</h1><p>${esc(answer.feedback)}</p><p class="cue">${esc(c.principle)}</p>`,
      `<h1>${esc(c.artifact)}</h1><p>${esc(c.task)}</p>${list(c.rubric)}`,
      `<h1>${t.answer}</h1><p class="paper-answer">${esc(c.example)}</p>`,
      `<h1>${esc(c.discussion)}</h1><p class="cue">${esc(c.transfer)}</p>`
    ];
    show(`<section class="projector"><div class="line"><p class="tag">Atlas Learning · ${format(t.caseNo,num(c))} · ${esc(c.area)} · ${minutes(c.minutes)}</p>
      <button id="leave" class="outline">${t.exit}</button></div>
      <div class="slide"><p class="tag">${group[slide]} · ${format(t.count,slide+1,group.length)}</p>${slides[slide]}</div>
      <div class="line"><button class="outline" id="previous" ${!slide?'disabled':''}>${back()} ${t.back}</button><span class="quiet">${t.keys}</span>
      <button id="forward">${slide === group.length-1 ? t.end : (slide === 2 ? t.reveal : t.next) + ' ' + arrow()}</button></div></section>`, c.title);
    el('leave').onclick = () => {presenting = false; renderCase(); el('present').focus();};
    el('previous').onclick = () => {if(slide > 0) {slide--; present();}};
    el('forward').onclick = () => {if(slide < slides.length-1){slide++; present();}else el('leave').click();};
  }
  window.addEventListener('keydown', e => {
    if (!presenting || e.altKey || e.ctrlKey || e.metaKey || e.repeat) return;
    const id = {ArrowLeft:'previous', ArrowRight:'forward', Escape:'leave'}[e.key];
    if (id) { e.preventDefault(); el(id).click(); }
  });
  function navigate() {
    presenting = false;
    const key = location.hash.slice(1);
    current = cases.find(c => c.id === key);
    if (key === 'plan') {
      show(`<div class="plan-top">${home}<p class="tag">${t.implement}</p><h1>${t.plan}</h1></div>
        <div id="pilot"><p>Atlas Learning</p></div>`, words.header.plan);
      if (window.AtlasPilot) window.AtlasPilot(el('pilot'),locale);
    } else if (current) {
      if (!states.has(current.id)) states.set(current.id, {stage:0,unlocked:0,text:'',checked:[]});
      renderCase();
    } else landing();
  }
  window.addEventListener('hashchange', () => { if(locale) navigate(); });
  selector.onchange = () => setLanguage(selector.value,true);
  setLanguage(firstLocale,false);
})();
