/* #338: adapter for saved agenda structures; no network or UI side effects. */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.KunyuAgendaTemplates=api;})(globalThis,function(){
'use strict';
const validId=id=>typeof id==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(id);
const bounded=(n,max)=>Number.isSafeInteger(n)&&n>=0&&n<=max;
const stamp=value=>{
  const text=String(value||''), m=/^([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2}:[0-9]{2})/.exec(text);
  return m?m[1]+' '+m[2]:'';
};
function options(payload){
  if(!Array.isArray(payload?.templates))throw new TypeError('无法识别我的模板列表。');
  const seen=new Set(), rows=[];
  for(const r of payload.templates){
    if(!validId(r?.id)||seen.has(r.id)||typeof r.name!=='string'||!r.name.trim()||[...r.name].length>60||
       !bounded(r.item_count,40)||!bounded(r.duration_minutes,Number.MAX_SAFE_INTEGER))continue;
    seen.add(r.id);
    rows.push({id:r.id,name:r.name,summary:r.item_count+' 环节 / '+r.duration_minutes+' 分钟',
      at:stamp(r.created_at)});
  }
  // #730：历史同名模板可能已经存在；标签带日期/编号，免得在两份一样的名字里选错。
  const same=name=>rows.filter(row=>row.name===name).length>1, used=new Set();
  return rows.map(row=>{
    let label=row.name+' · '+row.summary;
    if(same(row.name)){
      label+=' · '+(row.at||'编号 '+row.id.slice(0,6));
      // 同一分钟保存的两份还可能撞标签；再补编号，保证下拉里能区分。
      if(used.has(label))label+=' · 编号 '+row.id.slice(0,6);
    }
    used.add(label);
    return {id:row.id,name:row.name,label};
  });
}
function toCues(record,expectedId){
  if(!validId(expectedId)||record?.id!==expectedId||!Array.isArray(record.agenda))throw new TypeError('无法识别此模板，原节目单未更改。');
  if(!record.agenda.length||record.agenda.length>40)throw new TypeError('模板环节数量不合要求，原节目单未更改。');
  return record.agenda.map((it,i)=>{
    if(typeof it?.title!=='string'||!it.title.trim()||it.title.length>120||typeof it.goal!=='string'||it.goal.length>500||
       !(it.minutes===null||bounded(it.minutes,180)))throw new TypeError('模板第 '+(i+1)+' 个环节无法使用，原节目单未更改。');
    return {id:'tpl-'+(i+1),kind:'human',title:it.title,minutes:it.minutes??0,topic:it.goal,
      owner:'',content:'',backup:'',question:'',backupQuestion:''};
  });
}
return Object.freeze({validId,options,toCues});});
