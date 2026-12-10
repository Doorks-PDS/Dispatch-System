(() => {
  function append(host, draft, current, savePart, openEditor) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.className = 'btn';
    summary.textContent = 'Review part';
    const form = document.createElement('form');
    form.className = 'card';
    form.style.cssText = 'display:grid;gap:8px;min-width:0;margin-top:8px';
    details.append(summary, form);
    host.append(details);

    for (const [key, label, type, required] of [
      ['manufacturer', 'Manufacturer', 'text', false], ['part_number', 'Full part number', 'text', true],
      ['description', 'Description', 'text', true], ['supplier', 'Supplier', 'text', false],
      ['price', 'Customer price', 'number', true], ['supplier_rate', 'Supplier price', 'number', true],
    ]) {
      const caption = document.createElement('label');
      caption.textContent = label;
      const input = document.createElement('input');
      input.className = 'input';
      input.name = key;
      input.type = type;
      input.value = draft[key] || '';
      input.required = required;
      if (type === 'number') { input.step = '0.01'; input.min = '0'; }
      caption.append(input);
      form.append(caption);
    }
    const inquiry = document.createElement('input');
    inquiry.type = 'checkbox';
    inquiry.checked = !!draft.store_inquiry_only || /\b(controller|motor)\b|\bMC521\b/i.test([draft.description,draft.part_number].join(' '));
    const caption = document.createElement('label');
    caption.append(inquiry, ' Inquiry only on the storefront');
    const save = document.createElement('button');
    save.className = 'btn btn-orange'; save.type = 'submit'; save.textContent = 'Save catalog part';
    const full = document.createElement('button');
    full.type = 'button'; full.className = 'btn'; full.textContent = 'Open full part editor';
    const status = document.createElement('div');
    status.setAttribute('role', 'status');
    form.append(caption, save, full, status);
    const fields = () => ({...draft, ...Object.fromEntries(new FormData(form)), store_inquiry_only: inquiry.checked, moses_catalog_draft: true});
    full.onclick = () => { if (current()) openEditor(fields()); };
    form.onsubmit = async event => {
      event.preventDefault();
      if (!current() || save.disabled) return;
      save.disabled = full.disabled = true;
      try {
        const result = await savePart(fields());
        if (!result?.id) throw Error('Save could not be verified. Check the catalog before retrying.');
        if (current()) details.replaceWith(document.createTextNode('Saved to the parts catalog: ' + result.part_number));
      } catch (error) {
        if (current()) status.textContent = error.message;
      } finally { save.disabled = full.disabled = false; }
    };
  }
  window.PdsPartChat = {append};
})();
