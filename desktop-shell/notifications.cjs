/* Her reach-out feed, read from the main process (SPEC §18.4).
 *
 * Kept out of main.js so it can be tested under plain node: which feed a room
 * listens on, how the pairing link is built, and how the server-sent stream is
 * cut into events. */

/** The notification feed for the room this shell floats.
 *
 * The same scoping rule web/shared/runtime.js applies: a page under
 * /characters/<id>/… talks to that character's runtime, and a bare page talks
 * to the primary. */
function feedFor(room) {
  const match = new URL(room).pathname.match(
    /^\/characters\/([^/]+)\/(?:sanctuary|text|live2d|mind)(?:\/|$)/);
  return match ? `/api/characters/${match[1]}/notifications` : '/api/notifications';
}

/** The pairing link (SPEC §11.1) that signs the window in and lands on `room`. */
function pairingURL(room, token) {
  const url = new URL(room);
  const next = `${url.pathname}${url.search}${url.hash}`;
  return `${url.origin}/auth?token=${encodeURIComponent(token)}` +
    `&next=${encodeURIComponent(next)}`;
}

const MAX_SSE_BUFFER_CHARS = 256 * 1024;

/** Cut a text/event-stream into the `data` of each event, chunk by chunk. */
class EventStreamParser {
  constructor() { this.buffer = ''; }

  /** Feed one decoded chunk; returns the data of every event it completed. */
  push(chunk) {
    let text = this.buffer + chunk;
    // A trailing CR may be the first half of a CRLF the next chunk finishes.
    const held = text.endsWith('\r') ? '\r' : '';
    if (held) text = text.slice(0, -1);
    this.buffer = text.replace(/\r\n?/g, '\n');
    const events = [];
    let end;
    while ((end = this.buffer.indexOf('\n\n')) !== -1) {
      const block = this.buffer.slice(0, end);
      this.buffer = this.buffer.slice(end + 2);
      const data = block.split('\n')
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(line.startsWith('data: ') ? 6 : 5));
      if (data.length) events.push(data.join('\n'));
    }
    if (this.buffer.length + held.length > MAX_SSE_BUFFER_CHARS) {
      // Drop oversized unterminated event frame rather than growing unboundedly (LOW-12).
      this.buffer = '';
      return events;
    }
    this.buffer += held;
    return events;
  }
}

module.exports = { EventStreamParser, feedFor, pairingURL };
