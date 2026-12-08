/* How many pixels her body is worth (SPEC §6.2) — one decision, made once at
 * boot, read by VrmStage. Nothing else is allowed to sniff the device on its own;
 * it asks here.
 *
 * Cost is a first-class constraint: the GPU drawing her is usually also holding
 * her model (SPEC §3), and on a phone it is also holding the browser's
 * compositor and an audio graph, on a battery. The tiers were written for the
 * procedural room that is now retired (her room is her World, SPEC §40.7); what
 * is left of them is resolution:
 *
 *   full   a desktop GPU
 *   low    a narrow window or a large touch display
 *   phone  a handset: fewer pixels still
 *
 * `?fx=full|low|phone` forces a tier — the escape hatch in both directions, and
 * the only way to see the phone tier from a desk. Everything else is measured,
 * and measurement is never the last word: whatever tier is chosen, VrmStage
 * watches the frame clock and moves the render scale between `minScale` and
 * `maxScale` around it, because "a phone" spans an order of magnitude and a
 * table of constants cannot tell which one this is.
 */

const TIERS = {
  full: {
    pixelRatio: 1.5,          // cap on devicePixelRatio
    pixelBudget: Infinity,    // …and on the drawn pixels, whatever the ratio
    minScale: 0.7,            // how far the adaptive scaler may fall below that
    maxScale: 1,              // …and above it, on a device with frames to spare
  },
  low: {
    pixelRatio: 1.25,
    pixelBudget: 2.4e6,
    minScale: 0.65,
    maxScale: 1.15,
  },
  phone: {
    pixelRatio: 1,
    pixelBudget: 1.1e6,
    minScale: 0.55,
    maxScale: 1.35,           // a flagship handset can hold more than the cap
  },
};

/** A coarse pointer on a small screen is a handset. `screen`, not `innerWidth`:
 *  the window is what changes when a mobile address bar slides away, and a phone
 *  in landscape is still a phone. A thin core count is the other tell — coarse
 *  pointers also arrive on kiosk panels and TVs, which render like handsets. */
function detect() {
  // Desktop-pet mode (SPEC §6.5) is her body in a small frameless window, so the
  // narrow-window rule below, which is a statement about a browser tab, has
  // nothing to say about it.
  if (new URLSearchParams(location.search).has('desktop')) return 'full';
  const coarse = matchMedia('(pointer: coarse)').matches;
  const short = Math.min(screen.width, screen.height);
  const thin = (navigator.hardwareConcurrency || 8) <= 6;
  if (coarse && (short <= 900 || thin)) return 'phone';
  if (coarse || innerWidth < 900) return 'low';
  return 'full';
}

function resolve() {
  const fx = new URLSearchParams(location.search).get('fx');
  const name = TIERS[fx] ? fx : detect();
  return Object.freeze({ tier: name, ...TIERS[name] });
}

export const QUALITY = resolve();
