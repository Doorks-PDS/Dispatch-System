/* Ticket links open on top of the current form. No navigation or message is sent on load. */
window.PdsTicketDirectory=(()=>{
  'use strict';
  const el=(tag,text='',cls='')=>Object.assign(document.createElement(tag),{textContent:text,className:cls});
  const button=(text,run,cls='btn')=>Object.assign(el('button',text,cls),{type:'button',onclick:run});
  const compact=matchMedia('(max-width: 800px), (pointer: coarse)');
  const join=(...values)=>values.filter(Boolean).join(' · ');
  const localDay=value=>String(value||'').replace(/^(\d{4})-(\d{2})-(\d{2})$/,'$2/$3/$1');
  const enabled=()=>compact.matches||navigator.userAgentData?.mobile||
    (navigator.maxTouchPoints>1&&/iPad|Macintosh|Android/i.test(navigator.userAgent));
  const portable=link=>{
    if(!link.hasAttribute('href')&&!link.dataset.ticketMobile)return link;
    if(!link.dataset.ticketMobile){
      link.dataset.ticketMobile=link.getAttribute('href');
      link.dataset.mobileLabel=link.getAttribute('aria-label')||'';
    }
    if(enabled()&&/^(?:tel:|mailto:)/i.test(link.dataset.ticketMobile)){
      link.setAttribute('href',link.dataset.ticketMobile);
      if(link.dataset.mobileLabel)link.setAttribute('aria-label',link.dataset.mobileLabel);
    }else{
      link.removeAttribute('href');
      link.removeAttribute('aria-label');
    }
    return link;
  };
  compact.addEventListener('change',()=>document.querySelectorAll('a[data-ticket-mobile]').forEach(portable));

  function email(value){
    const box=el('span');
    for(const part of String(value||'').split(/([;,]\s*)/)){
      const address=part.trim();
      // Strictly one mailbox per action. Never accept a URL, headers or body via the saved value.
      if(!/^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$/.test(address)){box.append(part);continue}
      const link=el('a',address);link.href='mailto:'+address;
      link.setAttribute('aria-label','Email '+address);box.append(portable(link));
    }
    return box;
  }
  function maps(address,caption=address){
    const value=String(address||'').trim();
    if(!value||/^(?:—|-|n\/?a|tbd|none|unknown)$/i.test(value))return el('span',caption);
    const control=button(caption,()=>window.PDSOfficePanels('Open in maps',host=>{
      const panel=el('div','','ticket-directory');
      host.append(panel);panel.append(el('h3',value));
      for(const [label,url] of [['Apple Maps','https://maps.apple.com/?q='],['Google Maps','https://www.google.com/maps/search/?api=1&query=']]){
        const link=el('a',label+' ↗','btn');link.target='_blank';link.rel='noopener noreferrer';
        link.href=url+encodeURIComponent(value);panel.append(link);
      }
    }),'ticket-directory-link');
    control.title='Open in maps';control.setAttribute('aria-label','Open in maps · '+value);
    return control;
  }
  function fieldLinks(fields,job,open){
    for(const cell of fields.children){
      const box=cell.querySelector('.field'),label=cell.querySelector('.label')?.textContent.trim();
      if(!box||box.querySelector('input,textarea,select'))continue;
      if(label==='Address'&&job.address)box.replaceChildren(maps(job.address));
      if(label==='Email')box.replaceChildren(email(job.email||job.contact_email||box.textContent));
      if(label==='Contact'&&open&&job.contact)box.replaceChildren(button(job.contact,()=>open(true),'ticket-directory-link'));
    }
  }
  function facts(host,person){
    const line=(title,value)=>{
      if(!value)return;
      const row=el('div');row.append(el('small',title),value);host.append(row);
    };
    for(const [name,link] of window.PdsMosesCards.phoneLinks(person))line(name,link);
    if(person.email)line('Email',email(person.email));
    if(person.address)line('Address',maps([person.address,person.city,person.state,person.zip_code].filter(Boolean).join(', ')));
    if(person.invoice_email)line('Invoice email',email(person.invoice_email));
    if(person.payment_terms)line('Terms',person.payment_terms);
    if(person.notes)line('Directory notes',person.notes);
  }
  function jobList(host,items,job,tools){
    const top=el('section'),list=el('div','','ticket-related-jobs');
    top.append(el('h3','Related tickets ('+items.length+')'));
    const input=el('input','','input');input.type='search';input.placeholder='Search job, site, status or scope';
    input.setAttribute('aria-label','Filter related tickets');
    if(items.length>5)top.append(input);
    top.append(list);host.append(top);
    function draw(){
      list.replaceChildren();
      const q=input.value.trim().toLowerCase();
      const matches=items.filter(row=>!q||Object.values(row).join(' ').toLowerCase().includes(q));
      if(!matches.length)list.append(el('p',q?'No matches.':'No linked tickets.','hint'));
      let index=0;
      function next(){
        for(const row of matches.slice(index,index+8)){
          const current=row.id===job.id;
          const item=current?el('div','','ticket-related-item current'):button('',()=>tools.openJob(row.id),'ticket-related-item');
          const number=(row.kind==='sales_lead'?'Sales lead ':'Job ')+row.job_number;
          item.append(el('small',join(current&&'Current ticket',number,row.status,localDay(row.date))),el('strong',row.address||'No site address'));
          if(row.scope)item.append(el('span',row.scope));
          if(row.contact)item.append(el('span',row.contact,'hint'));
          list.append(item);
        }
        index+=8;
        if(index<matches.length)list.append(button('More tickets',e=>{e.currentTarget.remove();next()}));
      }
      next();
    }
    input.oninput=draw;draw();
  }
  function open(job,focusPerson,tools){
    if(!tools.allowed())return;
    const scope=window.MosesOffice613?.scopeToken();
    window.PDSOfficePanels('Customers & Contacts',host=>{
      host.classList.add('ticket-directory');
      const active=()=>host.isConnected&&tools.allowed()&&scope===window.MosesOffice613?.scopeToken();
      const search=button('Search customers & contacts',()=>{if(active())tools.search()});
      let version=0;
      async function load(selection){
        const round=++version;
        host.replaceChildren(el('p','Checking directory…','hint'));
        try{
          const data=await tools.fetch('/crm/ticket-profile/'+encodeURIComponent(job.id),{cache:'no-store'});
          if(!active()||version!==round)return;
          const {customer,contacts,jobs}=data;
          const render=person=>{
            if(!active())return;
            host.replaceChildren();
            host.scrollTop=0;
            const summary=el('section','','ticket-person');
            host.append(summary);
            if(person){
              summary.append(button('‹ '+customer.company_name,()=>render(null),'ticket-directory-link'));
              summary.append(el('h3',person.name));
              if(person.title)summary.append(el('span',person.title,'hint'));
              facts(summary,person);
              summary.append(button('Edit contact',()=>{if(active())tools.editContact(person,()=>load(person.id))}));
            }else{
              summary.append(el('h3',customer.company_name));
              facts(summary,customer);
              summary.append(button('Edit customer',()=>{if(active())tools.editCustomer(customer,()=>load(''))}));
              const people=el('section');
              people.append(el('h3','Contacts ('+contacts.length+')'));
              for(const contact of contacts){
                const choice=button('',()=>render(contact),'ticket-related-item');
                choice.append(el('strong',contact.name),el('span',join(contact.title,contact.email,contact.phone_number,contact.cell_phone)));
                people.append(choice);
              }
              host.append(people);
            }
            summary.append(el('small','Directory edits leave saved ticket details unchanged.'));
            jobList(host,person?jobs.filter(r=>r.contact_id===person.id):jobs,job,tools);
            host.append(search);
          };
          if(!customer){
            host.replaceChildren(el('h3',job.customer),el('p',data.reason),search);return;
          }
          const id=selection===true?data.active_contact:selection;
          const person=contacts.find(p=>p.id===id);
          render(person||null);
          if(selection&&!person)host.prepend(el('p','Check the contact. Choose the correct person under '+customer.company_name+'.','hint'));
        }catch(error){
          if(active()&&version===round)host.replaceChildren(el('p',error.message||'Could not load the directory.'),button('Try again',()=>load(selection)));
        }
      }
      load(focusPerson);
    });
  }
  return {portable,email,maps,fieldLinks,open,button};
})();
