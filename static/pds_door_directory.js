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

  function render(list, records, opening, expanded, search, known) {
    function branch(parent, path, label, count, initial, fill) {
      const details = document.createElement('details'), summary = document.createElement('summary');
      const name = document.createElement('strong'), tally = document.createElement('span'), body = document.createElement('div');
      details.className = 'pds-door-branch';
      name.textContent = label;
      tally.textContent = count;
      summary.append(name,tally);
      details.append(summary,body);
      parent.append(details);
      const id = JSON.stringify(path);
      let mounted = false;
      const populate = () => { if (!mounted) { fill(body); mounted = true; } };
      details.open = expanded.get(id) ?? initial;
      if (details.open) populate();
      details.ontoggle = () => {
        if (!details.isConnected) return;
        expanded.set(id,details.open);
        if (details.open) populate();
      };
    }
    const customers = group(records, known);
    for (const c of customers) {
      const sites = Array.from(c.sites.values()).sort((a,b) => names.compare(a.label,b.label));
      branch(list,[c.id],c.label,c.count + (c.count===1?' opening':' openings'),!!search && customers.length===1,body => {
        for (const site of sites) {
          branch(body,[c.id,site.id],site.label,site.records.length + (site.records.length===1?' opening':' openings'),!!search && sites.length===1,doors => {
            const sorted = site.records.slice().sort((a,b) => names.compare(a.door_location||a.door_id||'',b.door_location||b.door_id||'') ||
              names.compare(a.door_type||'',b.door_type||'') || names.compare(a.door_id||'',b.door_id||''));
            for (const record of sorted) doors.append(opening(record));
          });
        }
      });
    }
  }
  window.PdsDoorDirectory = {group, render, identities};
})();
