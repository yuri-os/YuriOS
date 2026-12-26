/* Today's thinking, said the same way everywhere it is shown: the mind page's
 * overview and Cost, and the chat's inner-life panel. */
export const compact = (n) => new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(n || 0);

/** Today's thinking, as the figure to show for it (§17.3). Only a hosted model
 *  spends the daily cap, so the cap is shown once something has spent from it,
 *  or while nothing else could be meant by zero. "0 of 200,000" over a day of
 *  work on this machine reads as a day she did not think. */
export function thinking({ used = 0, local = 0, cap = 0, capped = true } = {}) {
  if (used > 0) {
    return { value: used, cap, note: local
      ? `Counted toward the daily limit, plus ${compact(local)} on this machine, which has none`
      : "Counted toward the daily limit" };
  }
  if (!capped) return { value: local, cap: 0, note: "On this machine, so there is no daily limit" };
  if (local > 0) {
    return { value: local, cap: 0, note: cap
      ? `On this machine, with no limit. None of today's ${compact(cap)} hosted tokens are used`
      : "On this machine, with no limit" };
  }
  return { value: 0, cap, note: "Counted toward the daily limit" };
}
