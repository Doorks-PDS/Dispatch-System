(() => {
  'use strict';
  const messageFile=f=>!!f && (/\.(eml|msg)$/i.test(f.name)||['message/rfc822','application/vnd.ms-outlook'].includes(f.type));
  function contents(data){
    const files=Array.from(data.files||[]);
    if(!files.length)for(const item of data.items||[]){
      if(item.kind==='file'){const file=item.getAsFile();if(file)files.push(file);}
    }
    const plain=data.getData('text/plain')||'';
    const html=data.getData('text/html')||'';
    let formatted='';
    if(html){
      const template=document.createElement('template');template.innerHTML=html;
      template.content.querySelectorAll('script,style,head,title').forEach(n=>n.remove());
      template.content.querySelectorAll('br').forEach(n=>n.replaceWith(document.createTextNode('\n')));
      template.content.querySelectorAll('div,p,tr,li,blockquote').forEach(n=>n.prepend(document.createTextNode('\n')));
      formatted=(template.content.textContent||'').trim();
    }
    const isLink=text=>/^(https?:\/\/|file:\/\/|outlook:|ms-outlook:)\S+$/i.test(text.trim());
    const thread=text=>/(?:^|\n)\s*(From|Sent|Subject|To)\s*:/im.test(text) || /-----Original Message-----|On .+ wrote:/i.test(text);
    const isReference=text=>isLink(text)||/^[^\r\n]{1,250}\.(msg|eml)$/i.test(text.trim());
    const body=formatted && (!plain.trim() || isReference(plain) || thread(formatted)&&!thread(plain))?formatted:plain;
    const mail=files.find(messageFile);
    const referenceOnly=(!body.trim() && !files.length)||isLink(body)||/^[^\n]{1,250}\.(msg|eml)$/i.test(body.trim());
    // Outlook can copy its inline signature images and the selected message body together.
    if(body.trim() && !referenceOnly)return {body,files:[],mail:null,isThread:thread(body),referenceOnly:false};
    return {body,files,mail,isThread:thread(body),referenceOnly};
  }
  window.PDSEmailPaste={contents,messageFile};
})();
