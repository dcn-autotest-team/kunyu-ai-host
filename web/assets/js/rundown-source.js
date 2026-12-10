/* Convert operator-reviewed source text into local programme drafts. No storage or live commands. */
(() => {
  'use strict';
  const label = {
    title: /^(节目|环节|事项|活动|议程|内容|节目名称|环节名称|活动名称|主题|名称)$/,
    time: /^(时长|用时|持续时间|时段|时间|起止时间)(?:[（(]分钟[）)])?$/,
    owner: /^(负责人|主讲人|主持人|发言人|演讲人|嘉宾|人员)$/,
    script: /^(台词|主持词|口播|串词|串讲词|台本|主持稿|口播稿)$/,
  };
  const field = key => Object.keys(label).find(k=>label[k].test(key.trim()));
  function minutes(raw) {
    const s = String(raw || '').trim(); if (!s) return null;
    let m=s.match(/^(\d{1,3})\s*(?:分钟|分|min)?$/i);
    if (m && Number(m[1]) <= 180) return Number(m[1]);
    m=s.match(/^(\d{1,2})[:：](\d{2})\s*(?:[-~至—–～]|到)\s*(\d{1,2})[:：](\d{2})$/);
    if (m && +m[1]<24 && +m[2]<60 && +m[3]<24 && +m[4]<60) {
      const d=(+m[3]- +m[1])*60 + +m[4] - +m[2]; if (d>=0 && d<=180) return d;
    }
    throw Error('时长“'+s+'”无法确定，请改为 0–180 分钟或同日的起止时间。');
  }
  function parse(raw) {
    const rows=[]; let header=null;
    for (let line of raw.split(/\r?\n/).map(x=>x.trimEnd()).filter(x=>x.trim())) {
      const columns=line.split(/\t|\s*\|\s*/).map(x=>x.trim());
      if (columns[0]==='' && line.startsWith('|')) columns.shift();
      if (columns.length && !columns.at(-1) && line.endsWith('|')) columns.pop();
      const keys=columns.map(field);
      if (keys.includes('title') && keys.some(k=>k && k!=='title')) {header=keys; continue;}
      if (/^[:\s|\-]+$/.test(line)) continue;
      if (header && columns.length>1) {
        const row={}; header.forEach((k,i)=>{if(k)row[k]=columns[i] || ''});
        if (!row.title) throw Error('表格中有未命名的环节，请先补上名称。');
        rows.push(row); continue;
      }
      line=line.trim();
      const pair=line.match(/^([^：:]{1,8})[：:]\s*(.*)$/);
      if (pair && field(pair[1])) {
        const k=field(pair[1]);
        if(k==='title') {rows.push({title:pair[2]}); continue}
        if(!rows.length)throw Error('请在时长、人员和台词之前填写环节名称。');
        const row=rows.at(-1);
        if(k==='script' && row[k])row[k]+='\n'+pair[2]; else row[k]=pair[2];
        continue;
      }
      if(columns.length>1) throw Error('请为表格添加“环节、时长、负责人、台词”列名，或使用本机 AI 解析。');
      const match=line.match(/^(.*?)\s*[（(]\s*(\d{1,3}\s*(?:分钟|分|min))\s*[）)]\s*$/i);
      rows.push(match ? {title:match[1].trim(),time:match[2]} : {title:line});
    }
    if (!rows.length || rows.length>64) throw Error('每次可编排 1–64 个环节。');
    return rows;
  }
  function toCues(rows,core) {
    const blank=core.templates.find(x=>x.id==='blank').cues[0], batch=Date.now().toString(36);
    const cues=rows.map((r,i)=>{
      const title=r.title.trim(), kind=/^(茶歇|休息|午休)$/.test(title)?'break':
        /^(主持人开场|主持开场|主持收尾|主持人串场)$/.test(title)?'fixed':'human';
      return {...blank,id:'item-'+batch+'-'+i,title,kind,minutes:minutes(r.time)??0,owner:r.owner||'',content:r.script||''};
    });
    core.exportPlan(cues); return cues;
  }
  const api={parse,minutes,toCues};
  if (typeof module==='object' && module.exports) module.exports=api;
  else window.KunyuRundownSource=api;
})();