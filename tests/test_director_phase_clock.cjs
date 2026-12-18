const {test} = require('node:test');
const assert = require('node:assert/strict');
const {view,snapshot} = require('../web/assets/js/director-phase-clock');
const plan={first:'编排首项',next:'编排次项'};
const b={state:'discussing',agenda:[{title:'讲者报告',minutes:2},{title:'答疑',minutes:1}],current:0,item_started_at:10,item_remaining_sec:5};
const observe=(brain,age=0,live=true)=>view(live,plan,snapshot({running:false,brain}),age);
test('use host cursor even without capture; never join plan by title or index',()=>{
 assert.deepEqual(observe(b),['会议进行中','当前 1/2 · 讲者报告','下一项：答疑（计划 1 分钟）','计划剩余 0:05']);
 assert.equal(observe({...b,current:1})[2],'最后一项');
});
test('estimate ticks from server sample; at zero or overdue never move to next cue',()=>{
 assert.equal(observe(b,2500)[3],'计划剩余 0:03');
 assert.equal(observe(b,5000)[3],'已到计划时间');
 assert.deepEqual(observe(b,8000),['会议进行中','当前 1/2 · 讲者报告','下一项：答疑（计划 1 分钟）','已超时 0:03']);
 assert.equal(observe({...b,item_remaining_sec:-50})[3],'已超时 0:50');
});
test('no anchor, unknown duration, malformed numbers never count down',()=>{
 for(const override of [{item_started_at:0},{item_started_at:null},{item_remaining_sec:null},{item_remaining_sec:'5'},{agenda:[{title:'自由发言',minutes:0}]}])
  assert.equal(observe({...b,...override})[3],'剩余时间未确认');
});
test('manual takeover never scheduled; closing/closed have no next or timer',()=>{
 assert.equal(observe({...b,standby:true})[3],'待人工继续');
 for(const [st,name] of [['closing','会议收尾中'],['closed','会议已结束']])
  assert.deepEqual(observe({...b,state:st}),[name,'','','']);
});
test('未开会来自 brain，不把 ASR running 或本地彩排当正式会议',()=>{
 assert.equal(view(true,plan,snapshot({brain:null,running:true}))[0],'会议未开始');
 assert.deepEqual(observe(b,0,false),['会议未开始','计划首项：编排首项','随后：编排次项','']);
 assert.equal(observe({...b,state:'idle'})[0],'会议未开始');
});
test('失联、非 JSON、缺主持数据、过期、游标错误时不保留上次倒计时',()=>{
 for(const host of [null,{},false,{running:true},{brain:{state:'broken'}}])
  assert.deepEqual(view(true,plan,snapshot(host)),['会议进度待同步','','','']);
 assert.deepEqual(observe(b,16000),['会议进度待同步','','','']);
 assert.deepEqual(observe({...b,current:null}),['会议进行中','当前环节待确认','','']);
 assert.equal(observe({...b,current:4})[1],'当前环节待确认');
});
