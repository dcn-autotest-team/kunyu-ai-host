// #353: menu base-path and internal-entry decisions, without a browser.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const nav = require('../web/assets/js/home-nav-links.js');

test('base path accepts a relay prefix and rejects anything that is not a site path', () => {
  for (const [value, expected] of [
    ['/kunyu', '/kunyu'], ['/kunyu/', '/kunyu'], [' /kunyu ', '/kunyu'],
    ['/a/b', '/a/b'], ['/', ''], ['', ''], [null, ''], ['kunyu', ''],
    ['//outside.invalid', ''], ['https://outside.invalid/kunyu', ''], ['/../x', ''],
    ['/kunyu?x=1', ''], ['/kunyu#x', ''],
  ]) {
    assert.equal(nav.basePath(value), expected, String(value));
  }
});

test('relative menu hrefs keep a configured prefix and stay untouched without one', () => {
  assert.equal(nav.resolveHref('./host.html', '/kunyu'), '/kunyu/host.html');
  assert.equal(nav.resolveHref('./event/preflight.html', '/kunyu'), '/kunyu/event/preflight.html');
  assert.equal(nav.resolveHref('./kickoff.html?edit=1', ''), './kickoff.html?edit=1');
  assert.equal(nav.resolveHref('./host.html', ''), './host.html');
  // Already absolute / external links are never silently retargeted.
  for (const href of ['/host.html', 'https://outside.invalid/host.html', '//outside.invalid/host.html',
                      '../host.html', 'host.html']) {
    assert.equal(nav.resolveHref(href, '/kunyu'), href, href);
  }
});

test('internal entries need an explicit signal', () => {
  assert.equal(nav.internalEnabled({search: '?internal=1'}), true);
  assert.equal(nav.internalEnabled({search: '?internal=true'}), true);
  assert.equal(nav.internalEnabled({search: '?internal=0', stored: true, tokens: ['t']}), false);
  assert.equal(nav.internalEnabled({stored: true}), true);
  assert.equal(nav.internalEnabled({tokens: ['token']}), true);
  assert.equal(nav.internalEnabled({tokens: ['  ', '', null, undefined]}), false);
  // Public visitor: only Basic Auth, no control token, no internal flag.
  assert.equal(nav.internalEnabled({search: '?utm=1'}), false);
});
