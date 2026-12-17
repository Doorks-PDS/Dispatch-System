/* Format only audio. Keep the dispatch text and QuickBooks references verbatim on screen. */
window.MosesSpokenText = (() => {
  const digits = 'zero one two three four five six seven eight nine'.split(' ');
  const teens = 'ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(' ');
  const tens = ['','','twenty','thirty','forty','fifty','sixty','seventy','eighty','ninety'];
  const individually = s => Array.from(s, digit => digits[Number(digit)]).join(' ');
  function group(s) {
    if (s.length === 1 || s.length > 2 || s.startsWith('0')) return individually(s);
    const n=Number(s);
    if(n<20)return teens[n-10];
    return tens[Math.floor(n/10)]+(n%10?' '+digits[n%10]:'');
  }
  function format(value, style='pairs') {
    let text=String(value).replace(/\[([^\]\n]+)\]\((?:https?:\/\/|\/)[^)]+\)/g,'$1')
      .replace(/\*\*|^#{1,4}\s+/gm,'');
    text=text.replace(/(?<![\w.-])#?(0[1-9]|1[0-2])(\d{2})-(\d{1,5})(?![\w-])/g,
      (_,month,year,seq)=>(style==='digits'?individually(month+year):group(month)+' '+group(year))+' dash '+group(seq));
    return text.replace(/\b(job\s*(?:number|#)\s*|(?:QB|QuickBooks)\s*(?:(?:invoice|PO|purchase order)\s*)?(?:number|#)\s*)(\d+)\b/gi,
      (all,label,num)=>label.replace(/#\s*$/,'number ')+individually(num));
  }
  function summary(value) {
    const text=String(value).trim();
    if(text.length<=540 && text.split('\n').length<=9)return text;
    const first=text.slice(0,460);
    const endings=Array.from(first.matchAll(/[.!?](?=\s)|\n/g));
    const end=endings.at(-1)?.index;
    const lead=end!=null && end>60 ? first.slice(0,end+1) : first.slice(0,first.lastIndexOf(' ')||460);
    return lead.trim()+' The rest is in the chat.';
  }
  function playback(value, result = {}) {
    const text = String(value || '').trim();
    if (result.review_summary && result.workspace === 'pds')
      return {text:result.review_summary, label:'Read full reply'};
    const card = result.schedule_card;
    if (card && Number.isInteger(card.total)) {
      if (!card.total) return {text:card.title + ' has no matching visits.', label:'Read aloud'};
      return {text:card.title + ' has ' + card.total + (card.total === 1 ? ' visit.' : ' visits.') +
        ' Want the details? Say “read it” or select Read full schedule.', label:'Read full schedule'};
    }
    if (text.length <= 320 && text.split('\n').length <= 5) return {text, label:'Read aloud'};
    const first = text.split(/\n|(?<=[.!?])\s+/)[0].trim();
    const lead = first && first.length <= 125 ? first : 'Your detailed reply is ready.';
    return {text:lead + ' Want me to read the rest? Say “read it” or select Read full reply.', label:'Read full reply'};
  }
  function chunks(text) {
    return text.match(/[\s\S]{1,210}(?:\s+|$)|[\s\S]{1,210}/g) || [];
  }
  function wantsFullRead(value) {
    return /^(?:(?:yes|please)[, ]+)?read (?:it|that|the (?:full |whole )?(?:schedule|reply|message))(?: (?:aloud|please))?[.!?]*$/i.test(String(value || '').trim());
  }
  return {format, summary, playback, chunks, wantsFullRead};
})();
