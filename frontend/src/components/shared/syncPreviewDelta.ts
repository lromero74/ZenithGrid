/**
 * Shared drift-delta formatting + session cache for the linked-badge hover
 * previews. Badges adapt their own sync-preview entries into
 * {@link PreviewDeltaInput} and share this one formatter, so the
 * `field: ours → theirs` lines read the same for goals, schedules and bots.
 */

export interface PreviewFieldDiff {
  field: string
  source: unknown
  target: unknown
}

export interface PreviewDeltaInput {
  in_sync: boolean
  field_diffs: PreviewFieldDiff[]
  added: string[]
  removed: string[]
  changed: string[]
}

function fmtValue(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return value === '' ? '—' : value
  return String(value)
}

/**
 * `field: ours → theirs` lines plus added/removed/changed names.
 * Null when the entry is in sync or carries no visible diff.
 */
export function formatPreviewDelta(input: PreviewDeltaInput): string | null {
  if (input.in_sync) return null
  const lines = input.field_diffs.map(
    (d) => `${d.field}: ${fmtValue(d.source)} → ${fmtValue(d.target)}`,
  )
  for (const name of input.added) lines.push(`+ ${name} (added)`)
  for (const name of input.removed) lines.push(`- ${name} (removed)`)
  for (const change of input.changed) lines.push(`~ ${change}`)
  return lines.length > 0 ? lines.join('\n') : null
}

/**
 * Badge-hover rendering of one out-of-sync entry. Field diffs name BOTH
 * ends (`field — ours: x, theirs: y`, no arrow) so a bare `a → b` line can
 * never read as the direction of change; added/removed/changed lines match
 * the modal. Null when the entry is in sync or carries no visible diff.
 */
export function formatHoverDelta(
  input: PreviewDeltaInput,
  thisAccountName: string,
  siblingAccountName: string,
): string | null {
  if (input.in_sync) return null
  const lines = input.field_diffs.map(
    (d) =>
      `${d.field} — ${thisAccountName}: ${fmtValue(d.source)}, ` +
      `${siblingAccountName}: ${fmtValue(d.target)}`,
  )
  for (const name of input.added) lines.push(`+ ${name} (added)`)
  for (const name of input.removed) lines.push(`- ${name} (removed)`)
  for (const change of input.changed) lines.push(`~ ${change}`)
  return lines.length > 0 ? lines.join('\n') : null
}

/**
 * First out-of-sync sibling's hover delta, or null when all are clean.
 * siblingNameFor maps the preview key + entry to the sibling's label.
 */
export function firstOutOfSyncHoverDelta<T>(
  preview: Record<string, T> | null | undefined,
  toDelta: (entry: T) => PreviewDeltaInput,
  thisAccountName: string,
  siblingNameFor: (key: string, entry: T) => string,
): string | null {
  if (!preview) return null
  for (const [key, entry] of Object.entries(preview)) {
    const delta = toDelta(entry)
    if (!delta.in_sync) {
      return formatHoverDelta(delta, thisAccountName, siblingNameFor(key, entry))
    }
  }
  return null
}

// Structural entry shapes (badges pass their own api entry types — no imports).

export interface GoalPreviewEntryLike {
  in_sync: boolean
  field_diffs: PreviewFieldDiff[]
  added_items: { name?: string }[]
  removed_items: { name?: string }[]
  changed_items: { name: string; changed_fields: string[] }[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

export interface SchedulePreviewEntryLike {
  in_sync: boolean
  field_diffs: PreviewFieldDiff[]
  added_goal_links: string[]
  removed_goal_links: string[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

export interface BotPreviewEntryLike {
  in_sync: boolean
  field_diffs: PreviewFieldDiff[]
  added_pairs: string[]
  removed_pairs: string[]
  sibling_account_id?: number | null
  sibling_account_name?: string
}

const itemName = (item: { name?: string }, fallback: string): string =>
  item.name && item.name !== '' ? item.name : fallback

export function goalPreviewToDelta(entry: GoalPreviewEntryLike): PreviewDeltaInput {
  return {
    in_sync: entry.in_sync,
    field_diffs: entry.field_diffs,
    added: entry.added_items.map((item, i) => itemName(item, `item ${i + 1}`)),
    removed: entry.removed_items.map((item, i) => itemName(item, `item ${i + 1}`)),
    changed: entry.changed_items.map((c) => `${c.name}: ${c.changed_fields.join(', ')}`),
  }
}

export function schedulePreviewToDelta(
  entry: SchedulePreviewEntryLike,
): PreviewDeltaInput {
  return {
    in_sync: entry.in_sync,
    field_diffs: entry.field_diffs,
    added: [...entry.added_goal_links],
    removed: [...entry.removed_goal_links],
    changed: [],
  }
}

export function botPreviewToDelta(entry: BotPreviewEntryLike): PreviewDeltaInput {
  return {
    in_sync: entry.in_sync,
    field_diffs: entry.field_diffs,
    added: [...entry.added_pairs],
    removed: [...entry.removed_pairs],
    changed: [],
  }
}

// One hover fetch per item per page load; keyed `${kind}:${id}`.
const deltaCache = new Map<string, string>()

export function getCachedDelta(key: string): string | undefined {
  return deltaCache.get(key)
}

export function setCachedDelta(key: string, value: string): void {
  deltaCache.set(key, value)
}

/**
 * Drop cached hover deltas so the next badge hover refetches. Call after the
 * mutations that change drift state (manual sync, unlink). With no prefix the
 * whole cache is cleared; with one only matching keys (e.g. `'goal:'`) are.
 */
export function clearCachedDeltas(keyPrefix?: string): void {
  if (keyPrefix === undefined) {
    deltaCache.clear()
    return
  }
  for (const key of deltaCache.keys()) {
    if (key.startsWith(keyPrefix)) deltaCache.delete(key)
  }
}
