// Named rehearsal presets for the desk. The stable core formats and default 180-minute plan stay unchanged.
(function (root, build) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = build;
  else root.KunyuKickoffDeskPrograms = build;
}(globalThis, function (core) {
  'use strict';
  // Reuse the approved example structure, including its single reviewed Q&A and ten-minute break.
  // Key by cue ID so changes in ordering never assign new durations to the wrong speaker.
  const durations = Object.freeze({
    '01':4,'02':12,'03':20,'04':13,'05':10,'06':15,
    '07':3,'08':16,'09':10,'10':10,'11':3,'12':4
  });
  const cues = Object.freeze(core.template.map(c =>
    Object.freeze({...c, minutes:durations[c.id]})));
  return Object.freeze(core.templates.flatMap(t => t.id === 'annual-180' ?
    [t, Object.freeze({id:'annual-120',label:'年度启动会 · 120 分钟',cues})] : [t]));
}));
