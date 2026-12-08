/* Preserve the originating Action Center queue while reviewing a child screen. */
window.PDSActionNavigation=function(panel,area,restore,sync,owner='action'){
  const attr='data-pds-'+owner+'-child';
  const events=new AbortController();
  let trigger=null, page=false, back=null, previousFocus=null;
  const layers=new Set();
  const active=()=>page||layers.size>0;
  const inPds=()=>document.body.dataset.platform==='pds';
  function mark(){
    document.body.setAttribute(attr,'');
    panel.inert=true;
  }
  function returnToBoard(){
    page=false;layers.clear();back?.remove();back=null;
    panel.inert=false;document.body.removeAttribute(attr);
    if(!inPds()||!panel.isConnected){trigger=null;return;}
    panel.hidden=false;restore();
    if(trigger?.isConnected)trigger.focus({preventScroll:true});
    trigger=null;previousFocus=null;sync();
  }
  function remembers(event){
    if(event.target.closest?.(".billing-confirm"))return;
    const element=event.target.closest?.('button,input,a,summary,[tabindex],.billing-board-ticket');
    if(inPds()&&!area.hidden&&!panel.hidden&&area.contains(element))trigger=element;
    else if(!active()&&!area.contains(event.target))trigger=null;
  }
  document.addEventListener('click',remembers,{capture:true,signal:events.signal});
  function workspace(){
    if(!inPds()||area.hidden||!trigger)return;
    page=true;mark();
    if(back)return;
    back=document.createElement('button');back.type='button';back.className='btn moses-board-return';
    back.textContent=owner==='action'?'Back to Action Center':'Back to Job Flow';back.onclick=returnToBoard;
    document.body.append(back);back.focus({preventScroll:true});
  }
  for(const kind of ['moses-open-quickbooks','moses-pds-inventory'])document.addEventListener(kind,workspace,{capture:true,signal:events.signal});
  function dialog(node){
    if(node.nodeType!==1||node===back||node===panel||node.hidden)return false;
    if(node.matches('.overlay,dialog[open],#pdsMosesWorkQueue,[role=dialog]'))return true;
    return getComputedStyle(node).position==='fixed' && !!node.querySelector('button,input,select,textarea') &&
      !node.matches('.moses-quick-dock,[role=status],[role=alert]');
  }
  const observer=new MutationObserver(changes=>{
    if(!panel.isConnected){observer.disconnect();events.abort();if(active())returnToBoard();return;}
    if(!inPds()){if(active())returnToBoard();return;}
    if(!trigger && !active())return;
    if(area.hidden && !active())return;
    const was=active();
    for(const layer of layers)if(!layer.isConnected||layer.hidden)layers.delete(layer);
    for(const change of changes)for(const node of change.addedNodes){
      if(!dialog(node))continue;
      const previous=[...layers].at(-1);
      if(previous && !previous.contains(node) && !node.matches('dialog:modal')){
        const level=parseInt(getComputedStyle(previous).zIndex,10);
        if(Number.isFinite(level) && (parseInt(getComputedStyle(node).zIndex,10)||0)<=level)node.style.zIndex=String(level+1);
      }
      layers.add(node);mark();
      const first=node.querySelector('.drawer-close,button:not(:disabled),input:not(:disabled)');
      if(first && !node.contains(document.activeElement))first.focus({preventScroll:true});
      previousFocus=first;
    }
    if(back)back.hidden=layers.size>0;
    if(was&&!active())returnToBoard();
    else if(layers.size && previousFocus && !previousFocus.isConnected){
      const top=[...layers].at(-1);previousFocus=top.querySelector('button,input');
      previousFocus?.focus({preventScroll:true});
    }
  });
  observer.observe(document.body,{childList:true,attributes:true,attributeFilter:['data-platform']});
  return {active};
};
