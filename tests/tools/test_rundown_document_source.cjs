const assert=require('node:assert/strict'), test=require('node:test');
const p=require('../../web/assets/js/rundown-source.js'),core=require('../../web/assets/js/kickoff-core.js');
test('table columns, blank owner and later source keep correct cue identity',()=>{
 const rows=p.parse('环节\t时长\t主持人\t主持词\n主持开场\t3 分钟\t\t欢迎大家\n主题报告\t09:03–09:18\t甲\t请甲发言');
 const cues=p.toCues(rows,core);assert.equal(cues[0].owner,'');assert.equal(cues[0].content,'欢迎大家');
 assert.equal(cues[1].owner,'甲');assert.equal(cues[1].minutes,15);
});
test('paragraph labels and title-only fallback; no inferred time or lines',()=>{
 const c=p.toCues(p.parse('环节：开场\n时长：3分钟\n台词：大家好\n台词：请就座\n茶歇\n总结（5分钟）'),core);
 assert.deepEqual(c.map(x=>x.minutes),[3,0,5]);assert.equal(c[0].content,'大家好\n请就座');assert.equal(c[1].content,'');
});
test('bad times and unlabeled tables require explicit edits; no clipping or invented fields',()=>{
 for(const s of ['18:00–08:00','10:78-11:00','181','整场'])assert.throws(()=>p.minutes(s));
 assert.throws(()=>p.parse('开场\t15\t王'));assert.throws(()=>p.parse('主持词：没有标题'));
 assert.throws(()=>p.toCues(p.parse('开'.repeat(130)),core));assert.equal(p.minutes('0分钟'),0);
});
