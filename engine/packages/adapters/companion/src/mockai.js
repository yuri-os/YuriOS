// A stand-in for the AI side (speech recognition, language model, TTS), so the body can be tried without one.
// It reads what the "user" typed with a few keyword rules, picks a canned reply with an emotion, and drives the
// Companion through the same calls a real stack would make: listening -> thinking -> speaking, reactions, affection.
// Replace this file, keep companion.js.
const pick = (rnd, list) => list[Math.floor(rnd() * list.length)];

const RULES = [
  { id: 'greeting', test: /\b(hi|hello|hey|good (morning|evening|afternoon)|yo)\b/i, emotion: { happy: 0.8 }, before: 'wave', affection: 2,
    replies: ['Hi there! I was hoping you would come by.', 'Hey, you! I missed you. How was your day?', 'Oh, hello! Perfect timing, I was getting bored.'] },
  { id: 'compliment', test: /\b(cute|pretty|beautiful|adorable|lovely|gorgeous|i (really )?(love|like) you|you('re| are) (the best|amazing|wonderful|sweet))\b/i, emotion: { shy: 0.6, affectionate: 0.5 }, before: 'blush', affection: 9,
    replies: ['Y-you really think so? That makes me so happy.', 'Stop it, you are making me blush... but say it again?', 'Ehehe. I like you too, you know.'] },
  { id: 'joke', test: /\b(joke|funny|lol|haha+|hehe+|lmao)\b/i, emotion: { happy: 0.9, playful: 0.4 }, before: 'laugh', affection: 3,
    replies: ['Ahaha! Okay, that one got me.', 'You are ridiculous. I love it.', 'Hehe, tell me another one!'] },
  { id: 'insult', test: /\b(stupid|ugly|hate you|shut up|boring|annoying|dumb|go away)\b/i, emotion: { angry: 0.5, sad: 0.4 }, before: 'pout', affection: -12,
    replies: ['Hmph. That was not very nice.', 'Fine. See if I purr for you today.', 'Ouch... did I do something wrong?'] },
  { id: 'comfort', test: /\b(sad|tired|lonely|bad day|upset|exhausted|stressed|depressed|crying)\b/i, emotion: { sad: 0.45, affectionate: 0.5 }, affection: 3,
    replies: ['Oh no... come here. Tell me everything, I am listening.', 'That sounds really hard. I am right here with you, okay?', 'You did your best today. Rest a little, I will keep you company.'] },
  { id: 'music', test: /\b(music|song|dance|dancing|playlist|beat)\b/i, emotion: { excited: 0.8 }, after: 'bounce', affection: 2, context: { music: true },
    replies: ['Ooh, music? Turn it up, I want to dance!', 'Yes! Put something on, my tail is already moving.'] },
  { id: 'surprise', test: /\b(guess what|wow|omg|no way|surprise|you won'?t believe)\b/i, emotion: { surprised: 0.8, curious: 0.4 }, before: 'surprised',
    replies: ['Wait, what? Tell me, tell me!', 'No way! Really?'] },
  { id: 'cat', test: /\b(cat|nya|meow|purr|paw|tail|ears)\b/i, emotion: { playful: 0.9 }, after: 'paw', affection: 2,
    replies: ['Nya! You noticed the ears, huh?', 'Careful, I bite. Just a little.'] },
  { id: 'bye', test: /\b(bye|goodbye|good night|see you|gotta go)\b/i, emotion: { affectionate: 0.5, sad: 0.2 }, after: 'wave',
    replies: ['Already? Okay... come back soon, promise?', 'Good night! Dream of something nice.'] },
  { id: 'thanks', test: /\b(thanks|thank you|thx)\b/i, emotion: { happy: 0.7 }, after: 'smile', affection: 2,
    replies: ['Anytime! That is what I am here for.', 'Hehe, you are welcome.'] },
  { id: 'question', test: /\?\s*$/, emotion: { curious: 0.6 }, think: 1.6,
    replies: ['Hmm, good question. I think it depends, but I would follow your gut on this one.', 'Let me think... I would say yes. Do you agree?', 'Ooh, I am not sure! What do you think?'] },
];
const FALLBACK = { id: 'chat', emotion: { happy: 0.4 }, replies: ['I see! Tell me more about that.', 'Mm-hm, and then what happened?', 'That is interesting. I like hearing how you think.', 'Really? I did not know that about you.'] };

/** One turn of the demonstration conversation: what the user "says" (or does), then Yuri answers through the rules. */
export const DEMO = [
  { user: 'Hello Yuri!' }, { user: 'You look really cute today.' }, { user: 'Want to hear a joke? Why did the cat sit on the computer? To keep an eye on the mouse!' },
  { user: 'What do you think I should have for dinner?' }, { do: 'screen', seconds: 7, say: 'Oh, what is this? Show me! That part right there looks important.' },
  { user: 'I had a pretty tired, stressful day.' }, { do: 'music', seconds: 9 }, { user: 'Guess what, I got the job!' }, { user: 'Thanks for listening. Good night!' },
];

export class MockBrain {
  /** say(text, emotion, after) must make her speak and return a promise that resolves when she is done (the host
   *  wires in the voice); setContext(flags) switches the mock music / shared screen on the host */
  /** @param {any} yuri
   *  @param {{ say?: any, setContext?: any, random?: any, log?: any }} [options] */
  constructor(yuri, { say, setContext = () => {}, random = Math.random, log = () => {} } = {}) {
    this.yuri = yuri; this.rnd = random; this.log = log;
    this.say = say || ((text, emotion, after) => yuri.speak({ text, emotion, after }));
    this.setContext = setContext;
    this.queue = []; this.time = 0; this.busy = false;
    this.typing = { last: -10, active: false };
    this.demo = { on: false, index: 0, wait: 0 };
  }
  _in(seconds, fn) { this.queue.push({ at: this.time + seconds, fn }); }
  /** the user is typing = the user is talking: she listens, and nods when they pause */
  userTyping() {
    if (this.busy && this.yuri.state !== 'speaking') return;                             // she is already working on an answer
    if (this.yuri.state === 'speaking') this.yuri.stopSpeaking('listening');            // talking over her interrupts her
    if (this.yuri.state !== 'listening') this.yuri.setState('listening');
    this.typing.last = this.time; this.typing.active = true;
  }
  /** the user finished a sentence */
  hear(text) {
    const y = this.yuri, rnd = this.rnd;
    const rule = RULES.find((r) => r.test.test(text)) || FALLBACK;
    this.typing.active = false; this.busy = true;
    if (y.state === 'speaking') y.stopSpeaking('listening');
    if (y.state !== 'listening') y.setState('listening');
    this.log('user', text);
    const reply = pick(rnd, rule.replies);
    let delay = 0.25;
    if (rule.before) { y.react(rule.before); delay += Math.min(1.6, 0.6 * (y.reaction ? y.reaction.def.dur : 1)); }
    if (rule.affection) this._in(delay * 0.5, () => { y.setAffection(y.affection + rule.affection, { celebrate: true }); this.log('affection', y.affection); });
    const think = rule.think ?? 0.6 + 0.7 * rnd();
    this._in(delay, () => y.setState('thinking'));
    this._in(delay + think, () => {
      this.log('yuri', reply);
      Promise.resolve(this.say(reply, rule.emotion, 'idle')).then((finished) => {
        this.busy = false;
        if (finished === false) return;                                              // interrupted
        if (rule.after) y.react(rule.after);
        if (rule.context) this.setContext(rule.context);
        this._in(4, () => { if (!this.busy && y.state === 'idle') y.setEmotion({ happy: 0.15 * (y.affection / 100) }); });
      });
    });
    return { rule: rule.id, reply };
  }
  startDemo(on = true) { this.demo.on = on; this.demo.wait = 0.5; if (!on) this.setContext({ music: false, screen: false }); }
  update(dt) {
    this.time += dt;
    for (let i = 0; i < this.queue.length; i++) if (this.queue[i].at <= this.time) { const q = this.queue.splice(i--, 1)[0]; q.fn(); }
    const y = this.yuri;
    if (this.typing.active) {
      const quiet = this.time - this.typing.last;
      if (quiet > 0.9 && !this.typing.nodded) { y.userPause(); this.typing.nodded = true; }
      if (quiet <= 0.9) this.typing.nodded = false;
      if (quiet > 6 && !this.busy) { this.typing.active = false; if (y.state === 'listening') y.setState('idle'); }
    }
    const D = this.demo;
    if (D.on && !this.busy && this.queue.length === 0 && y.state === 'idle' && !y.reaction) {
      D.wait -= dt;
      if (D.wait <= 0) {
        const step = DEMO[D.index++ % DEMO.length];
        if (step.user) { y.setState('listening'); this.busy = true; this.log('user', '…'); this._in(1.6, () => y.userPause()); this._in(2.6, () => { this.busy = false; this.hear(step.user); }); D.wait = 1.6; }
        else if (step.do) {
          this.setContext({ [step.do]: true }); this.log('context', step.do + ' on');
          if (step.say) this._in(1.2, () => { this.busy = true; Promise.resolve(this.say(step.say, { curious: 0.7 }, 'idle')).then(() => { this.busy = false; }); });
          this._in(step.seconds, () => { this.setContext({ [step.do]: false }); this.log('context', step.do + ' off'); });
          D.wait = step.seconds + 1.5;
        }
      }
    }
  }
}
