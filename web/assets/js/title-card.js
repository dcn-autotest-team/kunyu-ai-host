/* A single renderer for local previews, the director monitors and the audience stage.
   Presentation only: no event handlers, storage, network or automatic playout. */
(function (root) {
  'use strict';
  function setup(select) {
    const styles = root.KunyuKickoffCore?.titleStyles;
    if (!styles) return;
    for (const [key, name] of Object.entries(styles))
      select.add(new Option(key ? name : name + '（默认）', key));
  }
  function paint(surface, title, style) {
    if (title == null) {
      delete surface.dataset.titleStyle;
      delete surface.dataset.titleDensity;
      return;
    }
    const key = style === 'spotlight' || style === 'summit' ? style : 'classic';
    const density = title.length > 160 ? 'small' : title.length > 72 ? 'compact' : title.length > 32 ? 'long' : 'normal';
    if (surface.dataset.titleStyle !== key) surface.dataset.titleStyle = key;
    if (surface.dataset.titleDensity !== density) surface.dataset.titleDensity = density;
    // Stage and monitor text already belongs to their normal output controllers.
    if (surface.classList.contains('kt-title-card')) {
      const label = surface.firstElementChild;
      if (label.textContent !== title) label.textContent = title;
    }
  }
  function edit(select, enabled, title) {
    const row = select.closest('.kt-title-edit');
    row.hidden = !enabled || !select.options.length;
    if (!row.hidden) paint(row.querySelector('.kt-title-card'), title.trim() || '环节标题', select.value);
  }
  function cue(surface, item) {
    surface.hidden = !item || !!item.deck || item.kind === 'fixed';
    if (!surface.hidden) paint(surface, item.title, item.titleStyle);
  }
  root.KunyuTitleCard = Object.freeze({setup, paint, edit, cue});
})(window);
