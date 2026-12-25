/* Is this mic frame loud enough to be somebody talking? (SPEC §9.1)
 *
 * A fixed level cannot answer that. A microphone whose resting level sits above
 * it — a fan, a noisy USB mic, the browser's own automatic gain turning a quiet
 * room up — reads as one endless utterance: "listening" never ends, no endpoint
 * is ever sent, and the server drops the socket at its utterance ceiling with
 * nothing transcribed.
 *
 * So the bar follows the room. The floor is the quietest frame of the last few
 * seconds: speech dips between words well inside that window, steady noise never
 * does. The fixed level stays as the minimum, so a quiet room is gated exactly
 * as it was.
 */

export const SPEECH_RMS = 0.02;       // the bar in a quiet room, and never below it
export const OVER_FLOOR = 2;          // speech is at least this much over the noise
export const FLOOR_FRAMES = 94;       // ~3 s of 32 ms frames

/** Take out what sits below a voice before anything measures it: a cheap USB
 *  mic's constant offset, mains hum, desk rumble. An offset is silent to the ear
 *  and to a mic test, but it is most of the RMS — a floor of 0.5 puts the bar
 *  where no voice can reach it. Returns the end of the chain. */
export const RUMBLE_HZ = 100;
export function cutRumble(ctx, source) {
  // two second-order sections: a fourth-order Butterworth
  return [0.541, 1.307].reduce((from, q) => {
    const cut = ctx.createBiquadFilter();
    cut.type = 'highpass';
    cut.frequency.value = RUMBLE_HZ;
    // Web Audio reads a high-pass Q in decibels
    cut.Q.value = 20 * Math.log10(q);
    from.connect(cut);
    return cut;
  }, source);
}

export function createMicGate() {
  let recent = [];
  return {
    /** One frame's RMS in, "is this speech?" out. */
    isSpeech(rms) {
      recent.push(rms);
      if (recent.length > FLOOR_FRAMES) recent.shift();
      return rms >= Math.max(SPEECH_RMS, Math.min(...recent) * OVER_FLOOR);
    },
    reset() { recent = []; },
  };
}
