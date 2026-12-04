(() => {
  let last = 0, hiddenAt = null, panel, status, retry, login, checking;
  const staff = () => window.pdsCurrentStaff?.();
  const isPds = () => document.body.dataset.platform === 'pds' && Boolean(staff()?.id);
  function shield(message) {
    if (!panel) {
      panel = document.createElement('dialog');
      panel.setAttribute('aria-label','Tablet session');
      panel.style.cssText='max-width:min(90vw,420px);border:1px solid #d8e0dc;border-radius:14px;padding:20px';
      status = document.createElement('p');status.setAttribute('role','status');
      login = document.createElement('a');login.href='/ui';login.target='_blank';login.rel='noopener';
      login.className='btn';login.textContent='Sign in in another tab';
      retry = document.createElement('button');retry.className='btn';retry.textContent='Check session';
      retry.onclick=verify;
      panel.append(status, login, retry);
      panel.oncancel=e=>e.preventDefault();
      document.body.append(panel);
    }
    status.textContent=message;
    if (!panel.open) panel.showModal();
  }
  function expired() {
    if (!isPds()) return false;
    shield('Your session expired. Keep this tab open and sign in as the same employee in another tab. Then return here to continue.');
    return true;
  }
  window.PdsResume={check(){if(!isPds())return false;verify();return true;}};
  function verify() {
    if (!isPds() || checking) return;
    shield('Checking your session…');
    retry.disabled=true;
    checking=fetch('/auth/me',{credentials:'same-origin',cache:'no-store',signal:window.AbortSignal?.timeout?.(12000)})
      .then(async response=>{
        if(!response.ok)throw Error();
        const me=await response.json(), current=staff();
        if(!me.logged_in){expired();return;}
        if(me.user?.id!==current?.id || me.user?.role!==(current.accountRole||current.role) || me.active_platform!=='pds'){
          status.textContent='Another employee, role, or workspace is active. Sign in to the original PDS account to continue this form.';return;
        }
        panel.close();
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
      if(response.status===401 && !expired() && document.getElementById('workspaceMosesBubble')?.offsetParent) location.reload();
    } catch { /* A later interaction retries when the connection returns. */ }
  }
  for(const name of ['pointerdown','keydown','scroll'])document.addEventListener(name,activity,{capture:true,passive:true});
})();
