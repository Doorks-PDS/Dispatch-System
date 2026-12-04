(() => {
  let last = 0;
  async function activity(event) {
    const now = Date.now();
    if (!event.isTrusted || document.hidden || document.body.classList.contains('doorks-logged-out') || now-last < 60000) return;
    last = now;
    try {
      const response = await fetch('/auth/activity',{method:'POST',credentials:'same-origin'});
      if (response.status===401 && document.getElementById('workspaceMosesBubble')?.offsetParent) location.reload();
    } catch { /* A later interaction retries when the connection returns. */ }
  }
  for (const name of ['pointerdown','keydown','scroll']) document.addEventListener(name,activity,{capture:true,passive:true});
})();
