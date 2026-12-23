import React, { useEffect, useMemo, useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { addressToUrl } from '../../lib/browserAddress';
import { suggest, suggestedSites, type HistoryItem } from '../../lib/browserSuggest';
import { isLocal, localPages, unityDocs, useAgentPages, useAnswering, type StartLink } from '../../lib/startPage';
import { SiteIcon, SuggestionList } from './BrowserTabs';

const Ic = ({ children }: { children: React.ReactNode }) => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true">{children}</svg>;
const SITES_MOST = 8;

/** The one thing in the middle: an address or words. The rows under it are the pages that are remembered. */
const StartField: React.FC<{ label: string; history: HistoryItem[]; onOpen: (text: string) => void; onPick: (url: string) => void; resetKey: unknown }> = ({ label, history, onOpen, onPick, resetKey }) => {
  const { t } = useLang();
  const [text, setText] = useState('');
  const [listed, setListed] = useState(false);
  const [row, setRow] = useState(-1);
  useEffect(() => { setText(''); setListed(false); }, [resetKey]);
  const rows = useMemo(() => (listed ? suggest(text, history) : []), [listed, text, history]);
  const go = () => {
    setListed(false);
    if (rows[row]) onPick(rows[row].url); else if (addressToUrl(text)) onOpen(text);
  };
  return (
    <div className="bp-open">
      <Ic><circle cx="9" cy="9" r="5" /><path d="M13 13l3.5 3.5" /></Ic>
      <input className="bp-address" type="text" value={text} placeholder={t('bp.addressHint')} aria-label={label} spellCheck={false} autoComplete="off"
        role="combobox" aria-expanded={rows.length > 0} aria-controls="bs-suggest" aria-autocomplete="list" aria-activedescendant={rows[row] ? `bs-suggest-${row}` : undefined}
        onChange={e => { setText(e.target.value); setListed(true); setRow(-1); }} onBlur={() => setListed(false)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
          if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && rows.length) {
            e.preventDefault();
            setRow(r => (e.key === 'ArrowDown' ? (r + 1) % rows.length : (r <= 0 ? rows.length : r) - 1));
          } else if (e.key === 'Escape' && listed) { e.preventDefault(); setListed(false); } else if (e.key === 'Enter') { e.preventDefault(); go(); }
        }} />
      <button type="button" className="bp-open-go" aria-label={t('bp.open')} title={t('bp.open')} onClick={go}><Ic><path d="M4 10h11M11 5.5l4.5 4.5-4.5 4.5" /></Ic></button>
      {rows.length > 0 && <SuggestionList id="bs-suggest" items={rows} active={row} onPick={url => { setListed(false); onPick(url); }} />}
    </div>
  );
};

const Row: React.FC<{ link: StartLink; live?: string; onPick: (url: string) => void }> = ({ link, live, onPick }) => (
  <li>
    <button type="button" className="bs-row" title={link.where} data-picture={link.picture ? '' : undefined} onClick={() => onPick(link.url)}>
      {link.picture ? <img className="bs-pic" src={link.picture} alt="" draggable={false} /> : live ? <span className="status status-ok" aria-hidden="true" /> : <SiteIcon favicon={link.favicon} label={link.where} />}
      <span className="bs-text"><span className="bs-title">{stripBidi(link.title) || link.where}</span><span className="bs-where">{link.where}</span></span>
      {live && <span className="bs-live">{live}</span>}
    </button>
  </li>
);

const Doc: React.FC<{ name: string; unity: string; url: string; onPick: (url: string) => void; children: React.ReactNode }> = ({ name, unity, url, onPick, children }) => (
  <button type="button" className="bs-doc" title={url} onClick={() => onPick(url)}>
    <Ic>{children}</Ic><span className="bs-text"><span className="bs-title">{name}</span><span className="bs-where" lang="en">{unity}</span></span>
  </button>
);

/**
 * The agent browser before a page is open. The field first, then only what is really there: pages the agent
 * opened for this chat, a server of the user's own that answers, the sites he goes to. Unity's documentation in
 * the project's version stands there from the first day.
 */
export const BrowserStart: React.FC<{
  chat: number | null; history: HistoryItem[]; unityVersion: string | null; visible: boolean;
  /** Nothing is open yet at all: the page also says what it is for. */
  idle: boolean;
  onOpen: (text: string) => void; onPick: (url: string) => void;
}> = ({ chat, history, unityVersion, visible, idle, onOpen, onPick }) => {
  const { t } = useLang();
  const pages = useAgentPages(chat, history);
  const all = useMemo(() => localPages(pages, history), [pages, history]);
  const local = useAnswering(all, visible);
  const sites = useMemo(() => suggestedSites(history.filter(h => !isLocal(h.url)), SITES_MOST), [history]);
  const docs = unityDocs(unityVersion);
  const opened = pages.filter(p => !isLocal(p.url));
  return (
    <div className={`bs${idle ? ' bp-idle' : ''}`} data-testid="browser-start">
      <StartField label={t(idle ? 'bp.address' : 'bp.addressHint')} history={history} onOpen={onOpen} onPick={onPick} resetKey={chat} />
      {idle && <p className="bp-idle-title">{t('bp.idle')}</p>}
      {local.length > 0 && (
        <section><h3 className="ws-label">{t('bs.local')}</h3><ul>{local.map(l => <Row key={l.url} link={l} live={t('bs.up')} onPick={onPick} />)}</ul></section>
      )}
      {opened.length > 0 && (
        <section><h3 className="ws-label">{t('bs.agent')}</h3><ul>{opened.map(l => <Row key={l.url} link={l} onPick={onPick} />)}</ul></section>
      )}
      {sites.length > 0 && (
        <section>
          <h3 className="ws-label">{t('bs.sites')}</h3>
          <ul className="bs-sites">{sites.map(s => (
            <li key={s.label}><button type="button" className="bs-site" title={s.label} onClick={() => onPick(s.url)}><SiteIcon favicon={s.favicon} label={s.label} /><span>{s.label}</span></button></li>
          ))}</ul>
        </section>
      )}
      {/* `lang`: Turkish capitals would turn the product's name into "UNİTY". */}
      <section className="bs-docs" aria-label={t('bs.docs', { unity: docs.label })}>
        <Doc name={t('bs.manual')} unity={docs.label} url={docs.manual} onPick={onPick}><path d="M4 4.5c2.5-.6 4.5-.3 6 1 1.5-1.3 3.5-1.6 6-1v11c-2.5-.6-4.5-.3-6 1-1.5-1.3-3.5-1.6-6-1zM10 5.5v11" /></Doc>
        <Doc name={t('bs.api')} unity={docs.label} url={docs.api} onPick={onPick}><path d="M7.2 6L3.5 10l3.7 4M12.8 6l3.7 4-3.7 4" /></Doc>
      </section>
    </div>
  );
};
