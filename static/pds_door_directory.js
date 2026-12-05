(() => {
  const names = new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'});
  const tidy = value => String(value || '').trim().replace(/\s+/g, ' ');
  const key = value => tidy(value).toLowerCase();
  const suffixes = {street:'st', avenue:'ave', road:'rd', lane:'ln', drive:'dr', suite:'ste', boulevard:'blvd'};
  const siteKey = value => key(value).replace(/[.,]/g, ' ').replace(/\b\w+\b/g, word => suffixes[word] || word).replace(/\s+/g,' ').trim();

  function identities(records) {
    const known = new Map();
    // A legacy name can join a single known account. Ambiguous names remain separate.
    for (const record of records) {
      const label = key(record.customer);
      if (!label || !record.customer_id) continue;
      if (!known.has(label)) known.set(label, new Set());
      known.get(label).add(String(record.customer_id));
    }
    return known;
  }

  function group(records, known = identities(records)) {
    const customers = new Map();
    for (const record of records) {
      const customer = tidy(record.customer), address = tidy(record.address);
      const label = key(customer), matches = known.get(label);
      const account = record.customer_id || (matches?.size === 1 ? matches.values().next().value : '');
      const id = account ? 'id:' + account : customer ? 'name:' + label : 'contact:' + key(record.contact);
      if (!customers.has(id)) customers.set(id, {id, label:customer || tidy(record.contact) || 'Customer not recorded', sites:new Map(), count:0});
      const branch = customers.get(id);
      const sid = siteKey(address);
      if (!branch.sites.has(sid)) branch.sites.set(sid, {id:sid, label:address || 'Address not recorded', records:[]});
      branch.sites.get(sid).records.push(record);
      branch.count++;
    }
    return Array.from(customers.values()).sort((a,b) => names.compare(a.label,b.label));
  }

  function render(list, records, opening, known, openPanel, printing=false) {
    for (const customer of group(records, known)) {
      const sites = Array.from(customer.sites.values()).sort((a,b) => names.compare(a.label,b.label));
      function contents(body) {
        for (const site of sites) {
          const section = document.createElement('section'), heading = document.createElement('h3');
          heading.textContent = site.label;
          section.append(heading);
          const sorted = site.records.slice().sort((a,b) => names.compare(a.door_location||a.door_id||'', b.door_location||b.door_id||'') ||
            names.compare(a.door_type||'',b.door_type||'') || names.compare(a.door_id||'',b.door_id||''));
          for (const record of sorted) section.append(opening(record));
          body.append(section);
        }
      }
      if (printing) {
        const heading=document.createElement('h2');heading.textContent=customer.label;
        list.append(heading);contents(list);continue;
      }
      const button = document.createElement('button');
      button.type = 'button';button.className = 'btn pds-door-account';
      const name = document.createElement('strong'), count = document.createElement('span');
      name.textContent = customer.label;
      count.textContent = customer.count + (customer.count === 1 ? ' opening' : ' openings');
      button.append(name, count);
      button.onclick = () => openPanel(customer.label, contents);
      list.append(button);
    }
  }
  window.PdsDoorDirectory = {group, render, identities};
})();
