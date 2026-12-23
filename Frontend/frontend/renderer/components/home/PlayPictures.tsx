import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useDialogKeys } from '../../hooks/useDialogKeys';
import { useLang } from '../../lib/i18n';
import { useArrival, NewsContext } from '../../lib/arrival';
import { calm, glideHeight } from '../../lib/motion';
import { knownSize, readSize } from '../../lib/imageSize';
import { readPictureFile } from '../../lib/pictureReads';

/** One picture from disk through the guarded channel, decoded, as an address the page can draw; null when there is none to show. */
async function readPicture(path: string, workspacePath: string | null | undefined, ask: Parameters<typeof readPictureFile>[2]): Promise<string | null> {
  const bytes = workspacePath ? await readPictureFile(path, workspacePath, ask) : null;
  if (!bytes) return null;
  const url = URL.createObjectURL(new Blob([bytes], { type: /\.png$/i.test(path) ? 'image/png' : 'image/jpeg' }));
  await readSize(path, url);
  return url;
}

/** Addresses an open dialog shows: given back when it closes, whoever let go of them meanwhile. */
const held = new Map<string, boolean>();
const letGo = (url: string) => { if (held.has(url)) held.set(url, true); else URL.revokeObjectURL(url); };

/** How far from the view of its thread a picture may be before its bytes are given back. */
const KEPT_PX = 4000;

/** False while `ref` is far outside its thread's view: a long chat holds only the pictures around what is read. */
export function useNear(ref: React.RefObject<HTMLElement>): boolean {
  const [near, setNear] = useState(true);
  useEffect(() => {
    const thread = ref.current?.closest('.thread');
    if (!thread || typeof IntersectionObserver === 'undefined') return;
    const seen = new IntersectionObserver(entries => setNear(entries[entries.length - 1].isIntersecting), { root: thread, rootMargin: `${KEPT_PX}px 0px` });
    seen.observe(ref.current!);
    return () => seen.disconnect();
  }, [ref]);
  return near;
}

/**
 * The pictures of `paths`, read through the same guarded channel as the preview panel and decoded before
 * they are given out. A path is missing until it is read; null: it cannot be shown; '': it could be, but is
 * too far away to be kept (`near`), so its place stays and only its bytes are gone.
 */
export function useShots(paths: string[], workspacePath?: string | null, { first = false, near = true } = {}): ReadonlyMap<string, string | null> {
  const [shots, setShots] = useState<ReadonlyMap<string, string | null>>(() => new Map());
  // Each read has its own mark: one that was given up and asked for again must not come in twice.
  const asked = useRef(new Map<string, symbol>());
  const urls = useRef(new Map<string, string>());
  const folder = useRef(workspacePath);
  useEffect(() => () => { asked.current.clear(); urls.current.forEach(letGo); urls.current.clear(); }, []);
  const key = paths.join('\n');
  useEffect(() => {
    const drop = (path: string) => { asked.current.delete(path); const url = urls.current.get(path); if (url) letGo(url); urls.current.delete(path); };
    if (folder.current !== workspacePath) {
      folder.current = workspacePath;
      [...asked.current.keys()].forEach(drop);
    }
    // A long test makes hundreds of pictures: one that left the page is not kept in memory.
    const left = [...asked.current.keys()].filter(path => !paths.includes(path));
    left.forEach(drop);
    if (left.length) setShots(was => new Map([...was].filter(([path]) => !left.includes(path))));
    if (!near) {
      const far = [...urls.current.keys()];
      far.forEach(drop);
      // Reads still on their way are given up too: they would come in, stay, and keep the near ones waiting.
      [...asked.current.keys()].filter(path => !shots.has(path)).forEach(drop);
      if (far.length) setShots(was => new Map([...was].map(([path, url]) => [path, far.includes(path) ? '' : url])));
      return;
    }
    for (const path of paths) {
      if (asked.current.has(path)) continue;
      const mark = Symbol(path);
      asked.current.set(path, mark);
      void readPicture(path, workspacePath, { first, wanted: () => asked.current.get(path) === mark }).then(url => {
        if (asked.current.get(path) !== mark) { if (url) URL.revokeObjectURL(url); return; }
        if (url) urls.current.set(path, url);
        setShots(was => new Map(was).set(path, url));
      });
    }
  }, [key, workspacePath, near]); // eslint-disable-line react-hooks/exhaustive-deps
  return shots;
}

/** One picture. The last one stays until the next is ready, so it never blinks. */
export function useShot(path: string | undefined, workspacePath?: string | null, near = true) {
  const last = useRef<string>();
  const shots = useShots([...new Set([last.current, path])].filter((p): p is string => !!p), workspacePath, { first: true, near });
  const waiting = !!path && !shots.has(path);
  const url = (waiting ? last.current && shots.get(last.current) : path && shots.get(path)) ?? null;
  useEffect(() => { if (path && !waiting) last.current = path; }, [path, waiting]);
  return { url, waiting };
}

export interface OpenPicture { paths: string[]; at: number; url: string }
/** The large view, as it was when it was opened: the list it came from may move on or go away under it. */
export function useLightbox(workspacePath?: string | null) {
  const [open, setOpen] = useState<OpenPicture | null>(null);
  const opener = useRef<Element | null>(null);
  const show = useCallback((picture: OpenPicture) => {
    if (!picture.url) return;
    opener.current = document.activeElement;
    held.set(picture.url, false);
    setOpen(picture);
  }, []);
  const url = open?.url;
  useEffect(() => () => {
    if (url === undefined) return;
    if (held.get(url)) URL.revokeObjectURL(url);
    held.delete(url);
  }, [url]);
  const close = useCallback(() => { setOpen(null); (opener.current as HTMLElement | null)?.focus?.(); }, []);
  return [show, open && <PlaytestLightbox paths={open.paths} first={open.at} firstUrl={open.url} workspacePath={workspacePath} onClose={close} />] as const;
}

/** One picture on the page, all of them behind it. `at`: which one is on the page. `onShow`: whoever draws the large view, when this place may go while it is open. */
export function PlaytestGallery({ paths, firstUrl, workspacePath, at = 0, onShow }: { paths: string[]; firstUrl: string; workspacePath?: string | null; at?: number; onShow?: (picture: OpenPicture) => void }) {
  const { t } = useLang();
  const [show, dialog] = useLightbox(workspacePath);
  const label = t('play.pictureOf', { k: at + 1, n: paths.length });
  return (
    <>
      <button className="chat-zoom-image" type="button" aria-label={t('chat.image.enlarge', { name: label })}
        onClick={event => { event.currentTarget.focus(); (onShow ?? show)({ paths, at, url: firstUrl }); }}>
        {firstUrl && <img src={firstUrl} alt={label} />}
      </button>
      {dialog}
    </>
  );
}

export function PlaytestLightbox({ paths, first = 0, firstUrl, workspacePath, onClose }: {
  /** `firstUrl` is the loaded picture of `paths[first]`, where it opens. */
  paths: string[]; first?: number; firstUrl: string; workspacePath?: string | null; onClose: () => void;
}) {
  const { t } = useLang();
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  const [page, setPage] = useState(first);
  const total = paths.length;
  const index = Math.min(page, total - 1);
  const move = useCallback((by: number) => {
    setPage(current => Math.max(0, Math.min(total - 1, Math.min(current, total - 1) + by)));
  }, [total]);
  const navigate = useCallback((event: KeyboardEvent) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    move(event.key === 'ArrowLeft' ? -1 : 1);
  }, [move]);
  useDialogKeys(panel, close, onClose, navigate);
  const label = t('play.pictureOf', { k: index + 1, n: total });
  return createPortal(
    <div ref={panel} className="chat-img-lightbox play-lightbox" role="dialog" aria-modal="true" aria-label={t('play.pictures')}
      onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <button ref={close} className="chat-img-close" type="button" aria-label={t('chat.image.close')} onClick={onClose}>×</button>
      {index === first
        ? <img src={firstUrl} alt={label} />
        : <LightboxPicture key={paths[index]} path={paths[index]} workspacePath={workspacePath} label={label} />}
      <div className="play-lightbox-nav">
        <button type="button" className="chat-img-close" aria-label={t('play.previousPicture')} disabled={index === 0} onClick={() => move(-1)}>‹</button>
        <span className="num" aria-live="polite" aria-label={label}>{index + 1} / {total}</span>
        <button type="button" className="chat-img-close" aria-label={t('play.nextPicture')} disabled={index === total - 1} onClick={() => move(1)}>›</button>
      </div>
    </div>,
    document.body,
  );
}

function LightboxPicture({ path, workspacePath, label }: { path: string; workspacePath?: string | null; label: string }) {
  const { t } = useLang();
  const { url, waiting } = useShot(path, workspacePath);
  return url ? <img src={url} alt={label} /> : <p role="status">{t(waiting ? 'chat.image.loading' : 'chat.image.failed')}</p>;
}


/** The most pictures drawn small under the one on the stage. */
export const STRIP_MOST = 8;
/** Which of `paths` stand in the strip: while the game goes on the newest ones, afterwards evenly from the first to the last. */
export const stripOf = (paths: string[], going: boolean): string[] => {
  if (paths.length <= STRIP_MOST) return paths;
  if (going) return paths.slice(-STRIP_MOST);
  return Array.from({ length: STRIP_MOST }, (_, i) => paths[Math.round(i * (paths.length - 1) / (STRIP_MOST - 1))]);
};

export const FilmStrip: React.FC<{ paths: string[]; all: string[]; urls: ReadonlyMap<string, string | null>; on?: string; onPick: (path: string) => void }> = ({ paths, all, urls, on, onPick }) => {
  const { t } = useLang();
  return (
    <ol className="film" aria-label={t('play.pictures')} data-testid="film-strip">
      {paths.filter(path => urls.get(path) !== null).map(path => {
        const url = urls.get(path);
        return (
          <li key={path}>
            <button type="button" aria-pressed={path === on} aria-label={t('play.pictureOf', { k: all.indexOf(path) + 1, n: all.length })} onClick={() => onPick(path)}>
              {url && <img src={url} alt="" />}
            </button>
          </li>
        );
      })}
    </ol>
  );
};

/** The most pictures a look shows; the others are one click behind the last. */
const LOOKS_MOST = 4;
const EyeIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M2.5 10S5.2 5 10 5s7.5 5 7.5 5-2.7 5-7.5 5-7.5-5-7.5-5z" /><circle cx="10" cy="10" r="2.2" /></svg>;

/**
 * Pictures the agent opened to look at. The line is there at once; the pictures open under it when they are
 * in hand. One that is gone or refused leaves the line alone.
 */
export const Looks: React.FC<{ paths: string[]; line: React.ReactNode; workspacePath?: string | null }> = ({ paths, line, workspacePath }) => {
  const row = useArrival<HTMLDivElement>();
  const [ready, setReady] = useState(false);
  return (
    <div ref={row} className="looks" data-settling={ready ? undefined : ''} data-testid="looks">
      <p className="looks-line"><EyeIc /><span>{line}</span></p>
      <PictureRow paths={paths} workspacePath={workspacePath} onReady={setReady} />
    </div>
  );
};

/** Pictures side by side, opening in one step when they are in hand; nothing at all when none can be shown. */
export const PictureRow: React.FC<{ paths: string[]; workspacePath?: string | null; /** `drawn`: how many of them can be shown. */ onReady?: (ready: boolean, drawn: number) => void }> = ({ paths, workspacePath, onReady }) => {
  const { t } = useLang();
  const news = React.useContext(NewsContext);
  const shown = paths.slice(0, LOOKS_MOST);
  const host = useRef<HTMLSpanElement>(null);
  const urls = useShots(shown, workspacePath, { near: useNear(host) });
  const ready = shown.every(path => urls.has(path));
  const drawn = shown.filter(path => urls.get(path) != null);
  React.useLayoutEffect(() => { onReady?.(ready, drawn.length); }, [ready, drawn.length, onReady]);
  const [show, dialog] = useLightbox(workspacePath);
  const place = useRef<HTMLDivElement>(null);
  const tall = useRef(0);
  React.useLayoutEffect(() => {
    const el = place.current;
    const from = tall.current;
    tall.current = el?.offsetHeight ?? 0;
    if (!el || !news.current || calm()) return;
    glideHeight(el, from, tall.current);
    if (!from) el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
  }, [drawn.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const canOpen = paths.filter(path => urls.get(path) !== null);
  return (
    <>
      <span ref={host} aria-hidden="true" />
      {drawn.length > 0 && (
        <div ref={place} className="looks-row">
          {drawn.map((path, i) => {
            const size = knownSize(path);
            const more = i === drawn.length - 1 ? paths.length - shown.length : 0;
            return (
              <button key={path} type="button" className="chat-zoom-image" style={size ? { '--ar': (size.w / size.h).toFixed(4) } as React.CSSProperties : undefined}
                aria-label={t('chat.image.enlarge', { name: path.split(/[\\/]/).pop() || '' })}
                onClick={event => { event.currentTarget.focus(); show({ paths: canOpen, at: canOpen.indexOf(path), url: urls.get(path)! }); }}>
                {urls.get(path) && <img src={urls.get(path)!} alt="" />}
                {more > 0 && <span className="looks-more num">+{more}</span>}
              </button>
            );
          })}
        </div>
      )}
      {dialog}
    </>
  );
};
