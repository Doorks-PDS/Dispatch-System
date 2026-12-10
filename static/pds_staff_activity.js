(() => {
  let last = 0, hiddenAt = null, panel, status, retry, login, checking;
  const staff = () => window.pdsCurrentStaff?.();
  const isPds = () => document.body.dataset.platform === 'pds' && Boolean(staff()?.id);
  let idleTimer;
  function armIdleCheck(){
    clearTimeout(idleTimer);
    idleTimer=setTimeout(()=>{if(!document.hidden && isPds())verify();},2*3600000);
  }
  armIdleCheck();
  function shield(message) {
    if (!panel) {
      panel = document.createElement('dialog');
      panel.setAttribute('aria-label','Tablet session');
      panel.style.cssText='max-width:min(90vw,420px);border:1px solid #d8e0dc;border-radius:14px;padding:20px';
      status = document.createElement('p');status.setAttribute('role','status');
      login = signInForm();login.hidden=true;
      retry = document.createElement('button');retry.className='btn';retry.textContent='Check session';
      retry.onclick=verify;
      panel.append(status, login, retry);
      panel.oncancel=e=>e.preventDefault();
      document.body.append(panel);
    }
    status.textContent=message;
    if (!panel.open) panel.showModal();
  }
  function signInForm() {
    const form=document.createElement('form');
    const account=document.createElement('p');
    account.textContent='Sign in as '+staff().username+' to resume this page.';
    const label=document.createElement('label'),caption=document.createElement('span'),input=document.createElement('input');
    const submit=document.createElement('button'),restart=document.createElement('button');
    submit.type='submit';submit.className='btn btn-orange';restart.type='button';restart.className='btn';
    restart.textContent='Start sign-in over';
    input.type='password';input.required=true;input.className='input';label.append(caption,input);
    let pin=false;
    function step(usePin){
      pin=usePin;input.value='';input.autocomplete=pin?'off':'current-password';
      input.inputMode=pin?'numeric':'text';caption.textContent=pin?'Staff PIN':'Password';
      submit.textContent=pin?'Verify PIN':'Sign in';restart.hidden=!pin;
    }
    step(false);restart.onclick=()=>{step(false);input.focus();};
    form.append(account,label,submit,restart);
    form.onsubmit=async event=>{
      event.preventDefault();if(submit.disabled)return;
      submit.disabled=true;restart.disabled=true;
      try{
        const payload=pin?{pin:input.value}:{username:staff().username,password:input.value};
        input.value='';
        const response=await fetch(pin?'/auth/login-pin':'/auth/login',{method:'POST',credentials:'same-origin',
          headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        const result=await response.json();
        if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:'Sign-in failed.');
        if(result.requires_pin){step(true);status.textContent='Enter your staff PIN.';input.focus();return;}
        step(false);await verify();
      }catch(error){status.textContent=error.message;input.focus();}
      finally{submit.disabled=false;restart.disabled=false;}
    };
    return form;
  }
  function expired() {
    if (!isPds()) return false;
    shield('Your session expired. Sign in here to continue.');
    login.hidden=false;
    return true;
  }
  window.PdsResume={check(){if(!isPds())return false;verify();return true;}};
  function verify() {
    if (!isPds() || checking) return;
    shield('Checking your session…');
    retry.disabled=true;
    return checking=fetch('/auth/me',{credentials:'same-origin',cache:'no-store',signal:window.AbortSignal?.timeout?.(12000)})
      .then(async response=>{
        if(!response.ok)throw Error();
        const me=await response.json(), current=staff();
        if(!me.logged_in){expired();return;}
        if(me.user?.id!==current?.id || me.user?.role!==(current.accountRole||current.role) || me.active_platform!=='pds'){
          login.hidden=false;status.textContent='Another employee, role, or workspace is active. Sign in to the original PDS account to continue this form.';return;
        }
        login.hidden=true;panel.close();armIdleCheck();
      }).catch(()=>{status.textContent='Could not reach Doorks. Your open form is still here. Check your connection and try again.';})
      .finally(()=>{retry.disabled=false;checking=null;});
  }
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){hiddenAt=Date.now();return;}
    if(panel?.open || (hiddenAt!==null && Date.now()-hiddenAt>=300000))verify();
    hiddenAt=null;
  });
  window.addEventListener('pageshow',event=>{if(event.persisted)verify();});
  async function activity(event) {
    const now=Date.now();
    if (!event.isTrusted || document.hidden || panel?.open || document.body.classList.contains('doorks-logged-out') || now-last<60000) return;
    last=now;
    try {
      const response=await fetch('/auth/activity',{method:'POST',credentials:'same-origin'});
      if(response.ok)armIdleCheck();
      if(response.status===401 && !expired() && document.getElementById('workspaceMosesBubble')?.offsetParent) location.reload();
    } catch { /* A later interaction retries when the connection returns. */ }
  }
  for(const name of ['pointerdown','keydown','scroll'])document.addEventListener(name,activity,{capture:true,passive:true});
})();
