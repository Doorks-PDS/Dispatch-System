(() => {
  let last=0, hiddenAt=null, panel, status, retry, login, checking, idleTimer, deadline=0;
  let proof='', context='', binding, revision=0;
  const staff=()=>window.pdsCurrentStaff?.();
  const workspace=()=>document.body.dataset.platform;
  const active=()=>['pds','sdc'].includes(workspace()) && Boolean(staff()?.id);
  const key=()=>active()?JSON.stringify([staff().id,staff().role,workspace()]):'';
  // Each of these responses can replace the *whole* signed session cookie.
  // A background heartbeat must finish before an unlock, logout or workspace switch.
  let sessionWrite=Promise.resolve();
  function sessionFetch(url,options){
    const pending=sessionWrite.then(()=>fetch(url,options));
    sessionWrite=pending.then(()=>{},()=>{});
    return pending;
  }
  const request=(url,body)=>sessionFetch(url,{method:'POST',credentials:'same-origin',cache:'no-store',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:window.AbortSignal?.timeout?.(12000)});
  function arm(seconds=7200){
    clearTimeout(idleTimer);
    deadline=Date.now()+seconds*1000;
    idleTimer=setTimeout(()=>{if(!document.hidden && active() && !panel?.open)verify();},seconds*1000+250);
  }
  function forget(){
    proof=context='';revision++;binding=null;
    clearTimeout(idleTimer);deadline=0;
  }
  function bind(){
    const here=key();
    if(!here)return forget();
    if(context===here && (proof||binding))return;
    forget();context=here;arm();
    const seq=revision;
    // Never put the proof or the PIN in browser storage, history or a URL.
    binding=request('/auth/bind-tab',{user_id:staff().id,platform:workspace()}).then(async response=>{
      const data=response.ok && await response.json();
      if(data?.proof && seq===revision && key()===here){
        proof=data.proof;
        if(data.check_after>7140)last=Date.now();
        arm(data.check_after);
      }
    }).catch(()=>{}).finally(()=>{if(seq===revision)binding=null;});
  }
  function shield(message){
    if(!panel){
      panel=document.createElement('dialog');
      panel.setAttribute('aria-label','Tablet session');
      panel.style.cssText='width:min(88vw,390px);box-sizing:border-box;border:1px solid #d8e0dc;border-radius:16px;padding:20px;color:#15382e';
      status=document.createElement('p');status.setAttribute('role','status');status.style.margin='0 0 12px';
      login=signInForm();login.hidden=true;
      retry=document.createElement('button');retry.className='btn';retry.textContent='Check session';
      retry.onclick=verify;
      panel.append(status,login,retry);
      panel.oncancel=e=>e.preventDefault();
      document.body.append(panel);
    }
    status.textContent=message;
    if(!panel.open)panel.showModal();
  }
  function signInForm(){
    const form=document.createElement('form');
    const account=document.createElement('button');
    account.type='button';account.className='btn';account.style.cssText='display:block;width:100%;margin:0 0 14px;overflow-wrap:anywhere;background:#f0f7f3';
    const label=document.createElement('label'),caption=document.createElement('span'),input=document.createElement('input');
    const submit=document.createElement('button'),restart=document.createElement('button');
    submit.type='submit';submit.className='btn btn-orange';restart.type='button';restart.className='btn';
    input.type='password';input.required=true;input.className='input';label.append(caption,input);
    label.style.cssText='display:grid;gap:5px;margin-bottom:12px';input.style.fontSize='16px';
    account.onclick=()=>input.focus();
    let mode='password';
    form.step=next=>{
      mode=next;
      const pin=mode!=='password';
      account.textContent='Continue as '+(staff().name||staff().username)+' · '+workspace().toUpperCase();
      input.value='';input.autocomplete=pin?'off':'current-password';
      input.inputMode=pin?'numeric':'text';caption.textContent=pin?'Staff PIN':'Password';
      if(pin){input.maxLength=4;input.pattern='[0-9]{4}';}
      else{input.removeAttribute('maxlength');input.removeAttribute('pattern');}
      submit.textContent=mode==='resume'?'Unlock':pin?'Verify PIN':'Sign in';
      restart.textContent=mode==='resume'?'Use password':'Start sign-in over';restart.hidden=!pin;
    };
    restart.onclick=()=>{forget();form.step('password');status.textContent='Sign in to continue.';input.focus();};
    form.append(account,label,submit,restart);
    form.onsubmit=async event=>{
      event.preventDefault();if(submit.disabled||checking||!active())return;
      submit.disabled=restart.disabled=retry.disabled=true;
      try{
        const quick=mode==='resume',password=mode==='password',here=key();
        const payload=password?{username:staff().username,password:input.value}:quick?{pin:input.value,proof}:{pin:input.value};
        input.value='';
        if(password)forget();
        const response=await request(quick?'/auth/resume-tab':password?'/auth/login':'/auth/login-pin',payload);
        const result=await response.json();
        if(here!==key())throw Error('The workspace changed. Check the session again.');
        if(!response.ok){
          if(!password && result.detail!=='Invalid PIN' && response.status!==429){forget();form.step('password');}
          throw Error(typeof result.detail==='string'?result.detail:'Sign-in failed.');
        }
        if(result.requires_pin){form.step('pin');status.textContent='Enter your staff PIN.';input.focus();return;}
        if(!quick && workspace()==='sdc' && result.user?.id===staff().id && result.user.role==='office_admin'){
          await request('/platforms/switch',{platform:'sdc'});
        }
        forget();await verify();
      }catch(error){status.textContent=error.message;input.focus();}
      finally{submit.disabled=restart.disabled=retry.disabled=false;}
    };
    return form;
  }
  async function expired(){
    let quick=false;
    if(proof && context===key()){
      const response=await request('/auth/resume-tab',{proof});
      quick=response.ok && (await response.json()).pin_only;
    }
    if(!active())return;
    if(!quick)forget();
    shield(quick?'Your session paused. Enter your PIN to continue.':'Your session expired. Sign in here to continue.');
    login.step(quick?'resume':'password');login.hidden=false;
    login.querySelector('input').focus();
  }
  window.PdsResume={sessionFetch,check(){if(!active())return false;if(!panel?.open)verify();return true;}};
  function verify(){
    if(!active()||checking)return;
    shield('Checking your session…');
    retry.disabled=true;login.hidden=true;
    const here=key();
    return checking=fetch('/auth/me',{credentials:'same-origin',cache:'no-store',signal:window.AbortSignal?.timeout?.(12000)})
      .then(async response=>{
        if(!response.ok)throw Error();
        const me=await response.json(),current=staff();
        if(here!==key())throw Error();
        if(!me.logged_in){await expired();return;}
        if(me.user?.id!==current?.id || me.user?.role!==(current.accountRole||current.role) || me.active_platform!==workspace()){
          forget();login.step('password');login.hidden=false;
          status.textContent='Another employee, role, or workspace is active. Sign in to the original account to continue this form.';return;
        }
        login.hidden=true;panel.close();arm(me.check_after);bind();
      }).catch(()=>{status.textContent='Could not reach Doorks. Your open form is still here. Check your connection and try again.';})
      .finally(()=>{retry.disabled=false;checking=null;});
  }
  new MutationObserver(()=>{
    if(context!==key())bind();
  }).observe(document.body,{attributes:true,attributeFilter:['data-platform','class']});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){hiddenAt=Date.now();return;}
    if(panel?.open || (hiddenAt!==null && Date.now()-hiddenAt>=300000) || (deadline && Date.now()>=deadline))verify();
    hiddenAt=null;
  });
  window.addEventListener('pageshow',event=>{if(event.persisted)verify();});
  async function activity(event){
    const now=Date.now();
    if(!event.isTrusted || document.hidden || panel?.open || !active() || document.body.classList.contains('doorks-logged-out'))return;
    if(deadline && now>=deadline){verify();return;}
    if(now-last<60000 || document.querySelector('[aria-label="Office PIN"]'))return;
    last=now;
    try{
      const response=await request('/auth/activity',{});
      if(response.ok){arm((await response.json()).check_after);bind();}
      if(response.status===401 && !panel?.open)verify();
    }catch{ /* A later interaction retries when the connection returns. */ }
  }
  for(const name of ['pointerdown','keydown','scroll'])document.addEventListener(name,activity,{capture:true,passive:true});
})();
