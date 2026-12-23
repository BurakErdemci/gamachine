import React, { useRef, useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { fileKey, inProject, slash, type WorkFile } from '../../lib/chatWork';
import { changeGroups, FLAT_MOST } from '../../lib/changeGroups';
import { NewsContext, useArrival, useNews } from '../../lib/arrival';
import type { Desk } from '../../hooks/home/useDesk';
import { StillRobot } from '../robot/Robot';
import { fileGlyph, FT_ICON } from './FileTree';
import { useLightbox, useShot, useShots } from './PlayPictures';
import type { ChangedFile } from './Workspace';

/**
 * The right panel starts from what the chat on screen has done: the game as it was seen last, then the files
 * it changed. The same rows are the way into an empty Kod tab, the same pictures fill an empty Önizleme.
 */

const Ic = ({ children, className = 'ic' }: { children: React.ReactNode; className?: string }) => (
  <svg className={className} viewBox="0 0 20 20" aria-hidden="true">{children}</svg>
);
const extOf = (name: string) => /\.[^./\\]+$/.exec(name)?.[0] ?? '';
/** The project-relative folder and the name, for a path of either kind. */
const parts = (path: string, root: string | null) => {
  const whole = slash(inProject(path, root) ?? path);
  const top = slash(root ?? '').replace(/\/+$/, '');
  const rel = top && fileKey(whole).startsWith(`${fileKey(top)}/`) ? whole.slice(top.length + 1) : whole;
  const cut = rel.lastIndexOf('/');
  return { name: rel.slice(cut + 1), dir: cut < 0 ? '' : rel.slice(0, cut) };
};

// ---- the last frame of the game ----

/** So many frames lie under the pointer; the older ones are in the large view. */
const REEL_MOST = 12;

/**
 * Still while the game is being played: the chat's own card moves then, and one moving picture is enough. Under
 * the pointer the picture becomes the whole test: left is its first frame, right its last.
 */
export const DeskShot: React.FC<{ shots: readonly string[]; visible: boolean; workspacePath: string | null; onAll: () => void }> = ({ shots, visible, workspacePath, onAll }) => {
  // Nothing is read while the panel is out of sight; what was read stays.
  const wanted = useRef<readonly string[]>([]);
  if (visible) wanted.current = shots;
  const { url } = useShot(wanted.current[wanted.current.length - 1], workspacePath);
  return url ? <Shot url={url} shots={wanted.current} workspacePath={workspacePath} onAll={onAll} /> : null;
};
const Shot: React.FC<{ url: string; shots: readonly string[]; workspacePath: string | null; onAll: () => void }> = ({ url, shots, workspacePath, onAll }) => {
  const { t } = useLang();
  const place = useArrival<HTMLDivElement>();
  const [show, dialog] = useLightbox(workspacePath);
  const reel = shots.slice(-REEL_MOST);
  const last = reel.length - 1;
  // The other frames are read when somebody first reaches for them.
  const [armed, arm] = useState(false);
  const [at, setAt] = useState<number | null>(null);
  const urls = useShots(armed ? reel.slice(0, last) : [], workspacePath);
  // On the way to a frame that is not read yet, or cannot be shown, the nearest later one stands in.
  let k = Math.min(at ?? last, last);
  while (k < last && !urls.get(reel[k])) k++;
  const src = k === last ? url : urls.get(reel[k])!;
  const move = (e: React.PointerEvent<HTMLElement>) => {
    if (!last || e.pointerType === 'touch') return;
    const box = e.currentTarget.getBoundingClientRect();
    setAt(Math.max(0, Math.min(last, Math.floor((e.clientX - box.left) / box.width * reel.length))));
  };
  const step = (e: React.KeyboardEvent) => {
    if (!last || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    e.preventDefault();
    arm(true);
    setAt(Math.max(0, Math.min(last, (at ?? last) + (e.key === 'ArrowLeft' ? -1 : 1))));
  };
  return (
    <div ref={place} className="dk-shot">
      <button type="button" className="dk-pic" aria-label={t('desk.shotOpen')} data-testid="desk-shot"
        onPointerEnter={() => arm(true)} onPointerMove={move} onPointerLeave={() => setAt(null)} onKeyDown={step} onBlur={() => setAt(null)}
        onClick={e => { e.currentTarget.focus(); show({ paths: [...shots], at: shots.length - reel.length + k, url: src }); }}>
        <img src={src} alt="" draggable={false} />
        {last > 0 && <span className="dk-ticks" aria-hidden="true">{reel.map((path, i) => <i key={path} data-on={i === k || undefined} />)}</span>}
      </button>
      <p className="dk-cap">
        <span aria-live={at === null ? undefined : 'polite'}>{at === null ? t('desk.shot') : t('desk.shotAt', { k: shots.length - reel.length + k + 1, n: shots.length })}</span>
        {last > 0 && <button type="button" className="dk-link" onClick={onAll}>{t('desk.shotsAll', { n: shots.length })}</button>}
      </p>
      {dialog}
    </div>
  );
};

/** Every frame of this chat, newest first: what an empty Önizleme tab shows. */
export const DeskShots: React.FC<{ shots: readonly string[]; visible: boolean; workspacePath: string | null }> = ({ shots, visible, workspacePath }) => {
  const { t } = useLang();
  const list = [...shots].reverse();
  const urls = useShots(list, workspacePath, { near: visible });
  const [show, dialog] = useLightbox(workspacePath);
  const drawn = list.filter(p => urls.get(p) !== null);
  return (
    <section className="dk-reel" aria-label={t('desk.shots')}>
      <h3 className="ws-label"><span>{t('desk.shots')}</span> <span className="ws-count">{drawn.length}</span></h3>
      <ol>
        {drawn.map((path, i) => {
          const url = urls.get(path);
          return (
            <li key={path}>
              <button type="button" className="dk-pic" aria-label={t('play.pictureOf', { k: i + 1, n: drawn.length })} disabled={!url}
                onClick={e => { e.currentTarget.focus(); show({ paths: drawn, at: i, url: url! }); }}>
                {url && <img src={url} alt="" draggable={false} />}
              </button>
            </li>
          );
        })}
      </ol>
      {dialog}
    </section>
  );
};

// ---- the files of this chat ----

const ROWS = 12;

const Size: React.FC<{ size?: WorkFile['size'] }> = ({ size }) => (!size || (!size.add && !size.del) ? null
  : <span className="diff">{size.add > 0 && <span className="add">+{size.add}</span>}{size.del > 0 && <span className="del">−{size.del}</span>}</span>);

// Memoised: the page is drawn many times a second while an answer streams, and none of these rows changes with it.
const DeskFile: React.FC<{ file: WorkFile; now: boolean; root: string | null; fresh: boolean; seen: boolean; open: boolean; onOpen: (path: string) => void }> = React.memo(function DeskFile({ file, now, root, fresh, seen, open, onOpen }) {
  const { t } = useLang();
  const row = useArrival<HTMLLIElement>();
  const { name, dir } = parts(file.path, root);
  const who = file.by ? t('desk.byHelper', { ad: stripBidi(file.by.name) }) : '';
  return (
    <li ref={row}>
      <button type="button" className="dk-row" data-now={now || undefined} data-seen={seen || undefined} aria-current={open ? 'true' : undefined} data-testid="desk-file"
        onClick={() => onOpen(file.path)} title={[dir ? `${dir}/${name}` : name, who].filter(Boolean).join('\n')}>
        {now ? <span className="dk-bars" aria-hidden="true"><i /><i /><i /></span> : <Ic>{fileGlyph(extOf(name))}</Ic>}
        <span className="dk-name">{stripBidi(name)}</span>
        <span className="dk-dir"><bdi>{stripBidi(dir)}</bdi></span>
        {file.by && <StillRobot cast={file.by.cast} />}
        {who && <span className="dk-sr">{who}</span>}
        {now ? <span className="dk-word" data-now="">{t('desk.now')}</span> : <>{fresh && <span className="dk-word">{t('desk.new')}</span>}<Size size={file.size} /></>}
      </button>
    </li>
  );
});

/** Newest first, so what is being written now is under the eye; a file written again keeps its place. */
export const DeskFiles: React.FC<{
  desk: Desk; root: string | null; isNew?: (path: string) => boolean; onOpen: (path: string) => void; before?: React.ReactNode;
  /** Changed since somebody looked at them: these names are bright. */
  unseen?: ReadonlySet<string>; openPath?: string | null;
}> = ({ desk, root, isNew, onOpen, before, unseen, openPath }) => {
  const { t } = useLang();
  const [all, setAll] = useState(false);
  const list = [...desk.files].reverse();
  const at = (f: WorkFile) => desk.now.has(fileKey(f.path));
  const current = openPath ? fileKey(openPath) : null;
  // The one being written and the open one are always among the rows.
  const rows = all || list.length <= ROWS + 2 ? list : list.filter((f, i) => i < ROWS || at(f) || fileKey(f.path) === current);
  return (
    <>
      <ul className="files dk-files">
        {before}
        {rows.map(f => (
          <DeskFile key={fileKey(f.path)} file={f} now={at(f)} root={root} fresh={!!f.fresh || !!isNew?.(f.path)} onOpen={onOpen}
            seen={!!unseen && !unseen.has(fileKey(f.path))} open={fileKey(f.path) === current} />
        ))}
      </ul>
      {list.length > ROWS + 2 && (
        <button type="button" className="dk-link dk-more" aria-expanded={all} onClick={() => setAll(v => !v)}>
          {all ? t('desk.less') : t('desk.more', { n: list.length - rows.length })}
        </button>
      )}
    </>
  );
};

/** Arrivals move only what is news: a chat that is opened shows its table laid. Keyed by the chat. */
export const DeskNews: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const news = useNews();
  return <NewsContext.Provider value={news}>{children}</NewsContext.Provider>;
};

// ---- what Git says about the rest ----

const WORD: Record<string, 'desk.new' | 'ws.statusDeleted' | undefined> = { untracked: 'desk.new', added: 'desk.new', deleted: 'ws.statusDeleted' };
const PAGE = 60;

const GitRow: React.FC<{ file: ChangedFile; from?: string; open: boolean; onOpen: (path: string) => void }> = ({ file, from = '', open, onOpen }) => {
  const { t } = useLang();
  const rel = slash(file.rel);
  const cut = rel.lastIndexOf('/');
  const name = rel.slice(cut + 1);
  const dir = (cut < 0 ? '' : rel.slice(0, cut)).slice(from.length).replace(/^\//, '');
  const word = WORD[file.status];
  const body = (
    <>
      <Ic>{fileGlyph(extOf(name))}</Ic>
      <span className="dk-name">{stripBidi(name)}</span>
      <span className="dk-dir"><bdi>{stripBidi(dir)}</bdi></span>
      {/* "Changed" is what this list is about; only the other two are said. */}
      {word && <span className="dk-word" data-status={file.status}>{t(word)}</span>}
    </>
  );
  return (
    <li>
      {/* A deleted file has nothing to open. */}
      {file.status === 'deleted' ? <div className="dk-row" data-gone="" title={stripBidi(rel)}>{body}</div>
        : <button type="button" className="dk-row" title={stripBidi(rel)} aria-current={open ? 'true' : undefined} onClick={() => onOpen(file.path)}>{body}</button>}
    </li>
  );
};

const Group: React.FC<{ dir: string; files: ChangedFile[]; current: string | null; onOpen: (path: string) => void }> = ({ dir, files, current, onOpen }) => {
  const { t } = useLang();
  const [open, setOpen] = useState(false);
  const [most, setMost] = useState(PAGE);
  return (
    <li>
      <button type="button" className="dk-group" aria-expanded={open} aria-label={t('desk.folder', { ad: stripBidi(dir) || './', n: files.length })} onClick={() => setOpen(v => !v)}>
        <Ic className="ic dk-chev">{FT_ICON.chev}</Ic>
        <span className="dk-dir"><bdi>{stripBidi(dir) || './'}</bdi></span>
        <span className="ws-count">{files.length}</span>
      </button>
      {open && (
        <ul className="files dk-in">
          {files.slice(0, most).map(f => <GitRow key={f.path} file={f} from={dir} open={fileKey(f.path) === current} onOpen={onOpen} />)}
          {files.length > most && <li><button type="button" className="dk-link dk-more" onClick={() => setMost(n => n + PAGE)}>{t('desk.more', { n: files.length - most })}</button></li>}
        </ul>
      )}
    </li>
  );
};

export const GitChanges: React.FC<{ files: ChangedFile[]; onOpen: (path: string) => void; openPath?: string | null }> = React.memo(function GitChanges({ files, onOpen, openPath }) {
  const current = openPath ? fileKey(openPath) : null;
  return (
    <ul className="files dk-git">
      {files.length <= FLAT_MOST ? files.map(f => <GitRow key={f.path} file={f} open={fileKey(f.path) === current} onOpen={onOpen} />)
        : changeGroups(files).map(g => <Group key={g.dir} dir={g.dir} files={g.files} current={current} onOpen={onOpen} />)}
    </ul>
  );
});

/** An empty Kod or Önizleme tab: one sentence, and the nearest thing to open. */
export const DeskEmpty: React.FC<{ text: string; label?: string; action: string; onAction: () => void; children?: React.ReactNode }> = ({ text, label, action, onAction, children }) => (
  <div className={`dk-empty${children ? ' has-rows' : ''}`}>
    <p>{text}</p>
    {children && label && <h3 className="ws-label"><span>{label}</span></h3>}
    {children}
    <button type="button" className="dk-link" onClick={onAction}>{action}</button>
  </div>
);
