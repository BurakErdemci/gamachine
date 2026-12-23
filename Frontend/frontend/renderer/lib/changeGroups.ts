import type { ChangedFile } from '../components/home/Workspace';
import { slash } from './chatWork';

/**
 * Git's list as somebody reads it. Unity writes a `.meta` beside every file, and one updated package brings
 * hundreds of rows: five hundred of them stood between the panel's head and the project tree.
 */
export interface ChangeGroup { dir: string; files: ChangedFile[] }

/** Without the `.meta` files whose own file or folder is in the list; a `.meta` that changed alone stays. */
export function withoutTwins(files: readonly ChangedFile[]): ChangedFile[] {
  const here = new Set<string>();
  for (const f of files) {
    const p = slash(f.rel).toLowerCase();
    here.add(p);
    for (let cut = p.lastIndexOf('/'); cut > 0; cut = p.lastIndexOf('/', cut - 1)) {
      const dir = p.slice(0, cut);
      if (here.has(dir)) break;
      here.add(dir);
    }
  }
  return files.filter(f => { const p = slash(f.rel).toLowerCase(); return !p.endsWith('.meta') || !here.has(p.slice(0, -5)); });
}

/** Up to here every file is a row of its own. */
export const FLAT_MOST = 6;

const rank = (dir: string) => (/^assets(\/|$)/i.test(dir) ? 0 : /^(packages|projectsettings|usersettings|library)(\/|$)/i.test(dir) ? 2 : 1);
/** By the first two folders of the path: the game's own first, packages and settings last. */
export function changeGroups(files: readonly ChangedFile[]): ChangeGroup[] {
  const by = new Map<string, ChangedFile[]>();
  for (const f of files) {
    const dir = slash(f.rel).split('/').slice(0, -1).slice(0, 2).join('/');
    const list = by.get(dir);
    if (list) list.push(f); else by.set(dir, [f]);
  }
  return [...by].map(([dir, list]) => ({ dir, files: list })).sort((a, b) => rank(a.dir) - rank(b.dir) || a.dir.localeCompare(b.dir));
}
