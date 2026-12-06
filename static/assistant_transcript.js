window.AssistantTranscript = {
  render(parent, content, inline) {
    const body = document.createElement('div');
    body.className = 'assistant-reply-body';
    let list = null, code = null, paragraph = null;
    for (const line of String(content || '').split('\n')) {
      if (/^\s*```/.test(line)) {
        if (code) code = null;
        else { code = document.createElement('pre'); body.append(code); }
        list = paragraph = null;
      } else if (code) {
        code.append(document.createTextNode(line + '\n'));
      } else if (!line.trim()) {
        list = paragraph = null;
      } else {
        const entry = line.match(/^\s*([-*•]|\d+[.)])\s+(.+)$/);
        const heading = line.match(/^#{1,4}\s+(.+)$/);
        if (entry) {
          const type = /^\d/.test(entry[1]) ? 'ol' : 'ul';
          if (list?.localName !== type) { list = document.createElement(type); body.append(list); }
          if (type === 'ol' && !list.childElementCount) list.start = Number.parseInt(entry[1], 10);
          const li = document.createElement('li'); inline(li, entry[2]); list.append(li); paragraph = null;
        } else if (heading) {
          const label = document.createElement('strong'); inline(label, heading[1]); body.append(label); list = paragraph = null;
        } else {
          list = null;
          if (!paragraph) { paragraph = document.createElement('p'); body.append(paragraph); }
          else paragraph.append(document.createElement('br'));
          inline(paragraph, line);
        }
      }
    }
    parent.append(body);
  },
  photo(parent, file) {
    if (!['image/png','image/jpeg','image/webp'].includes(file.type) || !window.createImageBitmap) return;
    createImageBitmap(file, {resizeWidth: 220, resizeQuality: 'medium'}).then(bitmap => {
      if (!parent.isConnected) { bitmap.close(); return; }
      const canvas = document.createElement('canvas');
      const scale = Math.min(1, 220 / bitmap.width, 144 / bitmap.height);
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas.setAttribute('role','img'); canvas.setAttribute('aria-label','Attached photo');
      canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
      bitmap.close(); parent.append(canvas);
    }).catch(()=>{});
  }
};
