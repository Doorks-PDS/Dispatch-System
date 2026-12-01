/* PDS employee email editing and explicit To/CC staff selection. */
(() => {
  'use strict';
  let sequence = 0;
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const current = () => document.body.dataset.platform === 'pds';
  const split = value => String(value || '').split(/[;,\n]/).map(v => v.trim()).filter(Boolean);
  const unique = values => values.filter((value, index, all) =>
    all.findIndex(other => other.toLowerCase() === value.toLowerCase()) === index);
  const send = (fetchJSON, url, method, body) => fetchJSON(url, {
    method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  });

  async function mountSettings(host, {fetchJSON, onSaved} = {}) {
    if (!host || typeof fetchJSON !== 'function' || !current()) return;
    const scope = window.MosesOffice613?.scopeToken?.();
    host.replaceChildren();
    host.classList.add('pds-staff-email-settings');
    const heading = element('h3', 'Staff email addresses');
    const hint = element('p', 'Manage the employee addresses offered in estimate and invoice To and CC fields.', 'hint');
    const status = element('p', 'Loading employee emails…', 'hint');
    status.setAttribute('role', 'status');
    const content = element('div');
    host.append(heading, hint, status, content);
    const valid = () => host.isConnected && current() && scope === window.MosesOffice613?.scopeToken?.();
    const reload = async () => {
      if (!valid()) return;
      try {
        const review = await fetchJSON('/employees/email-directory/review');
        if (!valid()) return;
        draw(review);
        status.textContent = '';
      } catch (error) {
        if (valid()) status.textContent = 'Employee emails unavailable: ' + (error.message || error);
      }
    };
    const saved = async message => {
      await reload();
      if (!valid()) return;
      status.textContent = message;
      if (typeof onSaved === 'function') await onSaved();
    };
    function draw(review) {
      content.replaceChildren();
      const records = Array.isArray(review.records) ? review.records : [];
      const suggestions = element('details', undefined, 'pds-staff-email-defaults');
      suggestions.open = Number(review.ready_count || 0) > 0;
      suggestions.append(element('summary', 'Review provided staff emails'));
      suggestions.append(element('p', 'Only unique matches with blank employee emails are filled together. Different saved emails and uncertain names remain for individual review.', 'hint'));
      for (const item of review.suggestions || []) {
        const line = element('div', undefined, 'pds-staff-email-suggestion');
        line.append(element('strong', item.employee_name || item.name));
        line.append(element('span', item.email));
        line.append(element('span', item.message, 'hint'));
        if (!['ready', 'already_saved'].includes(item.state)) {
          const choose = element('select', undefined, 'input');
          choose.setAttribute('aria-label', 'Employee for ' + item.email);
          choose.add(new Option('Choose the correct employee…', ''));
          for (const person of records.filter(row => row.editable && row.active)) {
            choose.add(new Option(person.name + (person.saved_email ? ' · ' + person.saved_email : ' · no saved employee email'), person.id));
          }
          const explanation = element('span', 'Select an employee to review this email assignment.', 'hint');
          const apply = element('button', 'Save provided email', 'btn');
          apply.type = 'button'; apply.disabled = true;
          choose.onchange = () => {
            const person = records.find(row => row.id === choose.value);
            apply.disabled = !person;
            explanation.textContent = person ?
              'Set ' + person.name + ' to ' + item.email + '. Current employee email: ' + (person.saved_email || 'blank') + '.' :
              'Select an employee to review this email assignment.';
          };
          apply.onclick = async () => {
            const person = records.find(row => row.id === choose.value);
            if (!person || !valid()) return;
            apply.disabled = true;
            try {
              await send(fetchJSON, '/employees/email-directory/' + encodeURIComponent(person.id), 'PUT', {
                email: item.email, expected_email: person.saved_email
              });
              await saved('Email saved for ' + person.name + '.');
            } catch (error) {
              if (valid()) status.textContent = 'Email not saved: ' + (error.message || error);
              apply.disabled = false;
            }
          };
          line.append(choose, explanation, apply);
        }
        suggestions.append(line);
      }
      const applyAll = element('button', 'Apply provided emails (' + Number(review.ready_count || 0) + ')', 'btn btn-orange');
      applyAll.type = 'button'; applyAll.disabled = !review.ready_count;
      applyAll.onclick = async () => {
        if (!valid()) return;
        applyAll.disabled = true;
        try {
          const response = await send(fetchJSON, '/employees/email-directory/apply-provided', 'POST', {fingerprint: review.fingerprint});
          await saved(response.count + ' employee email' + (response.count === 1 ? '' : 's') + ' saved.');
        } catch (error) {
          if (valid()) status.textContent = 'Emails not applied: ' + (error.message || error);
          applyAll.disabled = false;
        }
      };
      suggestions.append(applyAll);
      const search = element('input', undefined, 'input');
      search.type = 'search'; search.placeholder = 'Search employees or email addresses';
      search.setAttribute('aria-label', 'Search employee email settings');
      const rows = element('div', undefined, 'pds-staff-email-rows');
      const drawRows = () => {
        rows.replaceChildren();
        const query = search.value.trim().toLowerCase();
        for (const person of records.filter(row => !query || [row.name, row.email, row.saved_email].join(' ').toLowerCase().includes(query))) {
          const row = element('div', undefined, 'pds-staff-email-row');
          const identity = element('div');
          identity.append(element('strong', person.name));
          identity.append(element('span', person.active ? person.role : 'Inactive · not offered as a recipient', 'hint'));
          const label = element('label', 'Employee email');
          const input = element('input', undefined, 'input');
          input.type = 'email'; input.value = person.saved_email; input.maxLength = 254;
          input.placeholder = person.login_email || 'name@prioritydoors.com';
          input.setAttribute('aria-label', person.name + ' email');
          input.disabled = !person.editable;
          label.append(input);
          if (person.source === 'linked_login') label.append(element('span', 'Using linked login email until an employee email is saved: ' + person.login_email, 'hint'));
          const button = element('button', 'Save email', 'btn');
          button.type = 'button'; button.disabled = !person.editable;
          button.onclick = async () => {
            if (!valid() || !input.reportValidity()) return;
            button.disabled = true;
            try {
              await send(fetchJSON, '/employees/email-directory/' + encodeURIComponent(person.id), 'PUT', {
                email: input.value.trim(), expected_email: person.saved_email
              });
              await saved('Email saved for ' + person.name + '.');
            } catch (error) {
              if (valid()) status.textContent = 'Email not saved: ' + (error.message || error);
              button.disabled = false;
            }
          };
          row.append(identity, label, button);
          if (person.issue) row.append(element('p', person.issue, 'pds-staff-email-issue'));
          rows.append(row);
        }
        if (!rows.children.length) rows.append(element('p', 'No employees match this search.', 'hint'));
      };
      search.oninput = drawRows;
      content.append(suggestions, search, rows); drawRows();
    }
    await reload();
  }

  function attachRecipients({toInput, ccInput, staff = [], warning = ''} = {}) {
    if (!toInput || !ccInput || !current()) return;
    const scope = window.MosesOffice613?.scopeToken?.();
    const valid = () => current() && toInput.isConnected && ccInput.isConnected && scope === window.MosesOffice613?.scopeToken?.();
    const entries = staff.filter(row => row && typeof row.name === 'string' && typeof row.email === 'string');
    for (const [input, label] of [[toInput, 'To'], [ccInput, 'CC']]) {
      if (input.dataset.staffEmail613) continue;
      input.dataset.staffEmail613 = 'true';
      const wrapper = element('div', undefined, 'pds-staff-recipient-field');
      input.parentNode.insertBefore(wrapper, input); wrapper.append(input);
      const list = element('div', undefined, 'pds-staff-recipient-results');
      list.id = 'pds-staff-recipients-' + (++sequence); list.hidden = true;
      list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', label + ' employee suggestions');
      const help = element('span', warning || (entries.length ? 'Type an employee name or email, then select a result.' : 'Employee emails can be saved in Employee Settings.'), 'hint');
      help.id = list.id + '-hint';
      wrapper.append(list, help);
      input.setAttribute('autocomplete', 'off'); input.setAttribute('aria-autocomplete', 'list');
      input.setAttribute('role', 'combobox'); input.setAttribute('aria-haspopup', 'listbox');
      input.setAttribute('aria-controls', list.id); input.setAttribute('aria-expanded', 'false');
      input.setAttribute('aria-describedby', help.id);
      let visible = [], active = -1;
      const hide = () => {list.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant');};
      const fragment = () => {
        const caret = input.selectionStart ?? input.value.length;
        const before = input.value.slice(0, caret);
        const start = Math.max(before.lastIndexOf(';'), before.lastIndexOf(','), before.lastIndexOf('\n')) + 1;
        const after = input.value.slice(caret).search(/[;,\n]/);
        return {start, end: after < 0 ? input.value.length : caret + after, query: input.value.slice(start, caret).trim().toLowerCase()};
      };
      const mark = () => {
        [...list.children].forEach((row, index) => row.setAttribute('aria-selected', String(index === active)));
        if (list.children[active]) input.setAttribute('aria-activedescendant', list.children[active].id);
      };
      const choose = person => {
        if (!valid()) return;
        const token = fragment();
        const updated = input.value.slice(0, token.start) + person.email + input.value.slice(token.end);
        input.value = unique(split(updated)).join('; ');
        const to = unique(split(toInput.value));
        const toSet = new Set(to.map(value => value.toLowerCase()));
        toInput.value = to.join('; ');
        ccInput.value = unique(split(ccInput.value)).filter(value => !toSet.has(value.toLowerCase())).join('; ');
        help.textContent = label === 'CC' && toSet.has(person.email.toLowerCase()) ? person.name + ' is already included in To.' : person.name + ' added to ' + label + '.';
        input.dispatchEvent(new Event('input', {bubbles: true})); hide();
        input.focus(); input.setSelectionRange(input.value.length, input.value.length);
      };
      const draw = () => {
        if (!valid()) {hide(); return;}
        const query = fragment().query;
        visible = entries.filter(person => !query || (person.name + ' ' + person.email).toLowerCase().includes(query)).slice(0, 9);
        list.replaceChildren(); active = query && visible.length ? 0 : -1;
        for (const [index, person] of visible.entries()) {
          const option = element('div', undefined, 'pds-staff-recipient-option');
          option.id = list.id + '-' + index; option.setAttribute('role', 'option');
          option.append(element('strong', person.name), element('span', person.email));
          option.onmousedown = event => event.preventDefault();
          option.onclick = () => choose(person); list.append(option);
        }
        list.hidden = !visible.length; input.setAttribute('aria-expanded', String(visible.length > 0)); mark();
      };
      input.addEventListener('input', draw); input.addEventListener('focus', draw);
      input.addEventListener('blur', () => {setTimeout(hide, 100);});
      input.addEventListener('keydown', event => {
        if (event.key === 'Escape') {hide(); return;}
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          if (list.hidden) draw(); if (!visible.length) return;
          event.preventDefault(); active = (active + (event.key === 'ArrowDown' ? 1 : -1) + visible.length) % visible.length; mark();
        } else if (event.key === 'Enter' && !list.hidden && active >= 0 && visible[active]) {
          event.preventDefault(); choose(visible[active]);
        }
      });
    }
  }
  window.PdsStaffEmail613 = {mountSettings, attachRecipients};
})();
