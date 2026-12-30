/* Reuse is a fraction of measured input tokens, including all tool passes.
 * Unknown and a measured cold start must stay distinct on every page. */
export function cacheRate(cache) {
  const input = cache?.input_tokens, reused = cache?.reused_tokens;
  if (!Number.isSafeInteger(input) || input <= 0 ||
      !Number.isSafeInteger(reused) || reused < 0 || reused > input) return null;
  return (100 * reused / input).toFixed(1) + "%";
}

export function cacheSummary(cache) {
  const rate = cacheRate(cache);
  if (!rate) return null;
  return `${rate} reused · ${cache.reused_tokens.toLocaleString()} of ${cache.input_tokens.toLocaleString()} input tokens`;
}
