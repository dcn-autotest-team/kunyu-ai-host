/* #338: adapter for saved agenda structures; no network or UI side effects. */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.KunyuAgendaTemplates=api;})(globalThis,function(){
'use strict';
const validId=id=>typeof id==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(id);
const bounded=(n,max)=>Number.isSafeInteger(n)&&n>=0&&n<=max;
function options(payload){
  if(!Array.isArray(payload?.templates))throw new TypeError('无法识别我的模板列表。');
  const seen=new Set();
  return payload.templates.flatMap(r=>{
    if(!validId(r?.id)||seen.has(r.id)||typeof r.name!=='string'||!r.name.trim()||[...r.name].length>60||
       !bounded(r.item_count,40)||!bounded(r.duration_minutes,Number.MAX_SAFE_INTEGER))return [];
    seen.add(r.id);
    return [{id:r.id,label:r.name+' · '+r.item_count+' 环节 / '+r.duration_minutes+' 分钟'}];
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
