'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {channelFor, waitIdle, waitSpeaking} = require('../web/assets/js/meeting-agenda-live.js');

const sleep = ms => new Promise(r => setTimeout(r, ms));
function reader(values, fallback = values[values.length - 1]) {
  let i = 0;
  return () => Promise.resolve(i < values.length ? values[i++] : fallback);
}

test('channelFor prefers the running meeting, then a visible connected avatar, never guesses', () => {
  assert.equal(channelFor({}, {brain:{state:'discussing'}}), 'host');
  assert.equal(channelFor({}, {brain:{state:'closing'}}), 'host');
  assert.equal(channelFor({}, {brain:{state:'listening'}}), 'none');
  const visible = {
    avatar:{sessionid:'s1', desired:'connected', conn:'connected', speaking:false},
    program:{scene:'avatar_live'}, graphic:{program:null}
  };
  assert.equal(channelFor(visible, {brain:{state:'idle'}}), 'say_text');
  assert.equal(channelFor({...visible, program:{scene:'lower_third'}}, {}), 'say_text');
  assert.equal(channelFor({...visible, program:{scene:'holding'}}, {}), 'none');
  assert.equal(channelFor({...visible, graphic:{program:{layout:'full'}}}, {}), 'none');
  assert.equal(channelFor({...visible, avatar:{sessionid:null, desired:'connected'}}, {}), 'none');
  assert.equal(channelFor({...visible, avatar:{sessionid:'s1', desired:'disconnected'}}, {}), 'none');
  // Connection and scene are both required: desired/sessionid alone is not a visible avatar.
  assert.equal(channelFor({...visible, avatar:{sessionid:'s1', desired:'connected'}}, {}), 'none');
  assert.equal(channelFor({...visible, avatar:{sessionid:'s1', desired:'connected', conn:'connecting'}}, {}), 'none');
  assert.equal(channelFor({...visible, avatar:{sessionid:'s1', desired:'connected', conn:'idle'}}, {}), 'none');
  assert.equal(channelFor({...visible, program:{scene:''}}, {}), 'none');
  assert.equal(channelFor({...visible, program:{}}, {}), 'none');
});

test('waitIdle waits for any previous line to stop before a new cue is sent', async () => {
  const read = reader([true, true, false]);
  assert.equal(await waitIdle(read, null, {intervalMs:5, timeoutMs:200}), true);
});

test('waitSpeaking resolves only after seeing the same line start and stop', async () => {
  const read = reader([true, true, false]);
  assert.equal(await waitSpeaking(read, null, {intervalMs:5}), true);
});

test('waitSpeaking fails when the line never starts, instead of inventing completion', async () => {
  const read = reader([false]);
  await assert.rejects(
    waitSpeaking(read, null, {intervalMs:5, startTimeoutMs:20}),
    /等待播报回执超时/
  );
});

test('waitSpeaking stops on abort', async () => {
  const ctl = new AbortController();
  const read = reader([false]);
  const pending = waitSpeaking(read, ctl.signal, {intervalMs:5, startTimeoutMs:5000});
  await sleep(10);
  ctl.abort();
  await assert.rejects(pending, /正式主持已停止/);
});

test('waitUntil times out and aborts the fetch signal while a read is pending', async () => {
  let readSignal = null;
  const read = signal => { readSignal = signal; return new Promise(() => {}); };
  const started = Date.now();
  const timedOut = waitSpeaking(read, null, {intervalMs:5, startTimeoutMs:40});
  const outcome = await Promise.race([
    timedOut.then(() => 'resolved', error => 'rejected:' + error.message),
    sleep(500).then(() => 'hung')
  ]);
  assert.match(outcome, /等待播报回执超时/, 'pending read blocked timeout');
  assert.ok(Date.now() - started < 400);
  assert.ok(readSignal, 'read did not receive an abort signal');
  assert.equal(readSignal.aborted, true, 'pending read was not aborted after timeout');
});

test('waitUntil abort interrupts a pending read through its signal', async () => {
  let readSignal = null;
  const ctl = new AbortController();
  const read = signal => { readSignal = signal; return new Promise(() => {}); };
  const pending = waitIdle(read, ctl.signal, {intervalMs:5, timeoutMs:5000});
  await sleep(10);
  ctl.abort();
  const outcome = await Promise.race([
    pending.then(() => 'resolved', error => 'rejected:' + error.message),
    sleep(300).then(() => 'hung')
  ]);
  assert.match(outcome, /正式主持已停止/);
  assert.ok(readSignal, 'read did not receive an abort signal');
  assert.equal(readSignal.aborted, true, 'pending read was not aborted on cancel');
});
