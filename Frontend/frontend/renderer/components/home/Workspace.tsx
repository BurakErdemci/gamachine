import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { WS_TABS, WS_WIDTHS, type WsTab, type WsWidth } from '../../lib/workspacePanel';
import { lineDelta, type PendingChange } from '../../lib/pendingChange';
import { CheckIcon } from './ApprovalCard';
import { FT_ICON, fileGlyph } from './FileTree';
import { withoutTwins } from '../../lib/changeGroups';
import { fileKey, sizeOf } from '../../lib/chatWork';
import type { Desk } from '../../hooks/home/useDesk';
import { DeskFiles, DeskNews, GitChanges } from './Desk';
import { FoldLabel, useFold } from './Fold';
import { StillRobot } from '../robot/Robot';
import { stripBidi } from '../../lib/modelText';
import type { Review } from '../../hooks/home/useReview';

/** Mockup line icons (maket index.html symbols), drawn in the current ink. */
const Ic = ({ children, className = 'ic' }: { children: React.ReactNode; className?: string }) => (
  <svg className={className} viewBox="0 0 20 20" aria-hidden="true">{children}</svg>
);
const WIDTH_ICON: Record<WsWidth, React.ReactNode> = {
  dar: <><rect x="2.5" y="4" width="15" height="12" rx="1" /><path d="M13.5 4v12" /></>,
  yarim: <><rect x="2.5" y="4" width="15" height="12" rx="1" /><path d="M10 4v12" /></>,
  odak: <><rect x="2.5" y="4" width="15" height="12" rx="1" /><path d="M6.5 4v12" /></>,
};
const X_ICON = <path d="M5.5 5.5l9 9M14.5 5.5l-9 9" />;

const TAB_KEY: Record<WsTab, TKey> = { sahne: 'ws.tabInspector', dosyalar: 'ws.tabFiles', kod: 'ws.tabCode', onizleme: 'ws.tabPreview', canli: 'ws.tabLive', yardimci: 'ws.tabHelper' };
// Guide anchors on the panes (lib/guide/anchors.ts). The file tree is anchored here, not in
// FileTree, because the sidebar's Files tab draws the same tree and the guide means this one.
const PANE_ANCHOR: Record<WsTab, string | undefined> = { sahne: undefined, dosyalar: 'file-tree', kod: 'ws-code', onizleme: 'ws-preview', canli: undefined, yardimci: undefined };
const WIDTH_KEY: Record<WsWidth, TKey> = { dar: 'ws.widthNarrow', yarim: 'ws.widthHalf', odak: 'ws.widthFocus' };

interface WorkspaceProps<T extends WsTab> {
  editorOn?: boolean;
  open: boolean;
  // The tab set comes from `panes` alone (NoInfer), so a caller's narrower tab state still fits.
  tab: NoInfer<T>;
  onTab: (tab: NoInfer<T>) => void;
  width: WsWidth;
  onWidth: (width: WsWidth) => void;
  onClose: () => void;
  /** Every pane stays mounted: Monaco's buffer and undo, the 3D stage and the file tree
   *  survive a tab switch. Only the visible one is laid out (workspace.css `.ws-pane`). */
  panes: { [K in T]?: React.ReactNode };
  /** The terminal drawer under the panes. */
  drawer: React.ReactNode;
  /** A tab's own label instead of the fixed one (the helper tab carries the helper's name). */
  tabLabels?: { [K in T]?: React.ReactNode };
  /** A close control beside a tab (the helper tab); it closes that tab, never the panel. */
  tabClose?: { [K in T]?: { label: string; onClose: () => void } };
}

/**
 * The right panel (mockup `aside.workspace`, KARAKTER 13B): head with the three widths, the
 * tabs, one pane at a time, the terminal drawer at the foot. State lives in home.tsx
 * (useWorkspacePanel), so the chat can open things here.
 */
export function Workspace<T extends WsTab = WsTab>({ open, tab, onTab, width, onWidth, onClose, panes, drawer, editorOn = false, tabLabels, tabClose }: WorkspaceProps<T>) {
  const { t } = useLang();
  // A tab is drawn only when its pane is supplied: the Inspector and Canlı panes exist only
  // while the scene editor or a live feature is on.
  const tabs = WS_TABS.filter((id): id is T => id in panes);
  // #11 pane change: the newly shown pane rises in once (mockup `.ws-pane.is-entering`).
  const [entering, setEntering] = useState<T | null>(null);
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    setEntering(tab);
    const id = setTimeout(() => setEntering(null), 260);
    return () => clearTimeout(id);
  }, [tab]);

  // Arrow keys move between the tabs (the tablist pattern), as the mockup's tabs are buttons in a row.
  const onTabKey = (e: React.KeyboardEvent) => {
    const i = tabs.indexOf(tab);
    const next = e.key === 'ArrowRight' ? tabs[(i + 1) % tabs.length]
      : e.key === 'ArrowLeft' ? tabs[(i + tabs.length - 1) % tabs.length] : null;
    if (!next) return;
    e.preventDefault();
    onTab(next);
    requestAnimationFrame(() => document.getElementById(`ws-tab-${next}`)?.focus());
  };

  return (
    <aside
      className="workspace is-entering"
      aria-label={t('ws.title')}
      data-tab={tab}
      data-width={width}
      data-editor={editorOn ? 'on' : undefined}
      hidden={!open}
      data-testid="workspace"
      data-guide="workspace"
    >
      <div className="tex tex-panel" aria-hidden="true" />
      {/* One row: the tabs are what is read, the panel's own controls stand at its end. Where five tabs do not
          leave them room they take a line of their own above (panels.css). */}
      <header className="ws-head">
        <div className="ws-tabs" data-guide="ws-tabs" role="tablist" aria-label={t('ws.tabs')} onKeyDown={onTabKey}>
          {tabs.map(id => (
            <React.Fragment key={id}>
            <button
              id={`ws-tab-${id}`}
              type="button"
              role="tab"
              className="ws-tab"
              data-tab={id}
              aria-selected={tab === id}
              aria-controls={`ws-pane-${id}`}
              tabIndex={tab === id ? 0 : -1}
              onClick={() => onTab(id)}
            >
              {tabLabels?.[id] ?? t(TAB_KEY[id])}
              {id === 'kod' && <span className="ws-tab-mark" role="img" aria-label={t('ws.pendingMark')} />}
            </button>
            {tabClose?.[id] && (
              <button type="button" className="ws-tab-x" aria-label={tabClose[id]!.label} title={tabClose[id]!.label}
                onClick={tabClose[id]!.onClose}>
                <Ic>{X_ICON}</Ic>
              </button>
            )}
            </React.Fragment>
          ))}
        </div>
        <span className="ws-title">{t('ws.title')}</span>
        <div className="ws-widths" data-guide="ws-widths" role="group" aria-label={t('ws.widths')}>
          {WS_WIDTHS.map(w => (
            <button
              key={w}
              type="button"
              className="ws-w"
              data-width={w}
              aria-pressed={width === w}
              aria-label={t(WIDTH_KEY[w])}
              title={t(WIDTH_KEY[w])}
              onClick={() => onWidth(w)}
            >
              <Ic>{WIDTH_ICON[w]}</Ic>
            </button>
          ))}
        </div>
        <button type="button" className="icon-btn" aria-label={t('ws.close')} title={t('ws.close')} onClick={onClose}>
          <Ic>{X_ICON}</Ic>
        </button>
      </header>
      <div className="ws-body">
        {tabs.map(id => (
          <div
            key={id}
            id={`ws-pane-${id}`}
            className={`ws-pane${id === 'kod' ? ' ws-code' : ''}${id === 'onizleme' ? ' ws-preview' : ''}${entering === id ? ' is-entering' : ''}`}
            data-pane={id}
            data-guide={PANE_ANCHOR[id]}
            role="tabpanel"
            aria-labelledby={`ws-tab-${id}`}
          >
            {panes[id]}
          </div>
        ))}
      </div>
      {drawer}
    </aside>
  );
};

/** `dir/` and `name` of a path, relative to the workspace when it lies inside it. */
export const splitPath = (path: string, workspacePath: string | null) => {
  let p = path.replace(/\\/g, '/');
  const ws = workspacePath?.replace(/\\/g, '/').replace(/\/+$/, '');
  if (ws && p.toLowerCase().startsWith(`${ws.toLowerCase()}/`)) p = p.slice(ws.length + 1);
  const cut = p.lastIndexOf('/');
  return { dir: cut >= 0 ? p.slice(0, cut + 1) : '', name: cut >= 0 ? p.slice(cut + 1) : p };
};

const KIND_KEY: Record<string, TKey> = { '.cs': 'ws.kindCsharp', '.unity': 'ws.kindScene', '.prefab': 'ws.kindPrefab' };
const extOf = (p: string) => { const m = /\.[^./\\]+$/.exec(p); return m ? m[0].toLowerCase() : ''; };

export interface WsDiff { name: string; path?: string; original: string; modified: string }

/** A hidden workspace also hides an expanded drawer; the menu must reveal both. */
export function toggleTerminalDrawer(
  workspaceOpen: boolean, drawerOpen: boolean,
  setWorkspaceOpen: (open: boolean) => void, setDrawerOpen: (open: boolean) => void,
) {
  if (!workspaceOpen) setWorkspaceOpen(true);
  setDrawerOpen(!workspaceOpen || !drawerOpen);
}

interface KodPaneProps {
  workspacePath: string | null;
  openedFilePath: string | null;
  isDirty: boolean;
  onSave: () => void;
  onCloseFile: () => void;
  diskChange?: { load: () => void; keep: () => void };
  /** The change on screen (the card's diff), or null. */
  diff: WsDiff | null;
  /** The card's handlers for that change, when a card is waiting on it. */
  change: PendingChange | null;
  /** The file editor. Always mounted, so its buffer, undo and cursor survive a diff review. */
  fileEditor: React.ReactNode;
  /** The diff editor for `diff`. */
  diffEditor: React.ReactNode;
  /** A line over the editor (the C# project hint), or null. */
  hint?: React.ReactNode;
  /** What stands here while nothing is open. */
  empty?: React.ReactNode;
  /** How the open file was before, and its place among this chat's files (useReview). */
  review?: Review;
  /** The editor of that change. */
  reviewEditor?: React.ReactNode;
  /** Back to where the files are listed. */
  onBack?: () => void;
}

/**
 * Kod (mockup `.ws-code`): file tabs, the crumb with the path, the editor; a pending change is a
 * second tab with the "waiting for your approval" strip over its diff. The strip's buttons call
 * the card's own handlers (lib/pendingChange.ts), so the card and the strip are one decision.
 */
export const KodPane: React.FC<KodPaneProps> = ({
  workspacePath, openedFilePath, isDirty, onSave, onCloseFile, diskChange, diff, change: waiting, fileEditor, diffEditor, hint, empty, review, reviewEditor, onBack,
}) => {
  const { t } = useLang();
  const [view, setView] = useState<'file' | 'diff'>(diff ? 'diff' : 'file');
  const diffId = diff ? `${diff.path ?? ''}|${diff.name}` : null;
  // A change that arrives is what the user is being asked about: show it. When it is decided the
  // open file comes back.
  useEffect(() => { setView(diffId ? 'diff' : 'file'); }, [diffId]);

  const file = openedFilePath ? splitPath(openedFilePath, workspacePath) : null;
  const shown = view === 'diff' && diff ? 'diff' : file ? 'file' : diff ? 'diff' : 'none';
  const dPath = diff ? splitPath(diff.path || diff.name, workspacePath) : null;
  const original = diff?.original;
  const modified = diff?.modified;
  const delta = useMemo(() => original === undefined || modified === undefined ? null : lineDelta(original, modified), [original, modified]);
  const fresh = !!diff && !diff.original;

  // A file that did not exist has nothing to compare with: its text is the change.
  const change = review?.change ?? null;
  const reviewing = shown === 'file' && !!review?.on && !!change && change.source !== 'new';
  const about = shown === 'diff' && dPath ? dPath : file;
  const before = change?.before;
  const after = change?.after;
  const showChangeSize = reviewing || change?.source === 'new';
  const reviewSize = useMemo(() => showChangeSize && before !== undefined && after !== undefined ? sizeOf(before, after) : null, [showChangeSize, before, after]);
  const size = shown === 'diff' ? delta : reviewSize ?? review?.file?.size ?? null;
  const by = shown === 'file' ? review?.file?.by : undefined;

  return (
    <>
      {about && (
        <div className="ed-head" data-guide="ws-code-tabs">
          {onBack && (
            <button type="button" className="ed-btn" aria-label={t('review.back')} title={t('review.back')} onClick={onBack}>
              <Ic><path d="M12 5l-5 5 5 5" /></Ic>
            </button>
          )}
          {/* A change that waits beside an open file: the two are tabs, as ever. */}
          {file && diff && dPath ? (
            <div className="ed-tabs" role="tablist" aria-label={t('ws.openFiles')}>
              <button type="button" role="tab" className="ed-tab" aria-selected={shown === 'file'} data-file="file" onClick={() => setView('file')}>
                <span>{file.name}</span>{isDirty && <span className="ed-dirty" role="img" aria-label={t('ws.unsaved')} />}
              </button>
              <button type="button" role="tab" className="ed-tab" aria-selected={shown === 'diff'} data-file="diff" onClick={() => setView('diff')}>
                <span>{dPath.name}</span><span className="ws-tab-mark" aria-hidden="true" />
              </button>
            </div>
          ) : (
            <div className="ed-id" title={shown === 'file' ? openedFilePath ?? undefined : diff?.path}>
              <span className="ed-name"><span>{about.name}</span>{shown === 'file' && isDirty && <span className="ed-dirty" role="img" aria-label={t('ws.unsaved')} />}</span>
              <span className="ed-sub">
                {size && (size.add > 0 || size.del > 0) && (
                  <span className="diff">{size.add > 0 && <span className="add">+{size.add}</span>}{size.del > 0 && <span className="del">−{size.del}</span>}</span>
                )}
                {shown === 'diff' && <span className="ed-kind">{t(fresh ? 'ws.kindNew' : 'ws.kindChange')}</span>}
                {shown === 'file' && change && (reviewing || change.source === 'new') && <span className="ed-kind">{t(`review.${change.source}`)}</span>}
                {shown === 'file' && !change && KIND_KEY[extOf(about.name)] && <span className="ed-kind">{t(KIND_KEY[extOf(about.name)])}</span>}
                {by && <span className="ed-by"><StillRobot cast={by.cast} />{stripBidi(by.name)}</span>}
                <span className="ed-dir"><bdi>{about.dir.replace(/\/$/, '') || workspacePath?.split(/[\\/]/).filter(Boolean).pop()}</bdi></span>
              </span>
            </div>
          )}
          <span className="ed-acts">
            {shown === 'file' && review && change && change.source !== 'new' && (
              <button type="button" className="ed-btn ed-toggle" aria-pressed={reviewing} title={t('review.toggle')} onClick={() => review.setOn(!review.on)}>{t('review.change')}</button>
            )}
            {shown === 'file' && !reviewing && (
              <button type="button" className="ed-btn ed-save" onClick={onSave} disabled={!isDirty} title={t('ws.save')} aria-label={t('ws.save')}>
                <Ic className="ic"><path d="M4 3.5h9.5l2.5 2.5v10.5H4z" /><path d="M7 3.5v4h6v-4M7 16.5v-5h6v5" /></Ic><span>{t('ws.save')}</span>
              </button>
            )}
            {shown === 'file' && review && review.at > 0 && review.of > 1 && (
              <span className="ed-step" role="group" aria-label={t('review.among')}>
                <button type="button" className="ed-btn" aria-label={t('review.prev')} title={t('review.prev')} onClick={() => review.step(-1)}><Ic><path d="M12 6l-4 4 4 4" /></Ic></button>
                <span className="num">{review.at}/{review.of}</span>
                <button type="button" className="ed-btn" aria-label={t('review.next')} title={t('review.next')} onClick={() => review.step(1)}><Ic><path d="M8 6l4 4-4 4" /></Ic></button>
              </span>
            )}
            {file && (
              <button type="button" className="ed-btn ed-tab-x" aria-label={t('ws.closeFile', { ad: file.name })} title={t('ws.closeFile', { ad: file.name })} onClick={onCloseFile}><Ic>{X_ICON}</Ic></button>
            )}
          </span>
        </div>
      )}

      {shown === 'file' && diskChange && (
        <div className="ed-head ed-disk">
          <span role="status">{t('file.diskChanged')}</span>
          <button type="button" className="ed-btn" onClick={diskChange.load}>{t('file.loadDisk')}</button>
          <button type="button" className="ed-btn" onClick={diskChange.keep}>{t('file.keepMine')}</button>
        </div>
      )}

      {/* The file editor: mounted while a file is open, hidden behind the diff tab and behind its own change. */}
      <div className="ed-file" data-file="file" hidden={shown !== 'file' || reviewing} style={shown !== 'file' || reviewing ? { display: 'none' } : undefined}>
        {hint}
        <div className="ed-host">{fileEditor}</div>
      </div>
      {reviewing && <div className="ed-file" data-file="change" data-testid="kod-change"><div className="ed-host">{reviewEditor}</div></div>}

      {diff && dPath && delta && (
        <div
          className="ed-file ws-change"
          data-file="diff"
          data-state={waiting ? 'pending' : 'shown'}
          style={shown !== 'diff' ? { display: 'none' } : undefined}
        >
          {waiting && (
            <div className="ws-pending" role="group" aria-label={t('ws.pendingGroup')} data-testid="ws-pending">
              <span className="ws-pending-mark" aria-hidden="true" />
              <span className="ws-pending-text">
                <span className="ws-pending-k">{t('ws.pendingK')}</span>
                <span className="ws-pending-s">
                  {fresh
                    ? t('ws.pendingNew', { ad: dPath.name, ekle: delta.add })
                    : t('ws.pendingEdit', { ad: dPath.name, ekle: delta.add, sil: delta.del })}
                </span>
              </span>
              <span className="ws-pending-act">
                <button type="button" className="btn btn-primary" disabled={waiting.busy} onClick={waiting.accept}>
                  <CheckIcon /><span>{t('ws.accept')}</span>
                </button>
                <button type="button" className="btn btn-ghost" disabled={waiting.busy} onClick={waiting.reject}>
                  {t('ws.reject')}
                </button>
              </span>
            </div>
          )}
          <div className="ed-host">{diffEditor}</div>
        </div>
      )}

      {shown === 'none' && (
        empty ?? <div className="ws-empty"><p>{t('ws.codeEmpty')}</p></div>
      )}
    </>
  );
};

interface PreviewPaneProps {
  file: { path: string; name: string } | null;
  kind: 'image' | 'model' | null;
  onClose: () => void;
  /** The viewer for `file` (the lazily loaded image or 3D panel). */
  viewer: React.ReactNode;
  /** What stands here while nothing is open. */
  empty?: React.ReactNode;
  workspacePath?: string | null;
  /** Back to where the files are listed. */
  onBack?: () => void;
}

/** Önizleme (mockup `.ws-preview`): what kind of preview, then the app's real viewer. */
export const PreviewPane: React.FC<PreviewPaneProps> = ({ file, kind, onClose, viewer, empty, workspacePath = null, onBack }) => {
  const { t } = useLang();
  if (!file || !kind) return empty ? <>{empty}</> : <div className="ws-empty"><p>{t('ws.previewEmpty')}</p></div>;
  return (
    <>
      {/* The same head as the Kod tab: what it is, where it lies, the way back and out. */}
      <div className="ed-head pv-head">
        {onBack && (
          <button type="button" className="ed-btn" aria-label={t('review.back')} title={t('review.back')} onClick={onBack}><Ic><path d="M12 5l-5 5 5 5" /></Ic></button>
        )}
        <div className="ed-id" title={file.path}>
          <span className="ed-name"><span>{file.name}</span></span>
          <span className="ed-sub">
            <span className="ed-kind">{t(kind === 'image' ? 'ws.previewImage' : 'ws.previewModel')}</span>
            <span className="ed-dir"><bdi>{splitPath(file.path, workspacePath).dir.replace(/\/$/, '')}</bdi></span>
          </span>
        </div>
        <button type="button" className="ed-btn" aria-label={t('ws.previewClose')} title={t('ws.previewClose')} onClick={onClose}><Ic>{X_ICON}</Ic></button>
      </div>
      {viewer}
    </>
  );
};

export interface ChangedFile { path: string; rel: string; status: string }

interface ChangedFilesProps {
  change: PendingChange | null;
  changed: ChangedFile[];
  /** Total before the list was capped. */
  changedTotal: number;
  seenHidden?: number;
  onAck?: () => void;
  onShowAll?: () => void;
  isRepo: boolean;
  workspacePath: string | null;
  onShowChange: () => void;
  onOpen: (path: string) => void;
  /** What this chat did (useDesk); its files stand first and are not said again below. */
  desk?: Desk;
  /** The chat on screen: another one lays its own table, nothing slides from one to the other. */
  chat?: number | null;
  /** Which files were looked at, and the way through them. */
  review?: Pick<Review, 'unseen' | 'look' | 'begin'>;
  openPath?: string | null;
}

export const ChangedFiles: React.FC<ChangedFilesProps> = ({ change, changed, changedTotal, seenHidden = 0, onAck, onShowAll, isRepo, workspacePath, onShowChange, onOpen, desk, chat, review, openPath }) => {
  const { t } = useLang();
  const [open, toggle] = useFold('changed', true);
  const mine = desk?.files.length ?? 0;
  const { others, fresh } = useMemo(() => {
    const here = new Set(desk?.files.map(f => fileKey(f.path)));
    return {
      others: withoutTwins(changed).filter(f => !here.has(fileKey(f.path))),
      fresh: new Set(changed.filter(f => f.status === 'untracked' || f.status === 'added').map(f => fileKey(f.path))),
    };
  }, [changed, desk]);
  const isNew = useCallback((path: string) => fresh.has(fileKey(path)), [fresh]);
  const here = mine + (change && !desk?.files.some(f => fileKey(f.path) === fileKey(change.path || change.name)) ? 1 : 0);
  const pending = change && (() => {
    const p = splitPath(change.path || change.name, workspacePath);
    const d = lineDelta(change.original, change.modified);
    return (
      <li key="pending">
        <button type="button" className="file-row" data-state="pending" onClick={onShowChange}>
          <Ic>{fileGlyph(extOf(p.name))}</Ic>
          <span className="file-text">
            <span className="file-name">{p.name}</span>
            <span className="file-dir">{p.dir || './'}</span>
          </span>
          <span className="diff">
            {d.add > 0 && <span className="add">+{d.add}</span>}
            {d.del > 0 && <span className="del">−{d.del}</span>}
          </span>
          <span className="tag tag-wait">{t('ws.statusWaiting')}</span>
        </button>
      </li>
    );
  })();
  // Two lists only when this chat has something of its own; otherwise it is the project's list, as ever.
  const list = here > 0;
  const rest = changedTotal > 0 || (isRepo && !list) || seenHidden > 0;
  return (
    <>
      {list && (
        <section className="ws-sec dk-here" data-guide="changed-files">
          <h3 className="ws-label">
            <span>{t('desk.here')}</span> <span className="ws-count">{here}</span>
            {review && mine > 1 && <button type="button" className="ws-ack" onClick={review.begin}>{t(review.unseen.size && review.unseen.size < mine ? 'review.rest' : 'review.all', { n: review.unseen.size })}</button>}
          </h3>
          <DeskNews key={chat ?? 0}>
            {desk ? <DeskFiles desk={desk} root={workspacePath} isNew={isNew} onOpen={review?.look ?? onOpen} before={pending} unseen={review?.unseen} openPath={openPath} /> : <ul className="files">{pending}</ul>}
          </DeskNews>
        </section>
      )}
      {(rest || !list) && (
        <section className="ws-sec dk-rest" data-guide={list ? undefined : 'changed-files'}>
          <h3 className="ws-label">
            {others.length > 0 ? <FoldLabel open={open} onToggle={toggle}>{t(list ? 'desk.other' : 'ws.changed')}</FoldLabel> : <span>{t(list ? 'desk.other' : 'ws.changed')}</span>}
            {' '}{isRepo && <span className="ws-count">{others.length}</span>}
            {changedTotal > 0 && onAck && (
              <button type="button" className="ws-ack" title={t('ws.ackTitle')} aria-label={t('ws.ackTitle')} onClick={onAck}>{t('ws.ack')}</button>
            )}
          </h3>
          {others.length > 0 ? open && <GitChanges files={others} onOpen={review?.look ?? onOpen} openPath={openPath} /> : seenHidden > 0 && !list ? (
            <p className="ws-note">
              <span>{t('ws.changedSeenNote', { sayi: seenHidden })}</span>{' '}
              <button type="button" className="ws-ack" onClick={onShowAll}>{t('ws.showAll')}</button>
            </p>
          ) : !(seenHidden > 0) && <p className="ws-note">{t(isRepo ? 'ws.changedEmpty' : 'ws.changedNoRepo')}</p>}
          {open && changedTotal > changed.length && (
            <p className="ws-note">{t('ws.changedMore', { sayi: changedTotal - changed.length })}</p>
          )}
          {(others.length > 0 ? open : list) && seenHidden > 0 && (
            <p className="ws-note">
              <span>{t('ws.changedSeenMore', { sayi: seenHidden })}</span>{' '}
              <button type="button" className="ws-ack" onClick={onShowAll}>{t('ws.showAll')}</button>
            </p>
          )}
        </section>
      )}
    </>
  );
};
