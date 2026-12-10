/* Import locally: extracted content is plain text for review, never a show command. */
(() => {
  'use strict';
  const get = id => document.getElementById(id);
  const file = get('source-file'), zone = get('source-drop'), lines = get('source-lines');
  const status = get('source-status'), image = get('source-preview');
  const base = new URL('../vendor/agenda-local/', document.currentScript.src);
  const libs = new Map();
  function load(name) {
    if (!libs.has(name)) libs.set(name, new Promise((resolve,reject) => {
      const script = document.createElement('script');
      script.onload = resolve;
      script.onerror = () => { libs.delete(name); reject(Error('本机识别组件未能加载，请重试或粘贴文字。')); };
      script.src = new URL(name, base); document.head.append(script);
    }));
    return libs.get(name);
  }
  async function word(f) {
    await load('fflate.js');
    const buf = new Uint8Array(await f.arrayBuffer()), parts = [];
    let size = 0, done = false;
    const zip = new fflate.Unzip(entry => {
      if (entry.name !== 'word/document.xml') return;
      if (entry.originalSize > 4*1024*1024) throw Error('文档正文过大，请粘贴所需部分。');
      entry.ondata = (err, data, final) => {
        if (err) throw err;
        if ((size += data.length) > 4*1024*1024) throw Error('文档正文过大。');
        parts.push(data); done = final;
      };
      entry.start();
    });
    zip.register(fflate.UnzipInflate);
    for (let i=0; i<buf.length && !done; i+=8192) zip.push(buf.subarray(i,i+8192),i+8192>=buf.length);
    if (!done) throw Error('没有找到 Word 正文，请使用 .docx 文件。');
    const xml = new DOMParser().parseFromString(await new Blob(parts).text(),'application/xml');
    if (xml.doctype || xml.querySelector('parsererror')) throw Error('无法读取 Word 正文。');
    const w='http://schemas.openxmlformats.org/wordprocessingml/2006/main';
    const groups=new Map();
    for (const p of xml.getElementsByTagNameNS(w,'p')) {
      const t=Array.from(p.getElementsByTagNameNS(w,'t'),v=>v.textContent).join('').trim();
      let group=p;
      for(let n=p.parentElement;n;n=n.parentElement)if(n.localName==='tr'){group=n;break}
      if(t)groups.set(group,[groups.get(group),t].filter(Boolean).join('　'));
    }
    return [...groups.values()].join('\n');
  }
  let url, busy=false;
  async function read(f) {
    if (!f || busy) return;
    if (f.size>12*1024*1024) {status.textContent='文件超过 12 MB，请拆分或粘贴文字。';return}
    if(lines.value.trim()&&!confirm('替换待核对的文字？现有议程不变。'))return;
    busy=true; file.disabled=true;lines.readOnly=true;get('source-build').disabled=true;
    image.hidden=true;image.removeAttribute('src');if(url)URL.revokeObjectURL(url);
    let worker;
    try {
      status.textContent='正在本机读取…';
      let text;
      if (/\.docx$/i.test(f.name)) text=await word(f);
      else if (/\.txt$/i.test(f.name)) text=await f.text();
      else if (['image/png','image/jpeg','image/webp'].includes(f.type)) {
        url=URL.createObjectURL(f);image.src=url;image.hidden=false;await image.decode();
        if (image.naturalWidth*image.naturalHeight>16000000)throw Error('图片过大，请裁剪议程区域。');
        await load('tesseract.min.js');
        status.textContent='正在本机识别图片…';
        worker=await Tesseract.createWorker('chi_sim',1,{
          workerPath:new URL('worker.min.js',base).href,workerBlobURL:false,
          corePath:new URL('tesseract-core-lstm.wasm.js',base).href,langPath:base.href,cacheMethod:'none'
        });
        text=(await worker.recognize(image)).data.text;
      } else throw Error('支持 .docx、TXT、PNG、JPEG、WebP；其他文件请复制文字。');
      if(!text.trim())throw Error('没有读到文字，请对照原件填写。');
      lines.value=text.trim();status.textContent='请核对：每行一个环节，删去表头和无关内容。';lines.focus();
    }catch(err){status.textContent='未替换议程：'+err.message}
    finally{if(worker)await worker.terminate();busy=false;file.disabled=false;lines.readOnly=false;get('source-build').disabled=false}
  }
  file.onchange=()=>{const f=file.files[0];file.value='';read(f)};
  zone.ondragover=e=>e.preventDefault();zone.ondrop=e=>{e.preventDefault();read(e.dataTransfer.files[0])};
})();
