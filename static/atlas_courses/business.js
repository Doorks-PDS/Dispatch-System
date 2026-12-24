/* Original, fictional practice. No API calls, learner IDs, cookies or persistent drafts. */
(() => {
  'use strict';
  const cases = window.ATLAS_CASES;
  if (!Array.isArray(cases) || !cases.length) return;
  const el = id => document.getElementById(id);
  const main = el('main');
  // Hashes select cases. The keyboard shortcut should only move focus.
  document.querySelector('.skip').onclick = e => {
    e.preventDefault();
    main.focus();
    main.scrollIntoView();
  };
  const locale = new URLSearchParams(location.search).get('locale');
  const catalog = '/software/learning' + (locale ? '?locale=' + encodeURIComponent(locale) : '');
  el('brand').href = el('catalog').href = catalog;
  el('courses').href = catalog + '#course-list';
  const esc = value => String(value).replace(/[&<>"']/g, c =>
    ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
  const pad = i => String(i + 1).padStart(2, '0');
  const num = c => pad(cases.indexOf(c));
  const list = values => '<ul>' + values.map(item => '<li>' + esc(item) + '</li>').join('') + '</ul>';
  const group = ['Brief', 'Evidence', 'Vote', 'Debrief', 'Write', 'Compare', 'Discuss'];
  const steps = ['Read', 'Decide', 'Write', 'Review'];
  const states = new Map();
  let current, presenting = false, slide = 0;
  const home = '<a href="#workshop" class="back">← All cases</a>';
  const caseNav = c => `<div class="crumbs">${home}<div class="tools">
    <button class="outline" id="worksheet">Print worksheet</button>
    <button id="present">Present to a team</button></div></div>
    <p class="tag">Case ${num(c)} · ${esc(c.area)} · ${c.minutes} min</p>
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
    const finished = cases.filter(c => states.get(c)?.done).length;
    show(`<section class="opening">
      <div>
        <p class="tag">Free workshop · ${total} min · English</p>
        <h1>Business AI <em>in practice.</em></h1>
        <p class="lead">A sales pitch sounds convincing. A pilot looks profitable. What would you check before you act?</p>
        <p class="actions"><a class="btn" href="#${cases[0].id}">Start the first case →</a>
          <a href="#plan">Build a pilot plan</a></p>
      </div>
      <aside class="meeting">
        <p class="tag">For team meetings</p><h2>Lead a live discussion</h2>
        <p>Choose one case and print a worksheet for each person. Select <strong>Present to a team</strong> to show the evidence and take a vote before revealing the answer.</p>
        <p>No account or AI subscription needed. The cases use fictional records.</p>
        <button id="pack">Print participant worksheets</button>
      </aside>
    </section>
    <div class="section-line"><h2>Choose a case</h2><span>${finished} of ${cases.length} reviewed on this page</span></div>
    <div class="cases">${cases.map(c => {
      const state = states.get(c);
      return `<a class="case-link" href="#${c.id}"><div class="line"><span class="number">${num(c)}</span>
        <span class="tag">${esc(c.area)}</span><span>${c.minutes} min</span></div>
        <h3>${esc(c.title)}</h3><p>${esc(c.outcome)}</p>
        <b>${state?.done ? 'Revisit' : state ? 'Resume' : 'Start'} case →</b></a>`;
    }).join('')}</div>
    <section class="next"><div><p class="tag">Apply it at work</p><h2>Design a two-week pilot</h2>
      <p>Set the review rules and account for corrections before promising a time saving.</p></div>
      <a class="btn" href="#plan">Build a pilot plan →</a></section>
    <p class="quiet">This workshop is ungraded. Drafts and checkmarks last until you reload or leave this page. Print any work you want to keep.</p>`, 'Business AI in practice');
    el('pack').onclick = () => printCase();
  }
  const evidence = c => `<dl>${c.evidence.map(row =>
    `<div><dt>${esc(row.label)}</dt><dd>${esc(row.text)}</dd></div>`).join('')}</dl>`;
  const draft = c => `<div class="draft"><p class="tag">AI draft · Check before using</p><blockquote>${esc(c.draft)}</blockquote></div>`;
  function renderCase() {
    const c = current, state = states.get(c);
    const selected = c.options[state.picked];
    const next = cases[cases.indexOf(c) + 1];
    const review = state.stage === 3;
    let panel;
    if (!state.stage) {
      panel = `<p class="tag">Your role · ${esc(c.role)}</p><h2>The decision</h2><p>${esc(c.brief)}</p>
        ${draft(c)}<h3>How to approach it</h3><p>${esc(c.principle)}</p>
        <div class="actions"><button id="decide">Make your decision →</button></div>`;
    } else if (state.stage === 1) {
      panel = `${draft(c)}<fieldset><legend>${esc(c.question)}</legend>
        ${c.options.map((o,i) => `<label class="option"><input type="radio" name="choice" value="${i}" ${state.picked === i ? 'checked' : ''}>
        <span>${esc(o.text)}</span></label>`).join('')}</fieldset>
        <div id="feedback" tabindex="-1" role="status"></div>
        <div class="actions"><button id="check">Check decision</button><button id="write" hidden>Write your response →</button></div>`;
    } else {
      panel = `<p class="tag">Your deliverable</p><h2><label for="response">${esc(c.artifact)}</label></h2>
        <p id="task">${esc(c.task)}</p>
        <textarea id="response" maxlength="2000" aria-describedby="task privacy" rows="6" autocomplete="off" placeholder="Use the fictional case records…">${esc(state.text)}</textarea>
        <p id="privacy" class="quiet">Use fictional details only. Your draft stays on this page. Print a copy before leaving.</p>
        ${review ? `<h3>One way to answer</h3><div class="model">${esc(c.example)}</div>
          <fieldset class="rubric"><legend>Check your own response</legend>
          ${c.rubric.map((r,i) => `<label><input type="checkbox" data-item="${i}" ${state.checked[i] ? 'checked' : ''}><span>${esc(r)}</span></label>`).join('')}</fieldset>
          <p class="quiet">Revise your draft above as needed. Check each point once you can show it in your work.</p>
          <div class="actions"><button id="finish">Finish review</button><button id="print" class="outline">Print my work</button></div>
          <div id="takeaway" tabindex="-1" ${state.done ? '' : 'hidden'}>
            <p class="tag">Review complete · Ungraded</p><h3>Take it to work</h3><p>${esc(c.transfer)}</p>
            <h3>A prompt to adapt</h3><p class="model">${esc(c.prompt)}</p>
            <p class="quiet">Use an approved tool and material you have permission to share. Check the result against the source.</p>
            <details class="prompt"><summary>Try this prompt with the case records</summary>
              <p class="quiet">Copy this exercise into an approved tool. Which parts of its answer would you keep?</p>
              <textarea aria-label="Practice prompt and fictional sources" id="prompt-copy" rows="6" readonly></textarea>
              <button id="copy" class="outline">Select exercise text</button>
            </details>
            <p class="actions"><a class="btn" href="${next ? '#' + next.id : '#plan'}">${next ? 'Next case' : 'Build a pilot plan'} →</a>
            <a href="${esc(catalog)}#course-${c.course}" target="_blank" rel="noopener">Related course · ${c.course} ↗</a></p>
          </div>` : `<h3>What to include</h3>${list(c.rubric)}
          <div class="actions"><button id="compare">Compare with an example →</button></div>`}
        <p class="notice" role="status" id="notice"></p>`;
    }
    show(`${caseNav(c)}
      <nav class="steps" aria-label="Practice steps">${steps.map((label,i) =>
        `<button data-step="${i}" ${state.stage === i ? 'aria-current="step"' : ''} ${i > state.unlocked ? 'disabled' : ''}><span>${i+1}</span> ${label}</button>`).join('')}</nav>
      <div class="workspace">
        <aside class="records"><p class="tag">Fictional case file</p><h2>Source records</h2>${evidence(c)}</aside>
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
        el('feedback').innerHTML = choice ? `<strong>${choice.correct ? 'Supported by the records' : 'Look again'}</strong>
          <p>${esc(choice.feedback)}${choice.correct ? '' : ' Try another option.'}</p>` : 'Choose an option first.';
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
        el('notice').textContent = 'Write your response before continuing.';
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
            el('notice').textContent = 'Check each point against your work before finishing.';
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
          ...(c.id === 'sales' ? ['Draft to check — ' + c.draft] : [])
        ].join('\n\n');
        el('copy').onclick = () => { el('prompt-copy').focus(); el('prompt-copy').select(); };
        el('print').onclick = () => printCase(c, state);
      }
    }
  }
  function worksheet(c, state) {
    return `<article><p class="tag">Atlas Learning · Case ${num(c)} · ${c.area} · ${c.minutes} min</p>
      <h1>${esc(c.title)}</h1><p><strong>${esc(c.role)}</strong> · ${esc(c.brief)}</p>
      <h2>Fictional records</h2>${evidence(c)}${draft(c)}<h2>${esc(c.question)}</h2>
      <ol type="A">${c.options.map((o, i) => `<li>${esc(o.text)}${state?.picked === i ? ' ✓' : ''}</li>`).join('')}</ol>
      <h2>${esc(c.artifact)}</h2><p>${esc(c.task)}</p>
      ${state ? `<p class="paper-answer">${esc(state.text)}</p>` : '<div class="space"></div>'}
      <h2>Self-review</h2>${list(c.rubric)}<p><strong>Discuss</strong> · ${esc(c.discussion)}</p>
      ${state ? `<h2>One way to answer</h2><p class="paper-answer">${esc(c.example)}</p>
        <h2>Try it at work</h2><p>${esc(c.transfer)}</p><p>${esc(c.prompt)}</p>` : ''}
      <p class="quiet">Atlas Learning · Saddleback Design Co. · Ungraded practice</p></article>`;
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
      `<h1>${esc(c.title)}</h1><p>${esc(c.brief)}</p><p class="cue">Take the role of the ${esc(c.role.toLowerCase())}. What would you need to know?</p>`,
      `<h1>What do the records show?</h1>${evidence(c)}`,
      `${draft(c)}<h2>${esc(c.question)}</h2><ol type="A">${c.options.map(o => '<li>'+esc(o.text)+'</li>').join('')}</ol>`,
      `<h1>${esc(answer.text)}</h1><p>${esc(answer.feedback)}</p><p class="cue">${esc(c.principle)}</p>`,
      `<h1>${esc(c.artifact)}</h1><p>${esc(c.task)}</p>${list(c.rubric)}`,
      `<h1>One way to answer</h1><p class="paper-answer">${esc(c.example)}</p>`,
      `<h1>${esc(c.discussion)}</h1><p class="cue">${esc(c.transfer)}</p>`
    ];
    show(`<section class="projector"><div class="line"><p class="tag">Atlas Learning · Case ${num(c)} · ${esc(c.area)} · ${c.minutes} min</p>
      <button id="leave" class="outline">Exit presentation</button></div>
      <div class="slide"><p class="tag">${group[slide]} · ${slide+1} of ${group.length}</p>${slides[slide]}</div>
      <div class="line"><button class="outline" id="previous" ${!slide?'disabled':''}>← Back</button><span class="quiet">Use ← → to move · Esc to exit</span>
      <button id="forward">${slide === group.length-1 ? 'End presentation' : slide === 2 ? 'Reveal reasoning →' : 'Next →'}</button></div></section>`, c.title);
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
      show(`<div class="plan-top">${home}<p class="tag">Business AI · Implementation</p><h1>Build a pilot plan</h1></div>
        <div id="pilot"><p>Reload the page to try the planning tool again.</p></div>`, 'Build a pilot plan');
      if (window.AtlasPilot) window.AtlasPilot(el('pilot'));
    } else if (current) {
      if (!states.has(current)) states.set(current, {stage:0,unlocked:0,text:'',checked:[]});
      renderCase();
    } else landing();
  }
  window.addEventListener('hashchange', navigate);
  navigate();
})();
