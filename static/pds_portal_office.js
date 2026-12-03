window.PdsCustomerPortalOffice = (() => {
  const api = "/pds-office/portal-manager";
  const previewPath = "/pds-office/portal-preview";
  const fmt = new Intl.DateTimeFormat("en-US",{dateStyle:"medium",timeStyle:"short"});
  const date = epoch => epoch ? fmt.format(new Date(epoch*1000)) : "No verified sign-in recorded";

  function node(tag, value, css) {
    const el = document.createElement(tag);
    if (value) el.textContent = value;
    if (css) el.className = css;
    return el;
  }
  function link(label, href) {
    const a = node("a",label,"btn");a.href=href;a.target="_blank";a.rel="noopener noreferrer";return a;
  }
  function button(label, handler, css="btn") {
    const b = node("button",label,css);b.type="button";b.onclick=handler;return b;
  }
  function post(fetchJSON,path,body) {
    return fetchJSON(api+path,{method:"POST",headers:{"Content-Type":"application/json","X-PDS-Portal-Office":"1"},body:JSON.stringify(body)});
  }

  async function mount(host, fetchJSON, back) {
    const root=node("div","","pds-portal-manager");host.replaceChildren(root);
    const header=node("header"), actions=node("div","","pm-actions");
    header.append(node("h2","Customer Portal"),button("← Business Hub",back));
    const summary=node("div","","pm-grid"), config=node("p","","hint");
    const search=node("form","","card"), input=node("input","","input"), label=node("label","Find a customer or billing contact");
    const controls=node("div","","pm-actions"), find=node("button","Find access","btn btn-orange");
    input.type="email";input.required=true;input.id="pm-email";input.autocomplete="off";input.placeholder="Contact email";
    label.htmlFor=input.id;find.type="submit";controls.append(input,find);
    const found=node("div","","pm-list");found.setAttribute("aria-live","polite");
    search.append(label,controls,found);
    const records=node("section","","card"), heading=node("header"), types=node("select","","input");
    types.setAttribute("aria-label","Activity to display");
    for(const [key,text] of [["newest","Newly verified"],["recent","Recent sign-ins"],["paused","Paused access"],["activity","Office activity"]]){
      const option=node("option",text);option.value=key;types.append(option);
    }
    const list=node("div","","pm-list"), status=node("p","Loading portal activity…","hint");status.setAttribute("role","status");
    heading.append(node("h3","Portal activity"),types);records.append(heading,list);
    root.append(header,actions,config,summary,search,records,status);
    let state, generation=0;
    function openContact(row) {
      window.PDSOfficePanels(row.company, panel => {
        const details=node("section","","pds-portal-contact"), controls=node("div","","pm-actions");
        const status=node("p",row.paused ? "Access paused for this company." : "Eligible for this company.");
        details.append(node("h3",row.email),status,node("p","First verified · "+date(row.first_verified)),node("p","Last sign-in · "+date(row.last_verified)),controls);
        if(!row.paused) controls.append(link("Preview this contact’s portal",previewPath+"#"+new URLSearchParams({customer:row.customer_id,email:row.email})));
        if(state.can_manage) {
          const toggle=button(row.paused?"Restore access":"Pause access",async()=>{
            if(!window.confirm((row.paused?"Restore":"Pause")+" portal access for "+row.email+" at "+row.company+"?"))return;
            toggle.disabled=true;
            try{
              await post(fetchJSON,"/access",{customer_id:row.customer_id,email:row.email,paused:!row.paused});
              status.textContent=row.paused?"Access restored. The contact can request a fresh sign-in link.":"Access paused. Existing sessions and sign-in links for this company are closed.";
              controls.replaceChildren();
              await load();
              if(input.value.trim().toLowerCase()===row.email) await lookup();
            }catch(e){status.textContent=e.message;toggle.disabled=false;}
          });
          controls.append(toggle);
        }
        panel.append(details);
      });
    }
    function renderRow(target,row,subtitle) {
      const b=button("",()=>openContact(row),"pm-entry");
      b.append(node("strong",row.email),node("span",row.company),node("small",subtitle));target.append(b);
    }
    function renderActivity() {
      list.replaceChildren();
      for(const row of state[types.value]||[]) {
        if(types.value==="activity") {
          list.append(node("p",[row.action,row.email,row.company,row.actor,date(row.created)].join(" · "),"hint"));
        } else {
          renderRow(list,row,types.value==="paused"?"Paused":date(types.value==="newest"?row.first_verified:row.last_verified));
        }
      }
      if(!list.childElementCount)list.append(node("p","No activity in this view.","hint"));
    }
    async function lookup() {
      const ticket=++generation;found.replaceChildren();find.disabled=true;
      try {
        const data=await post(fetchJSON,"/lookup",{email:input.value.trim()});
        if(ticket!==generation||!root.isConnected)return;
        for(const row of data.items) renderRow(found,row,row.paused?"Paused":date(row.last_verified));
        if(!found.childElementCount)found.textContent="No eligible customer account found for that email.";
      }catch(e){if(ticket===generation)found.textContent=e.message;}
      finally{if(ticket===generation)find.disabled=false;}
    }
    search.onsubmit=e=>{e.preventDefault();lookup();};
    input.oninput=()=>{generation++;find.disabled=false;found.replaceChildren();};
    types.onchange=()=>{if(state)renderActivity();};
    async function load(){
      try{
        state=await fetchJSON(api);
        if(!root.isConnected)return;
        actions.replaceChildren(link("Preview sample portal",previewPath));
        if(state.public_url)actions.prepend(link("Open customer sign-in",state.public_url));
        config.textContent=state.public_url ? "Customers verify the mailbox where PDS sent their documents." : "Public sign-in is off. Set PDS_CUSTOMER_PORTAL_ORIGIN to your PDS HTTPS address to enable it. Office previews are available now.";
        summary.replaceChildren();
        for(const [key,title] of [["verified","Verified customer accounts"],["new_30d","First sign-ins in 30 days"],["pending_changes","Schedule changes awaiting review"]]){
          const box=node("div","","pm-metric");box.append(node("strong",String(state[key])),node("span",title));summary.append(box);
        }
        renderActivity();status.textContent="Sign-in history starts with version 6.51.";
      }catch(e){status.textContent=e.message;actions.replaceChildren(button("Retry",load));}
    }
    await load();
  }
  return {mount};
})();
