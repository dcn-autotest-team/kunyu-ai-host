/* Shared rehearsal dialog. Decisions are never queued or reused by a second action. */
(function (root) {
  'use strict';
  const english = document.documentElement.lang.toLowerCase().startsWith('en');
  const notices = [], pending = new Set();
  let current = null;

  function open(options) {
    const {title, detail, label, value, notice, owner} = options;
    const input = value !== undefined;
    const rejected = input ? null : false;
    if (current || !document.body) return Promise.resolve(rejected);
    const previous = document.activeElement;
    const box = document.createElement('dialog');
    box.className = 'ma-confirm';
    box.setAttribute('aria-labelledby', 'ma-confirm-title');
    box.setAttribute('aria-describedby', 'ma-confirm-text');
    box.innerHTML = '<div class="meeting-agenda"><h2 id="ma-confirm-title"></h2>' +
      '<p id="ma-confirm-text" data-v="confirmText"></p><div class="ma-actions">' +
      '<button type="button" data-a="no" autofocus></button>' +
      '<button type="button" class="ma-primary" data-a="yes"></button></div></div>';
    const no = box.querySelector('[data-a=no]'), yes = box.querySelector('[data-a=yes]');
    box.querySelector('h2').textContent = title;
    box.querySelector('p').textContent = detail;
    no.textContent = options.cancelLabel || (english ? 'Cancel' : '取消');
    yes.textContent = label;
    if (notice) { no.remove(); yes.autofocus = true; }
    let field;
    if (input) {
      field = document.createElement('input');
      field.type = 'text';
      field.value = value;
      field.setAttribute('aria-labelledby', 'ma-confirm-title');
      field.setAttribute('aria-describedby', 'ma-confirm-text');
      box.querySelector('.ma-actions').before(field);
    }
    // Keep Bootstrap's existing focus boundary and any parent <dialog> intact.
    (previous?.closest?.('.modal.show') || document.body).append(box);
    return new Promise(resolve => {
      function answer(accepted) {
        if (current?.box !== box) return;
        current = null;
        root.removeEventListener('keydown', guard, true);
        root.removeEventListener('pagehide', leave);
        if (box.open) box.close();
        box.remove();
        if (previous?.isConnected && !previous.disabled && previous !== document.body) {
          try { previous.focus({preventScroll:true}); } catch (_) { /* not focusable */ }
        }
        resolve(accepted ? (input ? field.value : true) : rejected);
        queueMicrotask(showNext);
      }
      function guard(event) {
        if (!box.open || !box.contains(event.target)) return;
        // Do not let console shortcuts act behind a modal, including editor Esc.
        event.stopPropagation();
        if (event.isComposing) return;
        if (event.key === 'Escape') { event.preventDefault(); answer(false); }
        if (event.repeat && (event.key === 'Enter' || event.key === ' ')) event.preventDefault();
        if (!event.repeat && input && event.target === field && event.key === 'Enter') {
          event.preventDefault(); answer(true);
        }
      }
      function leave() {
        for (const queued of notices.splice(0)) queued.done(false);
        answer(false);
      }
      const cancel = () => answer(false);
      current = {box, owner, cancel, options};
      no.onclick = cancel;
      yes.onclick = () => answer(true);
      box.addEventListener('cancel', event => { event.preventDefault(); cancel(); });
      box.addEventListener('close', cancel);
      root.addEventListener('pagehide', leave);
      root.addEventListener('keydown', guard, true);
      try {
        box.showModal();
        (notice ? yes : no).focus({preventScroll:true});
      } catch (_) { cancel(); } // No native fallback: never approve a failed or unsupported dialog.
    });
  }

  function showNext() {
    if (current || !notices.length) return;
    const next = notices.shift();
    open(next.options).then(next.done);
  }

  function notice(detail, title = english ? 'Notice' : '提示') {
    const same = o => o?.notice && o.detail === detail && o.title === title;
    if (same(current?.options) || notices.some(item => same(item.options))) return Promise.resolve(false);
    return new Promise(done => {
      notices.push({options:{title, detail, label:english ? 'OK' : '知道了', notice:true}, done});
      showNext();
    });
  }

  // Hold through the network response, not just until the confirmation closes.
  async function once(key, operation) {
    if (pending.has(key)) return false;
    pending.add(key);
    try { return await operation(); } finally { pending.delete(key); }
  }

  // Existing pages keep their DOM IDs and <form method="dialog"> return values.
  // A close event fires later: fence rapid re-entry until that exact decision settles.
  function decide(dialog, accepted = 'confirm') {
    return once(dialog, () => new Promise(resolve => {
      if (dialog.open) { resolve(false); return; }
      dialog.returnValue = '';
      function settle() {
        root.removeEventListener('pagehide', cancel);
        resolve(dialog.returnValue === accepted);
      }
      function cancel() {
        dialog.removeEventListener('close', settle);
        root.removeEventListener('pagehide', cancel);
        if (dialog.open) dialog.close('cancel');
        resolve(false);
      }
      dialog.addEventListener('close', settle, {once:true});
      root.addEventListener('pagehide', cancel, {once:true});
      try {
        dialog.showModal();
        dialog.querySelector('[value="cancel"]')?.focus({preventScroll:true});
      } catch (_) { cancel(); }
    }));
  }

  root.KunyuDialog = Object.freeze({
    ask:(title, detail, label, options = {}) => open({title, detail, label,
      owner:options.owner, cancelLabel:options.cancelLabel}),
    requestText:(title, detail, label, value) => open({title, detail, label, value}),
    dismiss:owner => { if (owner && current?.owner === owner) current.cancel(); },
    notice, once, decide
  });
})(window);
