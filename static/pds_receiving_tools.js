(() => {
  function element(tag,text){const el=document.createElement(tag);el.textContent=text||'';return el;}
  window.pdsPickReceiptPart=function(host,api,selected){
    const query=element('input');query.type='search';query.placeholder='Find catalog part';query.setAttribute('aria-label','Find catalog part');
    const list=element('select');list.setAttribute('aria-label','Catalog part');list.hidden=true;
    host.append(query,list);let sequence=0;
    query.oninput=async()=>{const seq=++sequence;selected('');list.hidden=true;
      if(!query.value.trim())return;
      try{const out=await api('/data/parts?limit=30&q='+encodeURIComponent(query.value.trim()));if(seq!==sequence)return;
        list.replaceChildren(new Option('Choose matching part',''));for(const p of out.items.filter(p=>p.item_type!=='service'))list.add(new Option([p.part_number,p.description].filter(Boolean).join(' · '),p.id));
        if(list.length===1)list.options[0].text='No matching parts';list.hidden=false;
      }catch{query.title='Catalog unavailable. Search again.';}
    };
    list.onchange=()=>selected(list.value);
  };
  window.pdsBillAttachment=function(host,form,api,po){
    const box=element('label','Attach supplier bill · Choose or drop a PDF or image');box.className='pds-bill-drop';
    const file=element('input');file.type='file';file.name='supplier_original';file.accept='.pdf,.png,.jpg,.jpeg,.webp,.heic';
    const read=element('button','Read bill');read.className='btn';read.type='button';read.disabled=true;
    const note=element('small');box.append(file);host.append(box,read,note);
    box.ondragover=e=>e.preventDefault();box.ondrop=e=>{e.preventDefault();if(e.dataTransfer.files.length===1){file.files=e.dataTransfer.files;file.onchange();}};
    file.onchange=()=>{read.disabled=!file.files.length;note.textContent='';};
    read.onclick=async()=>{const source=file.files[0];if(!source)return;read.disabled=true;const fd=new FormData();fd.append('file',source);
      try{const out=await api('/receipts/extract?kind=supplier_bill',{method:'POST',body:fd});if(!host.isConnected||file.files[0]!==source)return;const f=out.fields||{};
        if(po&&f.po_number&&po.trim().toUpperCase()!==f.po_number.trim().toUpperCase()){note.textContent='The bill lists '+f.po_number+'. Check the selected PO before saving.';return;}
        for(const [field,key] of Object.entries({supplier:'vendor',bill_number:'receipt_number',amount:'amount',bill_date:'date',due_date:'due_date',po_number:'po_number',freight:'freight'})){
          const input=form.elements[field];if(input&&!input.value&&f[key]!=null)input.value=f[key];
        }
        note.textContent=Object.keys(f).length?'Review the bill details before saving.':out.message||'Enter bill details from the original.';
      }catch(e){note.textContent=e.message;}finally{read.disabled=!file.files.length;}
    };
  };
})();
