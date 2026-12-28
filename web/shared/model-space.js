/* The server measures the model drive and includes the same reserve as the
 * transfer check. Round requirements up and available space down (decimal GB). */
const required = bytes => (Math.ceil(bytes / 1e7) / 100).toFixed(2);
export const interruptionNote = 'If you quit YuriOS during a download, it starts over next time.';

export function spaceNote(space, id) {
  const bytes = space?.required_bytes?.[id];
  if (!Number.isFinite(bytes)) return '';
  if (!bytes) return 'Already on this drive. No extra download space needed.';
  const free = space.free_bytes;
  const need = `${required(bytes)} GB needed including spare space`;
  if (!Number.isFinite(free)) return `${need}. Free space could not be checked.`;
  const available = (Math.floor(free / 1e7) / 100).toFixed(2);
  return `${need} · ${available} GB free`
    + (bytes > free ? `. Free up ${required(bytes - free)} GB, then choose again.` : '');
}
