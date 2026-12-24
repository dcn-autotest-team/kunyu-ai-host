/* Private meeting programme. Reopening observes server state, never commands the stage.
 * The programme key identifies a record; it is not permission to save it. */
(() => {
 'use strict';
 const client=window.KunyuRehearsal, params=new URLSearchParams(location.search);
 if(!client?.enabled || params.get('remote')!=='1') return;
 const sessionId=(()=>{const v=params.get('session')||'';return /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(v)?v:'';})();
 // Explicit deep links may also carry rundown/rundown_id; while a foreign live
 // meeting wins, console-next exposes the effective target dynamically.
 const targetId=()=>{
   let v='';
   try{v=window.__kunyuEffectiveTarget?.()||''}catch(_){}
   return /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(v)?v:sessionId;
 };
 const saveButton=document.getElementById('saveMeetingPlan');
 let current=null, dirty=null, reading=false, saving=false, generation=0, editTarget=null, conflict=false;
 let blocked=false, lastRead=0, handoff=null, initialSettled=false, readPromise=null;
 const message=text=>{const label=document.getElementById('meetingPlanStatus');label.textContent=text;label.hidden=!text;};
 const snapshot=()=>!blocked&&current&&({key:current.meeting_key,version:current.version});
 const keyOk=record=>record && typeof record.meeting_key==='string' && !!record.meeting_key &&
   Number.isSafeInteger(record.version) && record.version>=0;
 const same=(a,b)=>a && b && a.key===b.meeting_key && a.version===b.version;
 // Compare JSON structurally: object member order is immaterial, cue order is not.
 const equalJSON=(a,b)=>a===b || (!!a && !!b && typeof a==='object' && typeof b==='object' &&
   Array.isArray(a)===Array.isArray(b) && Object.keys(a).length===Object.keys(b).length &&
   Object.keys(a).every(k=>Object.prototype.hasOwnProperty.call(b,k) && equalJSON(a[k],b[k])));
 const confirms=(record,item)=>keyOk(record) && record.status==='live' &&
   record.meeting_key===item.target.key && record.version===item.target.version+1 &&
   record.rundown_id===item.id && equalJSON(record.plan,item.plan);
 const update=()=>{
   const writable=client.status().writable;
   saveButton.hidden=!dirty||!current||!writable;
   saveButton.disabled=saving||blocked||conflict||!same(dirty?.target,current);
   try{window.__kunyuSyncTemplateLocks?.();}catch(_){}
 };
 function rendered(record) {
    const canonical=core.exportPlan(core.importPlan(JSON.stringify(record.plan)));
    if(!validRundownId(record.rundown_id))throw Error('服务器节目单编号无效');
    const state=client.state;
    const graphic=state?.graphic?.program,scene=state?.program;
    const onAir=graphic?.kind==='deck' && ['lower_third','avatar_live'].includes(scene?.scene)?graphic:scene?.data;
    // The current ShowState is authoritative. The DB cursor is just a fallback while disconnected.
    const cursor=state?onAir:record.program;
    const selected=cursor?.rundown_id===record.rundown_id?cursor.cue_id:undefined;
    if(meetingWorkspaceKey===record.meeting_key && rundownId===record.rundown_id && core.exportPlan(cues)===canonical){
      paintRundown(state);return;
    }
    receivePlan(canonical,{identity:record.rundown_id,selected,serverRestore:true});
    paintRundown(state);note('已恢复本场节目单，播出未变');
 }
 async function read(force=false) {
   if(window.__kunyuExplicitBlocked?.())return false;
   if(saving||document.hidden||!client.state)return false;
   if(reading){
     if(readPromise){try{await readPromise;}catch(_){}}
     return !reading&&!document.hidden&&!!client.state;
   }
   if(!force&&Date.now()-lastRead<1800)return false;
   lastRead=Date.now();
   reading=true;
   const own=generation;
   let stale=false;
   const run=(async()=>{
     try{
       const next=await client.getMeetingSession();
       if(own!==generation||saving){stale=true;return;}
       blocked=false;message('');
       if(next!==null && !keyOk(next))throw Error('会议记录不完整');
       const explicitTarget=targetId();
       if(next && explicitTarget && next.rundown_id!==explicitTarget){
         // 显式 session/节目单只认自己的 rundown；别的会议正在跑时不接管、不覆盖本场草稿。
         blocked=true;message('当前有另一场会议在进行，请先结束它再开始本场。');
         if(window.__kunyuExplicitLiveConflict?.(next)){current=null;return;}
         if(current&&current.meeting_key!==next.meeting_key){current=null;meetingWorkspaceKey='';}
         return;
       }
       if(!next) {
         if(!current && meetingWorkspaceKey)message('原会议已结束或未开始');
         // An old write target must never attach itself to the next meeting.
         if(current){conflict=true;dirty=null;rundownProblem='原会议已结束，请重新打开编导台';paintRundown();}
         current=null;return;
       }
       const changed=current && current.meeting_key!==next.meeting_key;
       if(changed && (dirty||dialog.open)){
         conflict=true;rundownProblem='已切换会议，请先保留本地修改再重新打开编导台';paintRundown();return;
       }
       // An ordinary disconnect can lose the response AFTER the PUT commits. The
       // protected read may acknowledge only that exact record, never replay a save or TAKE.
       if(dirty?.unconfirmed && !dialog.open && confirms(next,dirty)){
         rendered(next);
         current=next;meetingWorkspaceKey=next.meeting_key;dirty=null;conflict=false;
         note('本场节目单已同步，未切播','stage');return;
       }
       if(dirty||dialog.open){
         if((dirty&&!same(dirty.target,next))||(editTarget&&!same(editTarget,next))){conflict=true;message('服务器节目单已变化，勿覆盖其他修改');}
         return;
       }
       if(current?.meeting_key===next.meeting_key && current?.version===next.version && current.rundown_id===next.rundown_id)return;
       if(next.plan)rendered(next);
       else if(changed||meetingWorkspaceKey && meetingWorkspaceKey!==next.meeting_key){
         rundownProblem='本场尚未关联节目单，请重新编辑或交接';paintRundown();
       }
       current=next;meetingWorkspaceKey=next.meeting_key;
       if(!dirty)conflict=false;
       if(handoff && !next.plan && !dirty && !conflict){
         dirty={...handoff,target:snapshot()};message('节目单尚未保存到本场');
       }
       handoff=null;
     }catch(error){
       // A deployment without this protected endpoint keeps working in local/private draft mode.
       blocked=true;
       if(error.status===401||error.status===403)message('未获准读取本场节目单，播出未变');
       else if(error.status!==404)message('未能同步节目单，播出未变');
     }finally{
       reading=false;update();
       if(!initialSettled){
         initialSettled=true;
         document.dispatchEvent(new Event('kunyu:meeting-session-ready'));
       }
     }
   })();
   readPromise=run;
   try{
     await run;
     return !stale&&!blocked&&!document.hidden&&!!client.state;
   }finally{
     if(readPromise===run)readPromise=null;
   }
 }
 async function prepareSave() {
   if(saving||document.hidden||!client.state)return false;
   if(reading&&readPromise){try{await readPromise;}catch(_){}}
   if(dirty?.unconfirmed||conflict||blocked||(dirty&&!dirty.unconfirmed)){
     // A failed 403/409 save or a stale write target must not deadlock future
     // saves: discard the local write target and force a real reconciliation
     // read instead of relying on the throttled 6s poll.
     dirty=null;editTarget=null;conflict=false;blocked=false;lastRead=0;
     const ok=await read(true);
     if(!ok||blocked||conflict)return false;
   }
   return true;
 }
 async function commit() {
   if(!dirty||saving||blocked||conflict||!same(dirty.target,current)||!client.status().writable)return false;
   const item=dirty;generation++;saving=true;update();
   try{
     const saved=await client.saveMeetingPlan(item.target.key,item.target.version,item.id,item.plan);
     if(!confirms(saved,item))throw Error('未收到本场保存确认');
     current=saved;meetingWorkspaceKey=saved.meeting_key;
     if(dirty===item){dirty=null;conflict=false;}
     message('');
     note('本场节目单已保存，未切播','stage');
     return true;
   }catch(error){
     if(!error.status || error.status===408 || error.status<300 || error.status>=500)item.unconfirmed=true;
     if(error.status===409)conflict=true;
     note(conflict?'节目单或会议已变化，本地修改未覆盖服务器。请先导出草稿。':
       item.unconfirmed?'未收到保存确认，正在核对本场节目单':'仅本页保留：'+error.message,'error');
     return false;
   }finally{saving=false;update();}
 }
 window.KunyuDirectorMeetingReturn={
   prepareSave,
   edit(){editTarget=snapshot();},
   accepted(){
     const target=editTarget;editTarget=null;
     if(!target||!rundownId){message('节目单仅保存在此标签页，尚未关联活动会议');return Promise.resolve(false);}
     dirty={target,id:rundownId,plan:JSON.parse(core.exportPlan(cues))};
     if(!same(target,current))conflict=true;update();
     if(conflict){message('节目单或会议已变化，本地修改未覆盖服务器');return Promise.resolve(false);}
     return commit();
   },
   // Expose only a verified, saved target to the explicit live advance action.
   runBinding(){
     if(blocked||saving||dirty||conflict||dialog.open||rundownProblem||!current?.plan||
        current.status!=='live'||current.meeting_key!==meetingWorkspaceKey||current.rundown_id!==rundownId)return null;
     return {meeting_key:current.meeting_key,rundown_id:current.rundown_id,plan_version:current.version};
   },
   refresh:read, update, get initialSettled(){return initialSettled}
 };
 saveButton.onclick=commit;
 // Only an actual incoming explicit handoff can offer saving into an empty live meeting.
 if(window.kunyuIncomingRun && rundownId)handoff={id:rundownId,plan:JSON.parse(core.exportPlan(cues))};
 client.status().connected&&read();
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)read()});
 const timer=setInterval(read,6000);
 window.addEventListener('pagehide',()=>{clearInterval(timer);generation++;},{once:true});
})();
