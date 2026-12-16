// Helpers shared by the template-batch components (kept apart so the
// component file exports only components — needed for fast refresh).

export function normalizeKey(name) {
  return (name || '').trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
}

export function prettyKey(key) {
  return (key || '').split('_').filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1)).join(' ');
}

/** [1,2,3,5] → "1–3, 5" */
export function pageRanges(pages) {
  const sorted = [...new Set(pages || [])].sort((a, b) => a - b);
  const parts = [];
  let start = null;
  let prev = null;
  for (const p of sorted) {
    if (start === null) { start = prev = p; continue; }
    if (p === prev + 1) { prev = p; continue; }
    parts.push(start === prev ? `${start}` : `${start}–${prev}`);
    start = prev = p;
  }
  if (start !== null) parts.push(start === prev ? `${start}` : `${start}–${prev}`);
  return parts.join(', ');
}

