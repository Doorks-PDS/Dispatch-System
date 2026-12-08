window.PdsPurchaseLines = (() => {
  function lookup(input, search, browse, choose) {
    const results = document.createElement('div');
    results.className = 'pds-po-matches';
    results.hidden = true;
    browse(input, part => { reset(); choose(part); }, true);
    input.closest('.doc-part-field').after(results);
    let revision = 0, timer;
    function reset() {
      ++revision;
      clearTimeout(timer);
      if(results.hidden && !results.childElementCount)return;
      results.hidden = true;
      if(results.childNodes.length)results.replaceChildren();
    }
    input.addEventListener('input', () => {
      reset();
      const term = input.value.trim(), current = revision;
      if (term.length < 2) return;
      timer = setTimeout(async () => {
        try {
          const parts = await search({q:term, limit:12});
          if (revision !== current || !input.isConnected) return;
          for (const part of parts) {
            const option = document.createElement('button');
            option.type = 'button';
            option.textContent = [part.Item || part.part_number, part.Description || part.description].filter(Boolean).join(' — ');
            option.onmousedown = event => event.preventDefault();
            option.onclick = () => { reset(); choose(part); };
            results.append(option);
          }
          if (!parts.length) results.textContent = 'No matches';
        } catch {
          if (revision !== current) return;
          results.textContent = 'Catalog search unavailable';
        }
        results.hidden = false;
      }, 160);
    });
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !results.hidden) { event.stopPropagation(); reset(); }
      if (event.key === 'Enter') { event.preventDefault(); results.querySelector('button')?.click(); }
    });
    const host = results.parentElement;
    host.addEventListener('focusout', event => { if (!host.contains(event.relatedTarget) && !results.hidden) reset(); });
    return reset;
  }

  function estimatePicker(form, fetchEstimates, insert, hasLine) {
    const select = form.querySelector('#upoEstimates');
    const button = form.querySelector('#upoUseEstimate');
    const status = form.querySelector('#upoEstimateStatus');
    let estimates = [], revision = 0, activeJob = '';
    const key = (estimate, line) => JSON.stringify([activeJob, estimate.number, line.index]);
    function update() {
      const estimate = estimates[select.selectedIndex];
      select.hidden = estimates.length < 2;
      button.hidden = !estimate;
      if (estimate) {
        button.textContent = 'Use estimate parts' + (estimates.length === 1 ? ' · ' + estimate.number : '');
        button.disabled = estimate.lines.every(line => hasLine(key(estimate, line)));
      }
    }
    select.onchange = update;
    button.onclick = () => {
      const estimate = estimates[select.selectedIndex];
      if (!estimate || activeJob !== form.dataset.linkedJobId) return;
      for (const line of estimate.lines) {
        const source = key(estimate, line);
        if (!hasLine(source)) insert(line, source);
      }
      update();
    };
    async function refresh(jobId) {
      const current = ++revision;
      activeJob = jobId || '';
      estimates = [];
      select.replaceChildren();
      status.replaceChildren();
      update();
      if (!activeJob) return;
      try {
        const data = await fetchEstimates(jobId);
        if (current !== revision || !form.isConnected) return;
        estimates = data.estimates;
        for (const estimate of estimates) select.append(new Option(estimate.number, estimate.number));
        update();
      } catch {
        if (current !== revision || !form.isConnected) return;
        const retry = document.createElement('button');
        retry.type = 'button'; retry.className = 'btn'; retry.textContent = 'Retry estimate lookup';
        retry.onclick = () => refresh(jobId);
        status.append(retry);
      }
    }
    return {refresh, update};
  }
  return {lookup, estimatePicker};
})();
