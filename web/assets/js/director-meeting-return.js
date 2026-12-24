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
 let needsRecovery=false, prepareRetryable=false, prepareMessage='', recoveryBar=null;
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
 function clearPrepareIssue(){
   prepareRetryable=false;prepareMessage='';
 }
 function renderRecovery(){
   const needed=needsRecovery&&(dirty||conflict);
   if(!needed){
     if(recoveryBar){recoveryBar.remove();recoveryBar=null;}
     return;
   }
   if(!recoveryBar){
     recoveryBar=document.createElement('div');
     recoveryBar.id='meetingPlanRecovery';
     recoveryBar.setAttribute('role','group');
     recoveryBar.setAttribute('aria-label','本场节目单本地修改处理');
     const label=document.createElement('span');
     label.id='meetingPlanRecoveryText';
     const button=(id,text,primary)=>{
       const node=document.createElement('button');
       node.type='button';node.id=id;node.textContent=text;
       node.style.cssText='flex:none;padding:7px 14px;border-radius:14px;cursor:pointer;font:14px/1.4 inherit;color:#f4f5f7;background:'+(primary?'rgba(255,255,255,.12)':'transparent')+';border:1px solid rgba(255,255,255,'+(primary?'.3':'.2')+')';
       return node;
     };
     const exportButton=button('exportMeetingPlanDraft','导出草稿',false);
     exportButton.onclick=()=>{if(exportDraft())message('已导出本机节目单草稿。');};
     const discardButton=button('discardMeetingPlan','放弃本地修改并重拉',true);
     discardButton.onclick=async()=>{
       let ok=true;
       try{
         if(typeof window.KunyuDialog?.ask==='function')
           ok=await window.KunyuDialog.ask('放弃本地修改？','将丢弃本页尚未同步的节目单修改，并重新读取服务端版本。','放弃并重拉',{cancelLabel:'保留本地草稿'});
         else if(typeof window.confirm==='function')ok=window.confirm('放弃本地修改并重新读取服务端节目单？');
       }catch(_){ok=false;}
       if(ok)await discardLocal();
     };
     recoveryBar.append(label,exportButton,discardButton);
   }
   const openDialog=document.querySelector('dialog[open]');
   if(openDialog&&recoveryBar.parentElement!==openDialog&&!openDialog.contains(recoveryBar)){
     openDialog.append(recoveryBar);
   }else if(!openDialog&&recoveryBar.parentElement!==document.body){
     document.body.append(recoveryBar);
   }
   if(recoveryBar.parentElement!==document.body){
     recoveryBar.style.cssText='display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:12px 0 0;padding:10px 12px;border-radius:16px;background:rgba(127,127,127,.14);border:1px solid rgba(127,127,127,.3);font-size:13px;line-height:1.5';
   }else{
     recoveryBar.style.cssText='position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147483000;display:flex;flex-wrap:wrap;align-items:center;gap:10px;max-width:min(760px,calc(100vw - 32px));padding:14px 16px;border-radius:26px;color:#f4f5f7;background:rgba(20,21,25,.68);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.16);box-shadow:0 24px 80px rgba(0,0,0,.45);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif';
   }
   const text=recoveryBar.querySelector('#meetingPlanRecoveryText');
   if(text){
     text.style.cssText='flex:1;min-width:200px';
     text.textContent=(conflict?'节目单或会议已变化，本地修改尚未覆盖服务器。':
       dirty?.unconfirmed?'上次保存未确认，本地修改仍保留。':'本地节目单修改尚未保存。')+
       ' 请导出草稿核对，或放弃本地修改并重新读取。';
   }
 }
 const update=()=>{
   const writable=client.status().writable;
   saveButton.hidden=!dirty||!current||!writable;
   saveButton.disabled=saving||blocked||conflict||!same(dirty?.target,current);
   try{window.__kunyuSyncTemplateLocks?.();}catch(_){}
   renderRecovery();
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
         if(current){conflict=true;dirty=null;needsRecovery=false;clearPrepareIssue();rundownProblem='原会议已结束，请重新打开编导台';paintRundown();}
         current=null;return;
       }
       const changed=current && current.meeting_key!==next.meeting_key;
       if(changed && (dirty||dialog.open)){
         conflict=true;needsRecovery=!!dirty;clearPrepareIssue();
         rundownProblem='已切换会议，请先保留本地修改再重新打开编导台';paintRundown();return;
       }
       // An ordinary disconnect can lose the response AFTER the PUT commits. The
       // protected read may acknowledge only that exact record, never replay a save or TAKE.
       if(dirty?.unconfirmed && !dialog.open && confirms(next,dirty)){
         rendered(next);
         current=next;meetingWorkspaceKey=next.meeting_key;dirty=null;conflict=false;
         needsRecovery=false;clearPrepareIssue();
         note('本场节目单已同步，未切播','stage');return;
       }
       if(dirty||dialog.open){
         if((dirty&&!same(dirty.target,next))||(editTarget&&!same(editTarget,next))){
           conflict=true;needsRecovery=!!dirty;clearPrepareIssue();
           message('服务器节目单已变化，勿覆盖其他修改');
         }
         return;
       }
       if(current?.meeting_key===next.meeting_key && current?.version===next.version && current.rundown_id===next.rundown_id)return;
       if(next.plan)rendered(next);
       else if(changed||meetingWorkspaceKey && meetingWorkspaceKey!==next.meeting_key){
         rundownProblem='本场尚未关联节目单，请重新编辑或交接';paintRundown();
       }
       current=next;meetingWorkspaceKey=next.meeting_key;
       if(!dirty){conflict=false;needsRecovery=false;}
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
 function exportDraft() {
   try{
     const url=URL.createObjectURL(new Blob([core.exportPlan(cues)],{type:'application/json'}));
     const link=document.createElement('a');
     link.href=url;link.download='本机节目单草稿.json';link.click();
     setTimeout(()=>URL.revokeObjectURL(url),1000);
     return true;
   }catch(_){return false;}
 }
 async function discardLocal() {
   if(saving)return false;
   if(reading&&readPromise){try{await readPromise;}catch(_){}}
   const saved={dirty,editTarget,conflict,needsRecovery,rundownProblem,prepareRetryable,prepareMessage};
   dirty=null;editTarget=null;conflict=false;blocked=false;needsRecovery=false;
   clearPrepareIssue();lastRead=0;
   if(saved.conflict)rundownProblem='';
   update();
   if(dialog.open){
     dirty=saved.dirty;editTarget=saved.editTarget;conflict=saved.conflict;needsRecovery=saved.needsRecovery;
     prepareRetryable=saved.prepareRetryable;prepareMessage=saved.prepareMessage;
     message('请先关闭节目单编辑窗口，再重新读取本场节目单。');update();return false;
   }
   const ok=await read(true);
   if(!ok||blocked){
     dirty=saved.dirty;editTarget=saved.editTarget;conflict=saved.conflict;needsRecovery=saved.needsRecovery;
     rundownProblem=saved.rundownProblem;prepareRetryable=saved.prepareRetryable;prepareMessage=saved.prepareMessage;
     message('未能重新读取本场节目单，本地修改仍保留，请稍后重试。');update();return false;
   }
   if(current?.plan)rendered(current);
   if(dirty||conflict||blocked){update();return false;}
   message('');
   update();
   return true;
 }
 function recoveryCopy(){
   return '节目单或会议已变化，本地修改尚未覆盖服务器。请先核对并导出草稿，或放弃本地修改并重新同步。';
 }
 function retryPrepared(){
   if(!prepareRetryable||!dirty?.unconfirmed||conflict||blocked)return false;
   if(!same(dirty.target,current))return false;
   // The explicit retry already verified the server is still at this write
   // target. Drop only the stale write target; local cues stay and the next
   // accepted() builds the new save from them.
   dirty=null;needsRecovery=false;clearPrepareIssue();update();
   return true;
 }
 async function prepareSave() {
   if(saving||document.hidden||!client.state)return false;
   if(reading&&readPromise){try{await readPromise;}catch(_){}}
   if(dialog.open){
     clearPrepareIssue();
     prepareMessage='请先关闭节目单编辑窗口，再保存本场节目单。';
     message(prepareMessage);update();return false;
   }
   if(dirty?.unconfirmed){
     // Reconcile read-only with the draft still attached: read() may acknowledge
     // only the exact record that landed, and never render over local cues when
     // the server version changed.
     const draft=dirty;
     lastRead=0;
     const ok=await read(true);
     if(!ok){
       clearPrepareIssue();
       prepareMessage='未能同步本场节目单，播出未变。请检查网络后重试。';
       needsRecovery=!!dirty;message(prepareMessage);update();return false;
     }
     if(conflict){
       clearPrepareIssue();
       prepareMessage=recoveryCopy();
       needsRecovery=true;message(prepareMessage);update();return false;
     }
     if(blocked){
       clearPrepareIssue();
       prepareMessage='当前有另一场会议在进行，请先结束它再开始本场。';
       needsRecovery=!!dirty;message(prepareMessage);update();return false;
     }
     if(dirty && dirty===draft && dirty.unconfirmed){
       // The server did not land this exact record. Keep the draft and local
       // cues: an unchanged server target is explicitly retryable, anything
       // else requires export/discard instead of silently overwriting edits.
       const retry=same(dirty.target,current);
       prepareRetryable=retry;
       prepareMessage=retry?
         '上次保存未确认，本地修改仍保留。请先导出草稿核对，或再次确认重试。':
         recoveryCopy();
       needsRecovery=true;message(prepareMessage);update();return false;
     }
     clearPrepareIssue();needsRecovery=false;message('');update();
     return true;
   }
   if(conflict){
     clearPrepareIssue();
     prepareMessage=recoveryCopy();
     if(dirty)needsRecovery=true;
     message(prepareMessage);update();return false;
   }
   if(dirty){
     clearPrepareIssue();
     prepareMessage='本地节目单修改尚未保存。请先导出草稿，或放弃本地修改并重新同步。';
     needsRecovery=true;message(prepareMessage);update();return false;
   }
   if(blocked){
     // Retry only the read; never clear a draft or conflict first.
     lastRead=0;
     const ok=await read(true);
     if(!ok||blocked||conflict||dirty){clearPrepareIssue();return false;}
     clearPrepareIssue();message('');update();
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
     if(dirty===item){dirty=null;conflict=false;needsRecovery=false;clearPrepareIssue();}
     message('');
     note('本场节目单已保存，未切播','stage');
     return true;
   }catch(error){
     if(!error.status || error.status===408 || error.status<300 || error.status>=500)item.unconfirmed=true;
     if(error.status===409)conflict=true;
     if(dirty===item){needsRecovery=true;clearPrepareIssue();}
     note(conflict?'节目单或会议已变化，本地修改未覆盖服务器。请先导出草稿。':
       item.unconfirmed?'未收到保存确认，正在核对本场节目单':'仅本页保留：'+error.message,'error');
     return false;
   }finally{saving=false;update();}
 }
 window.KunyuDirectorMeetingReturn={
   prepareSave,
   retryable:()=>prepareRetryable,
   retryPrepared,
   prepareMessage:()=>prepareMessage,
   discardLocal,
   exportDraft,
   edit(){editTarget=snapshot();},
   accepted(){
     const target=editTarget;editTarget=null;
     if(!target||!rundownId){message('节目单仅保存在此标签页，尚未关联活动会议');return Promise.resolve(false);}
     dirty={target,id:rundownId,plan:JSON.parse(core.exportPlan(cues))};
     clearPrepareIssue();
     if(!same(target,current))conflict=true;
     needsRecovery=conflict;update();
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
 document.addEventListener('close',event=>{
   if(event.target?.tagName==='DIALOG')renderRecovery();
 },true);
 const timer=setInterval(read,6000);
 window.addEventListener('pagehide',()=>{clearInterval(timer);generation++;},{once:true});
})();
