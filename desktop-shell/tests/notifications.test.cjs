const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventStreamParser, feedFor, pairingURL } = require('../notifications.cjs');

test('an attached character listens on her own feed, a bare room on the primary', () => {
  assert.equal(feedFor('http://127.0.0.1:8768/characters/mia/sanctuary/?desktop=1'),
    '/api/characters/mia/notifications');
  assert.equal(feedFor('http://127.0.0.1:8768/?desktop=1'), '/api/notifications');
  assert.equal(feedFor('http://127.0.0.1:8768/live2d/?character=mia&desktop=1'),
    '/api/notifications');
});

test('the pairing link carries the token and lands on the room', () => {
  const link = new URL(pairingURL(
    'http://172.20.2.4:8768/characters/mia/sanctuary/?desktop=1', 'a/b+c'));
  assert.equal(link.origin, 'http://172.20.2.4:8768');
  assert.equal(link.pathname, '/auth');
  assert.equal(link.searchParams.get('token'), 'a/b+c');
  assert.equal(link.searchParams.get('next'), '/characters/mia/sanctuary/?desktop=1');
});

test('the stream parser yields each event once it is complete, across chunks', () => {
  const parser = new EventStreamParser();
  assert.deepEqual(parser.push(': keep-alive\r\n\r\ndata: {"a"'), []);
  assert.deepEqual(parser.push(':1}\r'), []);
  assert.deepEqual(parser.push('\n\r\ndata: x\ndata: y\n\n'), ['{"a":1}', 'x\ny']);
  assert.deepEqual(parser.push('event: ping\n\n'), []);
});

test('the stream parser drops oversized unterminated buffers instead of growing without bound', () => {
  const parser = new EventStreamParser();
  const huge = 'data: ' + 'x'.repeat(300 * 1024);
  assert.deepEqual(parser.push(huge), []);
  assert.equal(parser.buffer, '');
  assert.deepEqual(parser.push('data: ok\n\n'), ['ok']);
});
