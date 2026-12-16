/* A rehearsal selection is a programme draft, never a stage operation. */
(() => {
  'use strict';
  const WINGS = 'a924-glide-b';
  // These are two existing, local Qwen voice IDs, not new TTS profiles.
  // The actual catalogue decides availability; never add an unregistered ID.
  const voicesForTai = new Map([
    ['zh_meet_f01', '苏清和 · 清亮女声'],
    ['zh_meet_m01', '周明远 · 清朗男声']
  ]);
  const taiVoiceLabel = id => voicesForTai.get(id) || '';
  async function read(path) {
    const r = await fetch('api/' + path, {cache:'no-store',redirect:'error',signal:AbortSignal.timeout(9000)});
    if (r.status === 401 || r.status === 403) throw Error('auth');
    const data = r.ok && await r.json();
    if (data?.code !== 0 || !data.data) throw Error();
    return data.data;
  }
  function mount(trigger, {context, saved}) {
    const client = window.KunyuRehearsalPlan;
    if (!trigger || !client?.confirmHost) return;
    trigger.hidden = false;
    trigger.addEventListener('click', async () => {
      if (document.getElementById('planHostChoice')) return;
      const dialog = document.createElement('dialog');
      dialog.id = 'planHostChoice'; dialog.className = 'ma-confirm';
      dialog.setAttribute('aria-labelledby', 'planHostHeading');
      dialog.innerHTML = '<h2 id="planHostHeading">本场主持人</h2>' +
        '<img alt="" hidden><label>主持形象<select id="planHostFace" disabled></select></label>' +
        '<label>主持音色<select id="planHostVoice" disabled></select></label>' +
        '<p role="status">正在读取形象和音色…</p><div class="ma-actions">' +
        '<button type="button">取消</button><button type="button" id="planHostConfirm" disabled>本场使用</button></div>';
      document.body.append(dialog);
      const [face, voice] = dialog.querySelectorAll('select');
      const [cancel, confirm] = dialog.querySelectorAll('button');
      const status = dialog.querySelector('p'), image = dialog.querySelector('img');
      cancel.onclick = () => dialog.close();
      dialog.onclose = () => { dialog.remove(); trigger.focus({preventScroll:true}); };
      dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
      dialog.showModal();
      try {
        const [catalog, voices, current] = await Promise.all([read('avatar'),read('host/voices'),read('programme')]);
        if (!dialog.open) return;
        const {id} = context(false);
        const previous = client.hostFor(id);
        const items = catalog.avatars.filter(a => a?.status === 'completed' && /^(tpl_[A-Za-z0-9_]+|wave_stage_man)$/.test(a.avatar_id));
        const modes = catalog.procedural_presenters || [];
        if (modes.some(a => a?.kind === 'procedural-stage' && a.id === WINGS))
          items.unshift({avatar_id:WINGS,name:'T・AI · 小泰'});
        if (!items.length || !Array.isArray(voices.voices) || !voices.voices.length) throw Error();
        for (const a of items) face.add(new Option(a.name || a.avatar_id, a.avatar_id));
        const wings = (client.presenterFor(id) || WINGS) === WINGS;
        face.value = previous?.avatar_id || (wings && items[0].avatar_id === WINGS ? WINGS : items.find(a=>a.in_use)?.avatar_id || '');
        if (!face.value) { face.add(new Option('请选择',''),0); face.value=''; }
        face.disabled = false;
        const available = voices.voices.filter(v => typeof v === 'string' && v.trim());
        const first = [...voicesForTai.keys()].filter(v => available.includes(v));
        function voiceOptions(selected) {
          voice.replaceChildren();
          const section = (parent, label, ids) => {
            if (!ids.length) return;
            const group = document.createElement('optgroup');
            group.label = label;
            for (const id of ids) group.append(new Option(voices.display_names?.[id] || taiVoiceLabel(id) || id, id));
            parent.append(group);
          };
          if (face.value === WINGS && first.length) {
            section(voice, '小泰 · 系统音色', first);
            section(voice, '其他音色', available.filter(v => !voicesForTai.has(v)));
          } else {
            for (const v of available) voice.add(new Option(voices.display_names?.[v] || v, v));
          }
          voice.value = selected;
          if (!voice.value) { voice.add(new Option('请选择',''),0); voice.value=''; }
          voice.disabled = false;
        }
        const suggested=face.value===WINGS&&client.freshTai?.(id)&&available.includes('zh_meet_f01')?'zh_meet_f01':'';
        voiceOptions(previous?.voice || current.voice || suggested || current.default_voice || voices.default || '');
        function preview() {
          const a = items.find(item => item.avatar_id === face.value);
          const kind = a?.stage ? 'stage' : a?.poster ? 'poster' : a?.thumbnail ? 'thumbnail' : '';
          const src = a?.avatar_id === WINGS ? 'assets/a924-stage-poster.webp?v=20261216-tai-silver' :
            kind ? 'api/avatar/' + encodeURIComponent(a.avatar_id) + '/' + kind : '';
          image.hidden = !src;
          if (src) image.src = src;
          confirm.disabled = !face.value || !voice.value;
          status.textContent = confirm.disabled ? '请选择可用的形象和音色。' : '只保存到本场，正式上屏仍需确认。';
        }
        image.onerror = () => { image.hidden = true; };
        face.onchange = () => { voiceOptions(voice.value); preview(); };
        voice.onchange = preview;
        preview();
        confirm.onclick = async () => {
          if (confirm.disabled) return;
          confirm.disabled = cancel.disabled = face.disabled = voice.disabled = true;
          status.textContent = '正在保存…';
          try {
            const target = context(true);
            if (id && id !== target.id) throw Error('已切换节目单，请重新选择。');
            await client.confirmHost(target.id, target.plan, {avatar_id:face.value,voice:voice.value});
            dialog.close();
            saved(face.selectedOptions[0].text,voice.selectedOptions[0].text);
          } catch (e) {
            cancel.disabled = confirm.disabled = face.disabled = voice.disabled = false;
            if (client.conflict?.()) dialog.close();
            else status.textContent = e.status || e instanceof TypeError ? '尚未保存，请检查连接后重试。' : e.message;
          }
        };
      } catch (error) {
        if (dialog.open) status.textContent = error.message === 'auth'
          ? '请从已登录的编导台重新进入。原选择未变。'
          : '形象或音色库暂不可用，请稍后重试。原选择未变。';
      }
    });
  }
  window.KunyuRehearsalHost = {mount, taiVoiceLabel};
})();
