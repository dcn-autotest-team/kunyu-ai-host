/* A locator identifies a locked plan, not a permission or a command. Never put the script,
 * a control token, or the last-used meeting in a link opened by another tab. */
(function (root) {
  'use strict';
  const idOK = id => typeof id === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id);
  const keyOK = key => typeof key === 'string' && key.length <= 128 && !/[\s\x00-\x1f\x7f]/.test(key);
  function canonical(value) {
    if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
    if (value !== null && typeof value === 'object') return '{' + Object.keys(value).sort()
      .map(key => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
    return JSON.stringify(value);
  }
  async function digest(plan) {
    const hash = await root.crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical(plan)));
    return Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2, '0')).join('');
  }
  async function link(id, plan, key = '') {
    if (!idOK(id) || !keyOK(key) || !plan || !Array.isArray(plan.cues)) throw new Error('节目单交接信息无效');
    const query = new URLSearchParams({rundown_id:id, plan_sha256:await digest(plan)});
    if (key) query.set('meeting_key', key);
    return 'host.html?' + query.toString();
  }
  async function read(search, {fetchRecord, importPlan}) {
    const q = new URLSearchParams(search), id = q.get('rundown_id'), hash = q.get('plan_sha256'), key = q.get('meeting_key') || '';
    if (!idOK(id) || !keyOK(key) || !/^[0-9a-f]{64}$/.test(hash || '') || q.has('event_pack') ||
        q.getAll('rundown_id').length !== 1 || q.getAll('plan_sha256').length !== 1 || q.getAll('meeting_key').length > 1)
      throw new Error('节目单链接无效，请从编导台重新打开。');
    const params = new URLSearchParams({rundown_id:id});
    // A meeting key names an already running instance. Its authoritative
    // version is in that live SQLite workspace, not in the rehearsal copy.
    const record = key ? await fetchRecord('api/show/meeting-session', 'data') :
                         await fetchRecord('api/show/rehearsal-plan?' + params, 'plan');
    if (!record || (key && record.status !== 'live') || record.rundown_id !== id || record.meeting_key !== key || !Number.isSafeInteger(record.version) ||
        record.version < 1 || !record.plan || await digest(record.plan) !== hash)
      throw new Error('节目单已变化或尚未同步，请从编导台重新打开。');
    // Use the same schema validator as the editor. In particular never invent IDs from
    // titles or positions, and do not turn a zero-minute skipped cue into a one-minute cue.
    // Only after checking the complete digest: rehearsal-only metadata must not
    // consume the portable plan's size budget or become a stage instruction.
    let portable = record.plan;
    if (!key && ['native', 'a924-glide-b'].includes(portable.stage_presenter)) {
      const {stage_presenter, stage_host, ...plan} = portable;
      portable = plan;
    }
    const active = importPlan(JSON.stringify(portable)).filter(c => c.minutes > 0);
    if (!active.length) throw new Error('这份节目单没有可运行的环节。');
    const agenda = active.map(c => ({id:c.id, title:c.title, minutes:c.minutes, type:c.kind,
      owner:c.owner, speaker:c.owner, script:c.content}));
    return {agenda, event:{rundown_id:id, plan_sha256:hash}};
  }
  root.KunyuHostRundown = Object.freeze({link, read});
})(globalThis);
