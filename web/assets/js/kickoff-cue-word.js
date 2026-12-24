/* Draft-only Word scripts. No upload; never writes a prepared line until the operator adopts it. */
(function () {
  'use strict';
  window.KunyuCueWord = function mount({get, script, notify}) {
    const pick=get('cue-word-pick'), file=get('cue-word-file'), panel=get('cue-word-review');
    const copy=get('cue-word-copy'), count=get('cue-word-count'), apply=get('cue-word-apply'), cancel=get('cue-word-cancel');
    const limit=()=>script.maxLength>0?script.maxLength:4000;
    const jobs=new Map(), drafts=new Map(), notes=new Map();
    let selected=null;
    function paint() {
      const busy=jobs.has(selected), review=drafts.has(selected);
      pick.disabled=!selected || busy;
      panel.hidden=!review; cancel.hidden=!busy && !review;
      if(review && copy.value!==drafts.get(selected))copy.value=drafts.get(selected);
      get('cue-word-note').textContent=busy?'正在本机读取…':notes.get(selected)||'';
      if(review){
        const max=limit();
        count.textContent=[...copy.value].length>max ? '台词超过 '+max+' 字，请选留本环节内容。':'';
        apply.disabled=!copy.value.trim() || [...copy.value].length>max;
        apply.textContent=script.value.trim()?'替换本环节台词':'采用为本环节台词';
      } else copy.value='';
    }
    function remove(id){jobs.delete(id);drafts.delete(id);notes.delete(id);paint();}
    function clear(){jobs.clear();drafts.clear();notes.clear();paint();}
    pick.addEventListener('click',()=>{if(!pick.disabled)file.click();});
    file.addEventListener('change',async()=>{
      const id=selected,f=file.files[0];file.value='';
      if(!id || !f || jobs.has(id))return;
      const job={};jobs.set(id,job);notes.delete(id);paint();
      try{
        if(!/\.docx$/i.test(f.name))throw Error('请选择 .docx 格式的 Word 文件。');
        if(!f.size || f.size>12*1024*1024)throw Error('请选择不超过 12 MB 的非空文档。');
        if(!window.KunyuAgendaSource?.readWord)throw Error('Word 读取组件未就绪，请重新打开或粘贴台词。');
        const extracted=(await window.KunyuAgendaSource.readWord(f)).trim();
        if(jobs.get(id)!==job)return;
        if(!extracted)throw Error('没有读到正文，请粘贴台词。');
        drafts.set(id,extracted);
      }catch(e){if(jobs.get(id)===job)notes.set(id,e.message);}
      finally{if(jobs.get(id)===job){jobs.delete(id);paint();}}
    });
    copy.addEventListener('input',()=>{if(drafts.has(selected)){drafts.set(selected,copy.value);paint();}});
    cancel.addEventListener('click',()=>remove(selected));
    apply.addEventListener('click',()=>{
      if(!selected || apply.disabled || !drafts.has(selected))return;
      // The reviewed text enters the ordinary unsaved edit path; neither saved plan nor output is touched.
      script.value=drafts.get(selected).trim();remove(selected);
      script.dispatchEvent(new Event('input',{bubbles:true}));script.focus();
      notify('已放入本环节台词，可继续修改。');
    });
    return {sync(id){selected=id;paint();},remove,clear,firstPending(){return jobs.keys().next().value||drafts.keys().next().value;}};
  };
})();
