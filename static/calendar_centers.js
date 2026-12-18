(() => {
  const node=(tag,text,cls)=>{const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;};
  const button=(label,run)=>{const b=node('button',label);b.type='button';b.onclick=run;return b;};
  function atlas(calendar,fetchJSON,active){
    const grid=node('div','','atlas-day-grid'),side=node('aside','','day-inbox'),head=node('header'),list=node('div');
    side.setAttribute('aria-label','Atlas Center');
    const count=node('span'),refresh=button('Refresh',load);
    head.append(node('strong','Atlas Center'),count,refresh);
    side.append(head,list,button('Open Atlas Center',()=>active()&&window.atlasInbox.open()));
    calendar.before(grid);grid.append(calendar,side);
    async function load(){
      if(!active()||!side.isConnected)return;
      refresh.disabled=true;
      try{
        const data=await fetchJSON('/sdc/accounting/inbox');
        if(!active()||!side.isConnected)return;
        const pending=data.items.filter(r=>r.inbox_folder?r.inbox_folder==='Inbox':r.state==='Review'||['Draft','Check delivery'].includes(r.reply_status));
        count.textContent=String(pending.length);
        list.replaceChildren();
        if(!pending.length)list.append(node('p','No messages waiting for review.'));
        for(const r of pending){
          const item=button('',()=>active()&&window.atlasInbox.detail(r.id,load));
          item.append(node('small',[r.kind,r.reply_status==='Draft'?'Draft ready':r.vendor||r.original_sender].filter(Boolean).join(' · ')),node('span',r.subject||'Open message'));
          list.append(item);
        }
      }catch{count.textContent='';list.replaceChildren(node('p','Unable to load messages. Refresh to try again.'));}
      finally{refresh.disabled=false;}
    }
    load();
  }
  // The calendar keeps a single list of threads. Use the same review and reply
  // drawers as the full inbox so opening a card never routes or sends anything.
  function compact({root,nav,list,msg,search,reload,openCenter,setTab,review,compose,job,subject,from,kind,canDraft,quickReply,setReviewState}) {
    root.className='day-mail';
    list.className='day-mail-results';
    list.setAttribute('aria-label','Calendar messages');
    search.placeholder='Search messages';
    const picker=node('select');
    picker.setAttribute('aria-label','Message queue');
    picker.onchange=()=>{search.value='';list.scrollTop=0;setTab(picker.value);};
    function tool(label,glyph,action){
      const b=button(glyph,action);
      b.title=label;b.setAttribute('aria-label',label);return b;
    }
    const refresh=tool('Refresh inbox','↻',async()=>{
      if(refresh.disabled)return;
      refresh.disabled=true;
      try{await reload();}catch(err){msg.textContent=err.message;}finally{refresh.disabled=false;}
    });
    nav.setAttribute('aria-label','Calendar inbox controls');
    nav.append(picker,refresh,tool('Open full Moses Center','⤢',()=>openCenter(picker.value)));
    root.addEventListener('day-mail-shown',()=>refresh.click());
    const folds=new Map();
    const clock=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',month:'short',day:'numeric'});
    const time=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',hour:'numeric',minute:'2-digit'});
    const stamp=r=>{
      const date=new Date(r.created);
      if(!Number.isFinite(date.getTime()))return '';
      return (clock.format(date)===clock.format(new Date())?time:clock).format(date);
    };
    const labels={dispatch:'Dispatch draft',sales_lead:'Sales lead draft',approvals:'Estimate approval'};
    function metadata(r,isDraft){
      if(isDraft)return r.my_reply.status==='needs_review'?'Check delivery':'Draft reply';
      if(r.review_flag)return r.payment_confirmation?.kind || kind(r);
      if(r.visit_watch?.state==='watching')return 'Waiting for visit approval';
      if(r.waiting_for_po||r.shipment_review?.status==='waiting')return 'Awaiting PO sync';
      if(r.contextual_reply?.topic==='billing')return 'Billing correction';
      if(r.billing_review?.bill_to)return 'Bill To details';
      if(r.billing_review)return r.billing_review.contact_request?'Billing contact':'Payment terms';
      if(r.pickup_pending)return 'Waiting for pickup notice';
      if(r.auto_open_work && r.job_number)return 'Job '+r.job_number;
      const topic={schedule:'Scheduling request',parts:'Parts update',status:'Job update',keys:'Key request',question:'Question'}[r.contextual_reply?.topic];
      return labels[r.ready_work?.bucket]||topic||kind(r);
    }
    function card(r,isDraft){
      const b=button('',()=>isDraft?compose(r):review(r));
      b.className='day-mail-card';
      const meta=node('span','','day-mail-meta');
      meta.append(node('span',metadata(r,isDraft)),node('small',stamp(r)));
      if(r.review_flag){
        const flag=node('span','⚑ ','day-flag');flag.setAttribute('aria-label','Flagged');
        meta.firstChild.prepend(flag);b.classList.add('day-flagged');
      }
      const sender=(from(r)||'').replace(/\s*<[^>]*>/,'').replace(/^"|"$/g,'').trim();
      const text=subject(r);
      const caption=r.ready_work?.title||r.customer||sender||from(r);
      const hint=r.review_flag||r.waiting_for_po&&r.auto_reason||(r.shipment_review?r.next_step:
        r.billing_review?.summary||r.contextual_reply?.summary||r.ready_work?.address||r.address);
      b.append(meta,node('strong',text));
      const detail=[caption,hint].filter((v,i,all)=>v && v!==text && all.indexOf(v)===i).join(' · ');
      if(detail)b.append(node('small',detail));
      b.title=[text,detail].filter(Boolean).join('\n');
      return b;
    }
    // File just the selected message. An earlier message in the same thread
    // can still require its own answer, approval or accounting review.
    function entry(r,isDraft){
      const wrap=node('div','','day-mail-entry');
      wrap.append(card(r,isDraft));
      const reviewed=r.inbox_folder==='Reviewed'||(!r.inbox_folder&&r.state==='Resolved');
      // Filing a watched request invalidates scheduling permission. Keep its
      // stop control in the review panel instead of pausing it inadvertently.
      if(!setReviewState || r.inbox_folder==='Trash' || r.state==='Trash' || r.visit_watch?.state==='watching' ||
          (r.channel==='Phone'&&!['Review','Resolved'].includes(r.state)))return wrap;
      const label=reviewed?'Return to inbox':'Mark reviewed';
      const control=tool(label,reviewed?'↶':'✓',async()=>{
        if(control.disabled||!wrap.isConnected)return;
        control.disabled=true;msg.textContent='';
        const restoreFocus=document.activeElement===control;
        const index=Array.from(list.querySelectorAll('.day-mail-check')).indexOf(control);
        try{
          await setReviewState(r,!reviewed);
          if(restoreFocus && document.activeElement===document.body){
            const next=list.querySelectorAll('.day-mail-check');
            (next[Math.min(index,next.length-1)]||picker).focus({preventScroll:true});
          }
        }catch(err){msg.textContent=err.message||'Refresh the inbox and try again.';}
        finally{control.disabled=false;}
      });
      control.className='day-mail-check';
      control.setAttribute('aria-description',subject(r));
      wrap.append(control);
      return wrap;
    }
    function draw({tab,threads,counts,pending}) {
      picker.replaceChildren();
      for(const [key,count] of counts){
        picker.add(new Option(key+' ('+count+')',key,false,key===tab));
      }
      const groups=new Map(['Needs attention','Ready to review','My replies','Messages','Waiting for sync'].map(label=>[label,[]]));
      const grouped=tab==='Inbox'||tab==='Assigned to me';
      function bucket(r){
        if(!grouped)return 'Messages';
        if(r.review_flag)return 'Needs attention';
        if((r.triage?.level && r.triage.level!=='Routine') || r.my_reply?.status==='needs_review')return 'Needs attention';
        if(r.ready_work)return 'Ready to review';
        if(kind(r)==='Estimate approval')return 'Needs attention';
        if(pending(r))return 'My replies';
        if(r.waiting_for_po||r.shipment_review?.status==='waiting')return 'Waiting for sync';
        return 'Messages';
      }
      const content=document.createDocumentFragment();
      for(const thread of threads.values()){
        const flagged=thread.some(r=>r.review_flag);
        groups.get(grouped && flagged?'Needs attention':bucket(thread[0])).push(thread);
      }
      for(const [label,entries] of groups){
        if(!entries.length)continue;
        const section=node('details','','day-mail-section');
        const top=node('summary',label);
        top.append(node('span',String(entries.length)));section.append(top);
        const key=tab+'-'+label;
        const filtering=!!search.value.trim();
        section.open=filtering || (folds.get(key)??true);
        section.ontoggle=()=>{if(section.isConnected&&!filtering)folds.set(key,section.open);};
        for(const [r,...older] of entries){
          const row=node('article');
          row.append(entry(r,pending(r)));
          if(canDraft(r)){
            const draft=button('Draft reply',async()=>{
              draft.disabled=true;
              try{await quickReply(r);}catch(err){msg.textContent=err.message;}finally{draft.disabled=false;}
            });
            draft.title=r.contextual_reply.label;row.append(draft);
          }
          if(r.auto_open_work && r.job_id){
            row.append(button('Open job '+(r.job_number||''),async()=>{
              try{await job(r.job_id);}catch(err){msg.textContent=err.message;}
            }));
          }
          if(older.length){
            const history=node('details','','day-mail-earlier');
            history.append(node('summary',older.length+' earlier message'+(older.length===1?'':'s')+(older.some(r=>r.review_flag)?' · ⚑ Flagged':'')));
            for(const prior of older)history.append(entry(prior,pending(prior)));
            row.append(history);
          }
          section.append(row);
        }
        content.append(section);
      }
      if(!threads.size)content.append(node('p',search.value.trim()?'No matches in this queue.':'No messages in this queue.'));
      list.replaceChildren(content);
    }
    return draw;
  }
  function moses(rail,heading,body,title,mount,active){
    const bar=node('div','','day-tabs'),panel=node('div','','day-moses');
    bar.setAttribute('role','group');bar.setAttribute('aria-label','Calendar side panel');
    const work=button('Open work',()=>switchTo(false)),mail=button('Moses Center',()=>switchTo(true));
    function switchTo(on){
      if(on&&!active())return;
      const returning=on&&panel.hidden;
      rail.classList.toggle('reading-mail',on);
      panel.hidden=!on;
      work.setAttribute('aria-pressed',String(!on));mail.setAttribute('aria-pressed',String(on));
      if(returning)panel.querySelector('.day-mail')?.dispatchEvent(new Event('day-mail-shown'));
      if(on&&!panel.childNodes.length){
        panel.textContent='Loading inbox…';
        Promise.resolve(mount(panel)).catch(()=>panel.replaceChildren(button('Retry inbox',()=>{panel.replaceChildren();switchTo(true);})));
      }
    }
    bar.append(work,mail);rail.prepend(bar);rail.append(panel);
    const intake=rail.closest('.pds-office-month')?.querySelector('.pds-calendar-intake');
    if(intake){
      const shortcut=button('Moses inbox',()=>{
        if(!active())return;
        switchTo(true);
        mail.focus({preventScroll:true});
        rail.scrollIntoView({block:'start'});
      });
      shortcut.className='btn day-jump';
      intake.append(shortcut);
    }
    title.classList.add('day-work-caption');switchTo(false);
  }
  window.CalendarCenters={atlas,moses,compact};
})();
