/**
 * Which card games can render the polished SharedGames table, and which
 * look the player picked. Classic (the ZenithGrid-drawn UI) is always the
 * default; the polished view is opt-in per game and remembered.
 *
 * gameId is the SharedGames engine id (HOST_CONTRACT §7), NOT the route
 * slug — hosts map their own slugs here.
 */

export type TableChoice = 'classic' | 'polished';

export interface PolishedTableEntry {
  /** Stable SharedGames engine gameId passed to mountGame. */
  gameId: string;
}

/** Route slug -> polished entry. Only games with a mounted view land here. */
export const POLISHED_TABLES: Record<string, PolishedTableEntry> = {
  war: { gameId: 'war' },
};

const STORAGE_PREFIX = 'zg-table-choice:';

function readChoice(slug: string): TableChoice | null {
  try {
    const raw = localStorage.getItem(STORAGE_PREFIX + slug);
    return raw === 'classic' || raw === 'polished' ? raw : null;
  } catch {
    return null;
  }
}

export function getTableChoice(slug: string): TableChoice {
  return readChoice(slug) ?? 'classic';
}

export function setTableChoice(slug: string, choice: TableChoice): void {
  try {
    localStorage.setItem(STORAGE_PREFIX + slug, choice);
  } catch {
    // Private mode etc. — choice simply does not persist.
  }
}

export function hasPolishedTable(slug: string): boolean {
  return slug in POLISHED_TABLES;
}
