// The terminal uses an authenticated repository API and isolated GitHub runners.
window.JesusTerminal = function({fetchJSON, submit, panel, openFiles}) {
  const dialog=document.createElement('dialog');
  dialog.className='jesus-terminal';dialog.setAttribute('aria-label','Atlas development terminal');
  dialog.innerHTML='<header><span class="jesus-lights" aria-hidden="true"><i></i><i></i><i></i></span><strong>Development terminal</strong><button type="button" aria-label="Close terminal">Close</button></header><div class="jesus-target"><label>Repository <select></select></label></div><nav aria-label="Repository commands"></nav><pre role="log" aria-live="polite"></pre><form><label for="jesusTerminalCommand">❯</label><input id="jesusTerminalCommand" aria-label="Terminal command" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Type a command"><button>Run</button></form>';
  document.body.append(dialog);
  const log=dialog.querySelector('pre'), select=dialog.querySelector('select'), field=dialog.querySelector('input');
  const form=dialog.querySelector('form'), previous=[];
  let cursor=0,serial=0,projectAlias='';
  const write=text=>{
    for(const line of String(text).slice(0,16000).split('\n')){
      const row=document.createElement('span');row.className=line.startsWith('+')?'diff-add':line.startsWith('-')?'diff-remove':line.includes(' % ')?'term-command':'';
      if(/^https:\/\/github\.com\/[^\s]+$/.test(line)){
        const link=document.createElement('a');link.href=line;link.textContent=line;link.target='_blank';link.rel='noopener';row.append(link);
      }else row.textContent=line;
      log.append(row);
    }
    while(log.children.length>300)log.firstChild.remove();
    log.scrollTop=log.scrollHeight;
  };
  const available=()=>document.body.dataset.platform==='sdc' && !panel.hidden;
  const reset=()=>{serial++;dialog.close();log.textContent='';previous.length=0;field.value='';projectAlias='';};
  dialog.querySelector('header button').onclick=()=>dialog.close();
  new MutationObserver(()=>{if(!available())reset();}).observe(panel,{attributes:true,attributeFilter:['hidden']});
  new MutationObserver(reset).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  const build=document.createElement('section');build.className='jesus-build';build.hidden=true;
  const brief=document.createElement('textarea');brief.placeholder='What should the software do?';brief.setAttribute('aria-label','Coding request');brief.maxLength=1200;
  const prepare=document.createElement('button');prepare.type='button';prepare.textContent='Review build request';
  build.append(brief,prepare);log.before(build);
  prepare.onclick=async()=>{
    if(!available()||!select.value||field.disabled||!brief.value.trim())return;
    const message='Propose code change for '+select.value+': '+brief.value.trim();
    dialog.close();await submit(message);
  };
  const help='git status  ·  git pull  ·  git add  ·  git commit  ·  git push\npytest  ·  release  ·  render deploy  ·  help';
  async function open(coding=false){
    if(!available())return;
    build.hidden=!coding;log.hidden=coding;form.hidden=coding;brief.value='';
    dialog.showModal();
    field.disabled=true;select.disabled=false;select.replaceChildren();
    const stamp=++serial;
    try{
      const result=await fetchJSON('/doorks-assistant/atlas/projects');
      if(!available()||stamp!==serial)return;
      for(const [alias,repo] of Object.entries(result.projects))select.add(new Option(repo,alias));
      if(result.projects[projectAlias])select.value=projectAlias;
      projectAlias=select.value;
      if(!log.textContent)write('Saddleback Design Co.  /  GitHub project console\n'+help);
      field.disabled=false;(coding?brief:field).focus();
    }catch(err){if(stamp===serial)write(err.message);}
  }
  const codeButton=document.createElement('button');codeButton.textContent='AI coding';codeButton.type='button';
  codeButton.onclick=()=>{build.hidden=false;log.hidden=form.hidden=true;brief.focus();};
  const files=document.createElement('button');files.type='button';files.textContent='Project files';
  files.onclick=()=>{if(!select.value||field.disabled)return;dialog.close();openFiles(select.value);};
  dialog.querySelector('nav').append(codeButton,files);
  for(const [name,command] of [['Workspace','git status'],['Render','render status'],['Build activity','builds'],['Commits','git log'],['Changes','gh pr list'],['Test runs','gh run list'],['Commands','help']]){
    const shortcut=document.createElement('button');shortcut.type='button';shortcut.textContent=name;
    shortcut.onclick=()=>{if(!field.disabled){build.hidden=true;log.hidden=form.hidden=false;field.value=command;form.requestSubmit();}};
    dialog.querySelector('nav').append(shortcut);
  }
  const release=document.createElement('button');release.type='button';release.textContent='Review release';
  dialog.querySelector('nav').append(release);
  release.onclick=async()=>{
    if(field.disabled||!select.value)return;
    const input=prompt('Which reviewed pull request should be released?');
    if(!input||!/^\d+$/.test(input.trim()))return;
    const number=input.trim(),project=select.value,stamp=serial;
    const command=line=>fetchJSON('/doorks-assistant/atlas/terminal',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project,line})});
    build.hidden=true;log.hidden=form.hidden=false;field.disabled=select.disabled=true;
    try{
      const view=await command('gh pr view '+number);
      if(!available()||!dialog.open||stamp!==serial)return;
      write(view.output);
      const sha=view.output.match(/^Revision ([a-f0-9]{40})$/m)?.[1];
      if(sha&&confirm('Merge PR #'+number+' at '+sha.slice(0,12)+' into '+select.selectedOptions[0].textContent+' main? Connected hosting may deploy it.')){
        const result=await command('release '+number+' '+sha);if(stamp===serial)write(result.output);
      }
    }catch(error){if(stamp===serial)write(error.message);}
    finally{if(stamp===serial)field.disabled=select.disabled=false;}
  };
  select.onchange=()=>{projectAlias=select.value;write('Project: '+select.selectedOptions[0].textContent);};
  field.onkeydown=e=>{
    if(e.key!=='ArrowUp'&&e.key!=='ArrowDown')return;
    e.preventDefault();cursor=Math.max(0,Math.min(previous.length,cursor+(e.key==='ArrowUp'?-1:1)));
    field.value=previous[cursor]||'';
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    const line=field.value.trim(), project=select.value, stamp=serial;
    if(!line||!available()||field.disabled||!project)return;
    previous.push(line);cursor=previous.length;field.value='';write(project+' % '+line);
    if(line==='clear'){log.textContent='';return;}
    if(line.startsWith('codex ')){
      const spec=line.slice(6).trim();
      if(!spec||spec.length>1200){write('Enter a build request of up to 1,200 characters.');return;}
      dialog.close();await submit('Propose code change for '+project+': '+spec);return;
    }
    field.disabled=select.disabled=true;
    try{
      const result=await fetchJSON('/doorks-assistant/atlas/terminal',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project,line})});
      if(available()&&stamp===serial)write(result.output);
    }catch(err){if(available()&&stamp===serial)write(err.message);}
    finally{if(stamp===serial){select.disabled=field.disabled=false;field.focus();}}
  };
  return {open};
};
