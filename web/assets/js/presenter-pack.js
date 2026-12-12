// An import is a private local selection of an installed, known programme host.
// A file can never register script, mesh URLs, GPU identifiers, permissions or commands.
(function(root){
  'use strict';
  function parse(text){
    if(typeof text!=='string'||text.length>512)throw Error('不是支持的主持形象包');
    let x;
    try{x=JSON.parse(text)}catch{throw Error('形象包格式不正确')}
    if(!x||Array.isArray(x)||typeof x!=='object'||Object.keys(x).length!==2||
        x.format!=='kunyu.presenter.v1'||x.presenter!=='a924-glide-b')throw Error('不是支持的主持形象包');
    return x.presenter;
  }
  root.KunyuPresenterPack=Object.freeze({parse});
  if(typeof module==='object'&&module.exports)module.exports={parse};
})(typeof window==='object'?window:globalThis);
