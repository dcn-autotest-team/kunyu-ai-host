// Xiaotai home-call host: final theme artwork, driven only by local playback level.
(() => {
  'use strict';
  const geom = window.KunyuA924Geometry, dialog = document.querySelector('#homeVoiceChat');
  const stage = dialog?.querySelector('.hv-rig');
  if (!stage || !geom?.draw) return;
  const script = document.currentScript;
  const base = script?.src ? new URL('.', script.src).href : new URL('assets/js/', document.baseURI).href;
  const width = 720, height = 405;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const assetFiles = {
    'female-wings': 'female-wings.png', 'female-bow': 'female-bow.png',
    'male-wings': 'male-wings.png', 'male-tie': 'male-tie.png',
    'wordmark': 'kuntai-wordmark.png'
  };
  const images = new Map(), loaded = {}, failed = new Set();
  let art = null, artState = 'new', ctx = null, frame = 0, last = 0;
  let phase = null, step = geom.motion(), meter = 0, previous = '';
  let painted = false, forcePaint = false, theme = 'female', voice = '', voiceAsked = false;

  const assetKeys = t => [t + '-wings', t === 'male' ? 'male-tie' : 'female-bow', 'wordmark'];
  const assetURL = key => new URL('../a924-theme/' + assetFiles[key] +
    '?asset_theme=20261222&motion_fx=20261222&theme_v10=20261222', base).href;
  function loadAsset(key) {
    if (loaded[key] || failed.has(key) || images.has(key)) return;
    const img = new Image();
    img.onload = () => { loaded[key] = img; repaint(true); };
    img.onerror = () => { failed.add(key); repaint(true); };
    img.src = assetURL(key);
    images.set(key, img);
  }
  function loadTheme(t) { assetKeys(t).forEach(loadAsset); }
  function assetsFor(t) {
    if (!assetKeys(t).every(key => loaded[key])) return null;
    const out = {};
    for (const key of Object.keys(loaded)) out[key] = loaded[key];
    return out;
  }
  function loadArt() {
    if (artState !== 'new') return;
    artState = 'loading';
    art = new Image();
    art.onload = () => { artState = 'ready'; repaint(true); };
    art.onerror = () => { artState = 'failed'; repaint(true); };
    art.src = new URL('../a924-kuntai.jpg?v=20261216-tai-silver', base).href;
  }
  function pickTheme() {
    const given = String(dialog.dataset.voiceTheme || '').trim().toLowerCase();
    if (given === 'male' || given === 'female') return given;
    return geom.themeFor ? geom.themeFor({voice}) : 'female';
  }
  function askVoice() {
    if (voiceAsked) return;
    voiceAsked = true;
    try {
      const token = window.KunyuControlToken?.get?.();
      const headers = token ? {'X-Control-Token': token} : undefined;
      fetch(new URL('api/programme', document.baseURI).href,
            {cache: 'no-store', credentials: 'same-origin', headers})
        .then(res => res.ok ? res.json() : null)
        .then(body => {
          const next = String(body?.data?.voice || body?.data?.default_voice || '').trim();
          if (!next || next === voice) return;
          voice = next;
          const wanted = pickTheme();
          if (wanted === theme) return;
          theme = wanted;
          loadTheme(theme);
          previous = '';
          repaint(true);
        }).catch(() => {});
    } catch (_) { /* optional theme refresh */ }
  }
  function resize() {
    const dpr = Math.max(1, Math.min(2, Number(devicePixelRatio) || 1));
    const w = Math.max(1, Math.round(width * dpr));
    const h = Math.round(w * height / width);
    if (stage.width !== w || stage.height !== h) { stage.width = w; stage.height = h; }
  }
  function repaint(force) {
    if (!ctx || !dialog.open || document.hidden) return;
    if (force) forcePaint = true;
    if (!frame) { last = 0; frame = requestAnimationFrame(paint); }
  }
  function paint(now) {
    frame = 0;
    if (!ctx || !dialog.open || document.hidden) return;
    const dt = last ? Math.min(.25, Math.max(.012, (now - last) / 1000)) : .016;
    last = now;
    const shot = step(phase, meter, dt);
    const still = reduce.matches || phase !== 'reply';
    const rms = still ? 0 : Math.round(shot.level * 256) / 256;
    const time = still ? 0 : now / 1000;
    const assets = assetsFor(theme);
    const pending = assetKeys(theme).some(key => !loaded[key] && !failed.has(key));
    if (!assets && pending) { last = 0; return; }
    if (!still || !painted || forcePaint || rms !== previous) {
      if (!assets && artState !== 'ready') {
        loadArt();
        if (artState !== 'ready') { last = 0; return; }
      }
      const ready = geom.draw(ctx, artState === 'ready' ? art : null, {
        rms, reducedMotion: still, time, assets: assets || undefined, theme, voice
      });
      if (ready) {
        previous = rms; painted = true; forcePaint = false;
        stage.dataset.layer = assets ? 'assets' : 'fallback';
        stage.toggleAttribute('data-ready', true);
        stage.toggleAttribute('data-tai', true);
      }
    }
    if (!still && phase === 'reply' && dialog.open && !document.hidden) {
      frame = requestAnimationFrame(paint);
    } else {
      last = 0;
    }
  }
  function refresh() {
    if (!dialog.open || document.hidden) {
      cancelAnimationFrame(frame);
      frame = last = meter = 0; phase = null; previous = ''; painted = forcePaint = false;
      voiceAsked = false; step = geom.motion();
      if (ctx) {
        stage.removeAttribute('data-ready'); stage.removeAttribute('data-tai');
        delete stage.dataset.layer;
        stage.width = stage.height = 1; ctx = null;
      }
      return;
    }
    if (!ctx) {
      ctx = stage.getContext('2d', {alpha: false});
      if (!ctx) return;
      resize();
      theme = pickTheme();
      loadTheme(theme);
      askVoice();
    }
    const state = dialog.dataset.callPhase;
    const next = reduce.matches ? 'still' : state === 'reply' ? 'reply' : 'listen';
    const value = next === 'reply' ? +dialog.style.getPropertyValue('--voice-level') || 0 : 0;
    const level = value < .035 ? 0 : Math.min(1, value);
    if (next === phase && level === meter && !forcePaint) return;
    if (next === 'still') { step = geom.motion(); previous = ''; }
    phase = next; meter = level;
    if (!frame) { last = 0; frame = requestAnimationFrame(paint); }
  }
  new MutationObserver(refresh).observe(dialog, {attributes: true, attributeFilter: ['open', 'data-call-phase', 'style']});
  document.addEventListener('visibilitychange', refresh);
  reduce.addEventListener?.('change', refresh);
  refresh();
})();
