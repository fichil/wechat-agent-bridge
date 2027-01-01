export type Edit = { start: number; end: number; lines: string[] };

// Unique unchanged lines anchor edits. Ambiguous blocks remain one edit.
export function edits(base: string, next: string): Edit[] {
  if (base === next) return [];
  const a = base.split("\n"),
    b = next.split("\n");
  const positions = (lines: string[]) => {
    const map = new Map<string, number>();
    lines.forEach((s, i) => {
      if (s.trim()) map.set(s, map.has(s) ? -1 : i);
    });
    return map;
  };
  const left = positions(a),
    right = positions(b);
  let i = 0,
    j = 0;
  const result: Edit[] = [];
  function gap(end: number, until: number) {
    while (i < end && j < until && a[i] === b[j]) {
      i++;
      j++;
    }
    while (i < end && j < until && a[end - 1] === b[until - 1]) {
      end--;
      until--;
    }
    if (i < end || j < until)
      result.push({ start: i, end, lines: b.slice(j, until) });
  }
  for (const [line, x] of left) {
    const y = right.get(line);
    if (x < 0 || y === undefined || y < j) continue;
    gap(x, y);
    i = x + 1;
    j = y + 1;
  }
  gap(a.length, b.length);
  return result;
}
export function mergeMemory(
  base: string,
  local: string,
  latest: string,
): string | null {
  if (local === base || local === latest) return latest;
  if (latest === base) return local;
  if (!local || !latest || !base) return null;
  const lines = base.split("\n");
  const changes = [...edits(base, local), ...edits(base, latest)].sort(
    (a, b) => a.start - b.start || a.end - b.end,
  );
  let last: Edit | undefined,
    cursor = 0;
  const out: string[] = [];
  for (const item of changes) {
    if (
      last &&
      item.start === last.start &&
      item.end === last.end &&
      JSON.stringify(item.lines) === JSON.stringify(last.lines)
    )
      continue;
    if (item.start < cursor || last?.start === item.start) return null;
    for (let i = cursor; i < item.start; i++) out.push(lines[i]!);
    for (const line of item.lines) out.push(line);
    cursor = item.end;
    last = item;
  }
  return out.concat(lines.slice(cursor)).join("\n");
}

export const draftPrefix = "bridge.text-draft.";
export function clearTextDrafts() {
  try {
    for (const k of Object.keys(sessionStorage))
      if (k.startsWith(draftPrefix)) sessionStorage.removeItem(k);
  } catch {
    /* Storage may be disabled. */
  }
}
