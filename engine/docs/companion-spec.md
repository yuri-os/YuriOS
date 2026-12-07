# The AI Companion Animation Specification in the engine

How each section of `AI_Companion_Animation_Specification.docx` is met. The code is `packages/adapters/companion/`, shown in the character studio ([characters.md](characters.md)). It was written for Yuri in the YuriCharacterGeneration project, where `viewer/test_companion.mjs` checks it against the specification in detail; that test's last report is `companion-validation.json` there. The engine's own test, `tests/integration/character-studio.test.ts`, checks that it runs on every model of the fixture.

| Section | In the engine | Where | Not met |
| --- | --- | --- | --- |
| 2. Architecture: generated body motion, face morphs, physics, a state and emotion layer | Body motion is procedural, not a learned model: a walk rig, layered additive motion, inverse-kinematics arms. Face morphs are driven one by one. Springs are the VRM's own. `Companion` is the state and emotion layer | `walk.js`, `companion.js`, `gestures.js`, `face.js` | A generative motion model. The procedural layers vary with seeded randomness instead |
| 3.1 Eyes, brows, mouth | Blinks every 3 to 6 s, faster while listening; gaze on the user with micro-saccades; emotional eye and brow shapes; upper face and mouth mixed separately | `face.js` | One raised brow needs brow morphs the VRoid set lacks |
| 3.2 Visemes | Seven shapes (A, E, I, O, U, closed lips, F/V), capped at 0.8 | `face.js` (`VISEMES`, `VISEME_CAP`) | |
| 4. Lip sync | Phoneme timing on the audio clock; a text-to-viseme stand-in; a spectrum classifier for speech that arrives as sound only; anticipation and coarticulation; interruption | `lipsync.js`, `Companion.speak`, `speakAudio`, `stopSpeaking` | Text timing uses English spelling rules. A speech engine's own visemes are more accurate and are accepted |
| 5.1 Speaking gestures | 26 arm and hand gestures, chosen by personality, timed to stressed syllables, kept clear of the body | `gestures.js` (`GESTURES`, `Arms`, `Envelope`) | |
| 5.2 Posture and stance | Stance by personality and emotion, weight shifts, breathing, sighs | `companion.js` | |
| 6. Behavioural states | Idle, listening, thinking, speaking, and reacting | `Companion.setState`, `activity` | |
| 7. Emotion, affection, personality | Eleven emotions as a weighted mix; affection 0 to 100 gating the intimate reactions, with milestones; four personalities | `EMOTIONS`, `PERSONALITIES`, `setAffection` | |
| 8. Reactive and contextual animation | Reactions (nod, laugh, blush, wave, wink, heart and others); music with three dance levels on the beat; a shared screen she looks and points at; the user's face position and expression | `REACTIONS`, `setContext`, `userExpression` | Music, face tracking and screen sharing are inputs a host supplies. The studio has switches for them |
| 9. Secondary motion and physics | Hair, bust, tail and ear springs, tunable per character; the tail's stiffness gradient and mood | `outfit.js` (`Wardrobe.setSpring`), `companion.js` (`TAIL_SPRING`) | Clothes are skinned shells with no cloth simulation |
| 10. Performance | Three quality levels; measured cost in the studio's Performance panel | `Performer.physicsEvery`, `Companion.quality` | Yuri measured 5.4 to 5.9 ms per 60 Hz step in Chrome against the 5 ms target, 2.3 ms in Node |
| 11. Quality criteria | No repeating idle in five minutes; all reactions report completion | `test_companion.mjs` in YuriCharacterGeneration | Whether it reads as alive is for a person to judge |
| 12. Integration with the AI | Inputs as commands, outputs as the posed model and `Companion.frame()`, completion as events | `CompanionCommand`, `CompanionEvent`, `CompanionRelay` | The AI, speech recognition and speech synthesis: a mock stands in |

## Custom motion on top

The specification says keyframe libraries alone are not enough. Custom animations ([characters.md](characters.md#custom-animations)) are therefore a layer over the generated motion, not a replacement: an additive animation keeps her breathing, blinking and looking at the user while it plays.

## What a general game needs that a companion does not

The companion layer poses the whole body itself, so it suits a stage with one character. An actor in a world scene is animated by `packages/adapters/character-vrm` from shared clips and the simulation's state. Bringing the two together, so that an actor in a world listens, gestures and reacts, is the next step and is not done; [known-limits.md](known-limits.md) records it.
