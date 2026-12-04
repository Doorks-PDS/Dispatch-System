(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const portal = "/pds-portal";
  const preview = location.pathname === "/pds-office/portal-preview";
  const sections = ["jobs", "documents", "requests"];
  const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
  let account = null;
  let conversationContext = "";
  let generation = 0;
  let requestAttempt = null;
  let activeSection = "jobs";
  let selectedSite = "";

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function note(id, message = "", error = false) {
    const el = byId(id);
    el.textContent = message;
    el.classList.toggle("error", error);
    if (id === "session-note") el.hidden = !message;
  }

  function lock(form, disabled) {
    for (const el of form.elements) el.disabled = disabled;
    form.setAttribute("aria-busy", String(disabled));
  }

  async function api(path, payload, authenticated = true) {
    const headers = { Accept: "application/json" };
    const options = { credentials: "same-origin", cache: "no-store", headers };
    if (payload !== undefined) {
      options.method = "POST";
      headers["Content-Type"] = "application/json";
      if (authenticated && account) headers["X-Portal-CSRF"] = account.csrf;
      options.body = JSON.stringify(payload);
    }
    let res;
    try { res = await fetch(portal + path, options); }
    catch { throw new Error("Connection interrupted. Check your connection and try again."); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401 && authenticated && account) {
        signedOut("Your sign-in expired. Request a new link to continue.");
      }
      const message = typeof data.detail === "string" ? data.detail : null;
      const error = new Error(message || (res.status === 429
        ? "Please wait a moment before trying again." : "We couldn’t complete that request. Please try again."));
      error.status = res.status;
      throw error;
    }
    return data;
  }

  function signedOut(message = "") {
    generation++;
    account = null;
    conversationContext = "";
    requestAttempt = null;
    activeSection = "jobs";
    selectedSite = "";
    byId("site-filter").hidden = true;
    for (const id of ["account-company", "site-select", "account-email", "jobs-list", "documents-list", "requests-list", "messages", "request-job"]) {
      byId(id).replaceChildren();
    }
    for (const form of document.querySelectorAll("form")) { form.reset(); lock(form, false); }
    byId("account").hidden = true;
    byId("gate").hidden = false;
    note("request-note");
    note("moses-note");
    note("login-note", message);
    note("session-note");
    selectKind("dispatch");
    byId("gate-title").focus();
  }

  async function loadAccount(focus) {
    const started = generation;
    const data = await api("/me");
    if (started !== generation) return;
    // A different tab can change the portal session cookie for this entire browser.
    if (account && (account.csrf !== data.csrf || account.email !== data.email ||
        account.company !== data.company || account.company_name !== data.company_name)) {
      signedOut();
      focus = true;
    }
    account = data;
    byId("gate").hidden = true;
    byId("account").hidden = false;
    byId("account-company").textContent = account.company || account.company_name || "";
    byId("account-email").textContent = account.email;
    updateSiteOptions();
    note("session-note");
    renderJobs();
    renderDocuments();
    renderRequests();
    showSection(activeSection, false);
    if (focus) byId("account-title").focus();
  }

  function showSection(name, focus = true) {
    if (!sections.includes(name)) return;
    activeSection = name;
    byId("site-filter").hidden = name === "requests" || byId("site-select").options.length <= 2;
    for (const section of sections) {
      byId(section + "-panel").hidden = section !== name;
      const btn = document.querySelector('[data-section="' + section + '"]');
      if (section === name) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    }
    if (focus) byId(name + "-title").focus();
  }

  function date(value) {
    if (!value) return "";
    const text = String(value);
    const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(text);
    const candidate = new Date(dateOnly ? text + "T12:00:00" : text);
    return Number.isNaN(candidate.getTime()) ? text : candidate.toLocaleDateString("en-US",
      { month: "short", day: "numeric", year: "numeric" });
  }

  function dollars(value) {
    if (value == null || value === "" || !Number.isFinite(Number(value))) return "";
    return money.format(Number(value));
  }

  function safeLink(raw, payment) {
    if (typeof raw !== "string" || !raw) return null;
    try {
      const url = new URL(raw, location.origin);
      if (url.username || url.password) return null;
      if (url.origin === location.origin && url.pathname.startsWith(portal + "/")) return url.href;
      if (payment && url.protocol === "https:" && !url.port && /(^|\.)intuit\.com$/i.test(url.hostname)) return url.href;
    } catch { /* Missing or unsupported link. */ }
    return null;
  }

  function action(text, handler) {
    const btn = node("button", text, "outline");
    btn.type = "button";
    btn.addEventListener("click", handler);
    return btn;
  }

  function link(text, url, pay) {
    const el = node("a", text, pay ? "action pay" : "action");
    el.href = url;
    el.referrerPolicy = "no-referrer";
    return el;
  }

  function record(title, status = "") {
    const el = node("article", null, "record");
    const head = node("div", null, "record-head");
    head.append(node("h3", title));
    if (status) head.append(node("span", status, "status-chip"));
    el.append(head);
    return el;
  }

  function renderList(id, rows, emptyText, render) {
    const box = byId(id);
    box.replaceChildren(...(rows.length ? rows.map(render) : [node("p", emptyText, "empty")]));
  }

  function siteKey(address) {
    return String(address || "").trim().replace(/\s+/g, " ").toLowerCase();
  }

  function updateSiteOptions() {
    const sites = new Map();
    for (const row of [...(account.jobs || []), ...(account.documents || [])]) {
      const key = siteKey(row.address);
      if (key && !sites.has(key)) sites.set(key, String(row.address).trim());
    }
    if (!sites.has(selectedSite) || sites.size < 2) selectedSite = "";
    const select = byId("site-select");
    const all = node("option", "All my locations");
    all.value = "";
    select.replaceChildren(all);
    for (const [key, address] of [...sites].sort((a, b) => a[1].localeCompare(b[1]))) {
      const option = node("option", address);
      option.value = key;
      select.append(option);
    }
    select.value = selectedSite;
  }

  function atSelectedSite(rows) {
    return selectedSite ? rows.filter(row => siteKey(row.address) === selectedSite) : rows;
  }

  function renderJobs() {
    const jobs = account.jobs || [];
    const empty = selectedSite ? "No work orders at this location." : "No work orders are available yet.";
    renderList("jobs-list", atSelectedSite(jobs), empty, job => {
      const el = record("Work order " + (job.number || job.id), job.status);
      if (job.address) el.append(node("p", job.address));
      if (job.visits?.length) {
        for (const visit of job.visits) el.append(node("p", [date(visit.date),visit.time].filter(Boolean).join(" · "), "meta"));
      } else {
        el.append(node("p", job.date ? "Scheduled for " + date(job.date) : "No confirmed visit on file", "meta"));
      }
      if (preview) return el;
      const actions = node("div", null, "actions");
      actions.append(action("Request schedule change", () => {
        startDraft({ kind: "reschedule", job_id: job.id, address: job.address, details: "" });
      }));
      el.append(actions);
      return el;
    });
    const select = byId("request-job");
    const selected = select.value;
    const placeholder = node("option", "Select a work order");
    placeholder.value = "";
    select.replaceChildren(placeholder);
    for (const job of jobs) {
      const option = node("option", [job.number || job.id, job.address].filter(Boolean).join(" · "));
      option.value = job.id;
      select.append(option);
    }
    select.value = selected;
  }

  function renderDocuments() {
    const empty = selectedSite ? "No documents at this location." : "No estimates or invoices are available yet.";
    renderList("documents-list", atSelectedSite(account.documents || []), empty, doc => {
      const kind = String(doc.kind || "Document");
      const title = kind.charAt(0).toUpperCase() + kind.slice(1);
      const el = record([title, doc.number].filter(Boolean).join(" "));
      if (doc.address) el.append(node("p", doc.address));
      if (doc.job_number) el.append(node("p", "Work order " + doc.job_number, "meta"));
      const balance = dollars(doc.balance);
      if (balance) el.append(node("p", "Balance " + balance, "balance"));
      if (doc.as_of) el.append(node("p", "QuickBooks updated " + date(doc.as_of), "meta"));
      const actions = node("div", null, "actions");
      const download = safeLink(doc.download, false);
      const pay = kind.toLowerCase() === "invoice" && doc.can_pay !== false && safeLink(doc.pay_url, true);
      if (download) actions.append(link("View " + kind.toLowerCase(), download, false));
      if (pay && (!balance || Number(doc.balance) > 0)) actions.append(link("Pay with QuickBooks", pay, true));
      if (kind.toLowerCase()==="invoice" && balance && Number(doc.balance)===0) {
        el.append(node("p","Paid in full","meta"));
      } else if (kind.toLowerCase()==="invoice" && doc.can_pay !== false && !pay && Number(doc.balance)>0) {
        el.append(node("p","Contact PDS billing for a payment link for this invoice.","meta"));
      }
      if (actions.childElementCount) el.append(actions);
      if (Array.isArray(doc.payments) && doc.payments.length) {
        const info = node("details");
        info.append(node("summary", "Payment history (" + doc.payments.length + ")"));
        const list = node("ul");
        for (const payment of doc.payments) list.append(node("li", [date(payment.date), dollars(payment.amount)].filter(Boolean).join(" · ")));
        info.append(list);
        el.append(info);
      }
      return el;
    });
  }

  function renderRequests() {
    renderList("requests-list", account.requests || [], "Your requests will appear here.", item => {
      const el = record(item.kind === "reschedule" ? "Schedule change" : "New work order", item.status);
      const job = (account.jobs || []).find(row => String(row.id) === String(item.job_id));
      if (job) el.append(node("p", "Work order " + (job.number || job.id), "meta"));
      if (item.address) el.append(node("p", item.address));
      if (item.details) el.append(node("p", item.details, "meta"));
      return el;
    });
  }

  function selectKind(kind) {
    const change = kind === "reschedule";
    byId("request-kind").value = change ? "reschedule" : "dispatch";
    byId("job-field").hidden = !change;
    byId("request-job").required = change;
    if (!change) byId("request-job").value = "";
  }

  function startDraft(draft, fromMoses = false) {
    showSection("requests", false);
    selectKind(draft.kind);
    byId("request-job").value = draft.job_id || "";
    byId("request-address").value = draft.address || "";
    byId("request-details").value = draft.details || "";
    note("request-note", fromMoses ? "Moses prepared this draft. Review it, then send it to PDS." : "");
    byId("requests-title").focus();
  }

  function message(who, content) {
    const el = node("div", null, who === "You" ? "message you" : "message");
    el.append(node("strong", who), document.createTextNode(String(content)));
    const list = byId("messages");
    list.append(el);
    list.scrollTop = list.scrollHeight;
  }

  document.querySelectorAll("[data-section]").forEach(btn => btn.addEventListener("click", () => showSection(btn.dataset.section)));
  byId("site-select").addEventListener("change", event => {
    selectedSite = event.target.value;
    renderJobs();
    renderDocuments();
  });
  if (preview) {
    byId("logout").hidden = true;
    byId("new-service").hidden = true;
    byId("request-form").hidden = true;
    byId("moses-form").hidden = true;
    document.querySelector(".assistant .intro").textContent = "Customers can ask Moses about these records when they sign in.";
    const status = byId("preview-note");
    status.hidden = false;
    status.textContent = "Read-only office preview";
    const selected = new URLSearchParams(location.hash.slice(1));
    const subject = {customer_id:selected.get("customer"), email:selected.get("email")};
    async function loadPreview() {
      let data;
      if (subject.customer_id || subject.email) {
        const response = await fetch("/pds-office/portal-manager/preview", {
          method:"POST", cache:"no-store", credentials:"same-origin",
          headers:{"Content-Type":"application/json","X-PDS-Portal-Office":"1"}, body:JSON.stringify(subject)
        });
        if (!response.ok) throw new Error("This preview is unavailable. Check the contact’s access in the Business Hub.");
        data = await response.json();
        status.textContent = "Read-only office preview · " + data.email;
      } else {
        status.textContent = "Read-only office preview · Sample records";
        data = {company:"Sample Property Group",email:"Site manager",jobs:[
          {id:"demo",number:"DEMO-01",address:"120 Sample Street",status:"Scheduled",visits:[]}
        ],documents:[{kind:"estimate",number:"DEMO-02",address:"120 Sample Street",job_number:"DEMO-01"}],
          requests:[{kind:"reschedule",job_id:"demo",details:"Please move the visit to the afternoon.",status:"Awaiting office review"}]};
      }
      account = data;
      byId("account").hidden = false;
      byId("account-company").textContent = data.company;
      byId("account-email").textContent = data.email;
      updateSiteOptions();renderJobs();renderDocuments();renderRequests();
      note("session-note");
      showSection(activeSection, false);
    }
    const refresh = () => loadPreview().catch(error => {
      account = null;byId("account").hidden = true;
      for (const id of ["account-company","account-email","jobs-list","documents-list","requests-list","site-select","request-job"]) byId(id).replaceChildren();
      note("session-note", error.message, true);
    });
    // Staff previews never bind customer write handlers or use a customer session.
    refresh();
    window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refresh(); });
    return;
  }
  byId("new-service").addEventListener("click", () => startDraft({ kind: "dispatch" }));
  byId("request-kind").addEventListener("change", event => selectKind(event.target.value));
  byId("request-job").addEventListener("change", event => {
    const job = (account.jobs || []).find(row => String(row.id) === event.target.value);
    if (job) byId("request-address").value = job.address || "";
  });

  byId("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const email = byId("email").value.trim();
    lock(form, true);
    note("login-note", "Requesting a sign-in link…");
    try {
      await api("/login", { email }, false);
      note("login-note", "If this address has portal access, a sign-in link is on its way. Open the link from your email.");
    } catch (error) { note("login-note", error.message, true); }
    finally { lock(form, false); }
  });

  byId("logout").addEventListener("click", async event => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try { await api("/logout", {}); signedOut("You’re signed out."); }
    catch (error) { if (account) note("session-note", error.message, true); }
    finally { btn.disabled = false; }
  });

  byId("request-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const kind = byId("request-kind").value;
    const payload = { kind, job_id: kind === "reschedule" ? byId("request-job").value : "",
      address: byId("request-address").value.trim(), details: byId("request-details").value.trim() };
    if (!payload.address || !payload.details) return note("request-note", "Enter a service address and request details.", true);
    const fingerprint = JSON.stringify(payload);
    if (requestAttempt?.fingerprint !== fingerprint) {
      requestAttempt = { fingerprint, key: crypto.randomUUID() };
    }
    lock(form, true);
    const started = generation;
    note("request-note", "Sending your request…");
    try {
      await api("/requests", { ...payload, request_key: requestAttempt.key });
      if (started !== generation) return;
      requestAttempt = null;
      form.reset();
      selectKind("dispatch");
      note("request-note", "Request sent to the PDS office.");
      try { await loadAccount(false); }
      catch { if (account) note("request-note", "Request sent. Refresh the page to reload your request history."); }
    } catch (error) { if (started === generation) note("request-note", error.message, true); }
    finally { if (started === generation) lock(form, false); }
  });

  byId("moses-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const text = byId("moses-message").value.trim();
    if (!text) return;
    lock(form, true);
    const started = generation;
    note("moses-note", "Moses is checking…");
    try {
      const result = await api("/moses", conversationContext ? {text,context:conversationContext} : {text});
      if (started !== generation) return;
      conversationContext = result.context || "";
      message("You", text);
      message("Moses", result.reply || "Please try asking another way.");
      byId("moses-message").value = "";
      note("moses-note");
      if (result.draft && ["dispatch", "reschedule"].includes(result.draft.kind)) {
        startDraft(result.draft, true);
      }
    } catch (error) { if (started === generation) note("moses-note", error.message, true); }
    finally { if (started === generation) lock(form, false); }
  });

  async function init() {
    const hash = new URLSearchParams(location.hash.slice(1));
    const token = hash.get("token");
    if (hash.has("token")) history.replaceState(null, "", location.pathname + location.search);
    if (token) {
      signedOut();
      byId("login-form").hidden=true;
      const confirm=byId("verify-link");
      confirm.hidden=false;
      await new Promise(resolve=>{confirm.onclick=resolve;});
      confirm.hidden=true;
      byId("login-form").hidden=false;
      note("login-note","Signing in…");
      try { await api("/verify", { token }, false); }
      catch (error) { signedOut(error.message + " Request a new sign-in link."); return; }
    }
    try { await loadAccount(true); }
    catch (error) { signedOut(error.status === 401 ? "" : error.message); }
  }

  window.addEventListener("hashchange", () => { if (new URLSearchParams(location.hash.slice(1)).has("token")) init(); });
  document.addEventListener("visibilitychange", async () => {
    if (!account || document.visibilityState !== "visible") return;
    try { await loadAccount(false); }
    catch (error) { if (account) note("session-note", error.message, true); }
  });
  window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
  init();
})();
