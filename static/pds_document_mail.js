/* Use the server's verified document snapshot. Only explicitly selected files leave the office. */
(() => {
  'use strict';
  const MB = 1024 * 1024;
  const size = n => n >= MB ? (n / MB).toFixed(1) + ' MB' : Math.ceil(n / 1024) + ' KB';
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, click) {
    const btn = el('button', label, 'btn');
    btn.type = 'button';
    btn.onclick = click;
    return btn;
  }
  function mount({preview, request, previewURL, busy}) {
    const host = el('section', '', 'pds-document-mail');
    host.setAttribute('aria-label', 'Email message preview');
    const title = el('div', '', 'mail-heading');
    const body = el('textarea', '', 'input');
    body.setAttribute('aria-label', 'Email message');
    body.defaultValue = preview.text;
    body.maxLength = 12000;
    body.rows = 8;
    const reset = button('Restore original', () => {
      body.value = preview.text;
      body.dispatchEvent(new Event('input'));
      body.focus();
    });
    function updateBody() {
      reset.hidden = body.value === preview.text;
      body.rows = Math.max(6, Math.min(15, body.value.split('\n').length + 2));
    }
    body.oninput = updateBody;
    updateBody();
    title.append(el('strong','Email message'),reset);
    const subject = el('div', 'Subject: ' + preview.subject, 'mail-subject');
    const messageWarning = el('small', preview.message_warning, 'mail-warning');
    host.append(title, subject, body, messageWarning);

    const files = el('div', '', 'mail-files');
    const heading = el('div', '', 'mail-heading');
    const total = el('small');
    heading.append(el('strong', 'Attachments'), total);
    const chosen = el('div', '', 'mail-chosen');
    chosen.setAttribute('aria-live', 'polite');
    const warning = el('div', '', 'mail-warning');
    warning.setAttribute('aria-live', 'polite');
    const options = el('div', '', 'mail-file-options');
    const grid = el('div', '', 'mail-files-grid');
    const controls = el('div', '', 'mail-heading');
    const input = el('input');
    input.type = 'file';
    input.multiple = true;
    input.accept = '.jpg,.jpeg,.png,.webp,.pdf';
    input.hidden = true;
    input.setAttribute('aria-label','Upload photos or PDFs to this job');
    const upload = button('Upload to job & attach', () => input.click());
    const selected = new Map();
    let available = preview.available_attachments || [];
    let loading = false;
    const displayNames = new Map();
    const displayName = file => displayNames.get(file.id) || file.filename;
    const bytes = () => [...selected.values()].reduce((n, f) => n + f.size, preview.pdf_size || 0);
    function refresh() {
      total.textContent = (selected.size + 1) + (selected.size ? ' files' : ' file') + ' · ' + size(bytes());
      chosen.replaceChildren(el('span', preview.filename + ' · Included'));
      for (const item of selected.values()) {
        const remove = button(displayName(item) + ' ×', () => {
          selected.delete(item.id);
          warning.textContent = '';
          refresh();
        });
        remove.title = item.filename;
        remove.setAttribute('aria-label','Remove ' + item.filename + ' from email');
        chosen.append(remove);
      }
      for (const check of grid.querySelectorAll('input')) {
        check.checked = selected.has(check.value);
        check.closest('.mail-file').classList.toggle('picked', check.checked);
      }
    }
    function validate(additions) {
      if (selected.size + additions.length > 10) throw Error('Choose up to 10 files in addition to the saved PDF.');
      if (additions.some(file => !file.size || file.size > 10 * MB)) throw Error('Choose nonempty files under 10 MB each.');
      if (bytes() + additions.reduce((n, f) => n + f.size, 0) > 20 * MB)
        throw Error('Choose fewer files. The email limit is 20 MB including the saved PDF.');
    }
    function displayFiles() {
      grid.replaceChildren();
      displayNames.clear();
      const multiple = available.filter(file => file.source === 'Sign-off').length > 1;
      let signoffs = 0;
      for (const item of available) {
        if (item.source === 'Sign-off') {
          const date = item.filename.match(/_(\d{4})(\d{2})(\d{2})_\d{6}(?:_|\.)/);
          const label = multiple ?
            'Sign-off ' + (++signoffs) : 'Sign-off';
          displayNames.set(item.id, label + (date ? ' · ' + date[2] + '/' + date[3] + '/' + date[1] : ''));
        }
        const tile = el('div', '', 'mail-file');
        const label = el('label');
        const check = el('input');
        check.type = 'checkbox';
        check.value = item.id;
        check.setAttribute('aria-label','Attach ' + item.filename + ' · ' + item.source);
        check.onchange = () => {
          warning.textContent = '';
          if (check.checked) {
            try { validate([item]); selected.set(item.id, item); }
            catch (e) { warning.textContent = e.message; }
          } else selected.delete(item.id);
          refresh();
        };
        const name = el('span');
        name.title = item.filename;
        name.append(el('strong', displayName(item)),
          el('small', (item.source === 'Sign-off' ? 'Job PDF' : item.source) + ' · ' + size(item.size)));
        label.append(check);
        const safe = /^\/(?![\/\\])/.test(item.url || '') && new URL(item.url, location.href).origin === location.origin;
        if (safe && /\.(jpe?g|png|webp)$/i.test(item.filename)) {
          const thumb = el('img');
          thumb.alt = ''; thumb.loading = 'lazy'; thumb.src = item.url;
          label.append(thumb);
        } else label.append(el('span', 'PDF', 'mail-pdf'));
        label.append(name);
        tile.append(label);
        if (safe) {
          const view = el('a','View');
          view.href = item.url; view.target = '_blank'; view.rel = 'noopener';
          view.setAttribute('aria-label','View ' + item.filename);
          tile.append(view);
        }
        grid.append(tile);
      }
      grid.hidden = !available.length;
      refresh();
    }
    input.onchange = async () => {
      const added = Array.from(input.files);
      input.value = '';
      if (!added.length || loading) return;
      try {
        validate(added);
        if (added.some(file => file.name.length > 156)) throw Error('Use a shorter filename before uploading.');
        if (added.some(f => !/\.(jpe?g|png|webp|pdf)$/i.test(f.name))) throw Error('Choose a JPG, PNG, WebP or PDF file.');
      } catch (e) { warning.textContent = e.message; return; }
      loading = true;
      busy(true);
      upload.disabled = true;
      chosen.inert = grid.inert = true;
      warning.textContent = 'Saving to job…';
      let uploaded = false;
      try {
        const data = new FormData();
        for (const file of added) data.append('files', file);
        const result = await request('/calendar/jobs/' + encodeURIComponent(preview.job_id) + '/attachments', {method:'POST', body:data});
        uploaded = true;
        const current = await request(previewURL);
        if (current.job_id !== preview.job_id || current.content_fingerprint !== preview.content_fingerprint)
          throw Error('Document changed. Reopen the email to check it.');
        available = current.available_attachments || [];
        const prior = new Map(selected);
        const active = new Map(available.map(file => [file.id, file]));
        selected.clear();
        for (const id of prior.keys()) {
          if (active.has(id)) selected.set(id, active.get(id));
        }
        const names = new Set((result.files || []).map(f => f.filename));
        const matched = available.filter(f => f.source === 'Job attachment' && names.has(f.filename));
        const complete = matched.length === added.length && prior.size === selected.size &&
          matched.every(file => !selected.has(file.id));
        if (complete) {
          validate(matched);
          for (const item of matched) selected.set(item.id, item);
        }
        displayFiles();
        warning.textContent = complete ? '' : 'Saved to job. Check the selected files before sending.';
      } catch (e) {
        warning.textContent = (uploaded ? 'Saved to job only. ' : 'Check the job before retrying. ') + e.message;
      } finally {
        loading = false;
        upload.disabled = false;
        chosen.inert = grid.inert = false;
        busy(false);
      }
    };
    if (preview.job_id) {
      controls.append(el('strong', 'Job photos & sign-offs'),input,upload);
      options.append(controls, grid);
    }
    files.append(heading,chosen,options,warning);
    host.append(files);
    displayFiles();

    function payload() {
      if (loading) throw Error('Wait for the upload to finish.');
      const text = body.value.trim();
      if (!text || text.length > 12000) {
        body.focus();
        throw Error('Enter an email message of up to 12,000 characters.');
      }
      return {preview_fingerprint:preview.content_fingerprint,
        ...(text !== preview.text.trim() ? {text} : {}), attachment_ids:[...selected.keys()]};
    }
    function verified(proposal, submitted) {
      const files = proposal.attachments || [];
      return (proposal.preview_fingerprint || proposal.content_fingerprint) === preview.content_fingerprint &&
        proposal.subject === preview.subject && proposal.template_version === preview.template_version &&
        files.length === submitted.attachment_ids.length &&
        files.every((file, i) => file.id === submitted.attachment_ids[i]);
    }
    function sameBody(proposal, submitted) {
      if (proposal.text === (submitted.text || preview.text)) return true;
      body.value = proposal.text;
      updateBody();
      body.scrollIntoView({block:'center'});
      return false;
    }
    function restore(prior) {
      body.value = prior.text;
      updateBody();
      for (const file of prior.attachments || []) {
        const current = available.find(item => item.id === file.id);
        if (current) selected.set(file.id, current);
      }
      refresh();
    }
    // Recipients and selected files stay in the review. Each purpose owns its
    // wording, so switching templates cannot send a PO request as a copy.
    const edits = new Map();
    function changePurpose(next, url) {
      const choices = next.available_attachments || [];
      if (loading || [...selected.keys()].some(id => !choices.some(item => item.id === id)))
        throw Error('The selected files changed. Reopen the invoice and review the attachments.');
      edits.set(preview.email_purpose, {text:body.value, fingerprint:preview.content_fingerprint});
      const saved = edits.get(next.email_purpose);
      if (saved && saved.fingerprint !== next.content_fingerprint)
        throw Error('The saved invoice changed. Close and reopen the email to review it.');
      preview = next;
      previewURL = url;
      subject.textContent = 'Subject: ' + next.subject;
      messageWarning.textContent = next.message_warning || '';
      body.defaultValue = next.text;
      body.value = saved ? saved.text : next.text;
      updateBody();
      available = choices;
      displayFiles();
    }
    return {host, payload, verified, sameBody, restore, changePurpose};
  }
  window.PdsDocumentMail = {mount};
})();
