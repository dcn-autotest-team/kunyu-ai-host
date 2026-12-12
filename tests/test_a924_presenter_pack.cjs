const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {test}=require('node:test'),{parse}=require('../web/assets/js/presenter-pack.js');
test('a shipped reference, not a new GPU identity',()=>{
  assert.equal(parse(fs.readFileSync(path.join(__dirname,'../web/assets/presenters/a924-glide-b.kunyu-presenter.json'),'utf8')),'a924-glide-b');
});
test('only an exact known manifest is importable; untrusted input cannot control a show',()=>{
  for(const bad of [null,'{','[]','{}','null','true','x'.repeat(513),JSON.stringify({format:'kunyu.presenter.v1',presenter:'tpl_T07'}),
    ...['url','script','confirm','command','__proto__'].map(k=>JSON.stringify({format:'kunyu.presenter.v1',presenter:'a924-glide-b',[k]:'untrusted'}))])assert.throws(()=>parse(bad));
});
