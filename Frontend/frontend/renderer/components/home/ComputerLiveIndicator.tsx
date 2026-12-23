import React, { useEffect, useRef, useState } from 'react';
import { useLang, type TKey } from '../../lib/i18n';
import { ipcOf } from '../../lib/ipc';
import { displayHelperName, stripBidi } from '../../lib/modelText';
import { calm } from '../../lib/motion';
import { castOf } from '../../lib/robotPhase';
import { StillRobot } from '../robot/Robot';
import { LIVE_CHANNEL, formatElapsed, haltKeys, useComputerLive, useNow, type LiveState } from './ComputerLivePanel';
import { CLOUD_PROVIDER_META, CLI_GROUPS } from './providerGroups';

const invoke = (req: Record<string, unknown>): Promise<any> => {
  try { return Promise.resolve(ipcOf()?.invoke?.(LIVE_CHANNEL, req)).catch(() => null); } catch { return Promise.resolve(null); }
};

/** Longer than this without a step, and the agent is thinking, not clicking. */
const THINKING_MS = 5000;
const KEYS = /(?:type_text|press_key|hotkey|set_value)$/;

/** What it does right now, in the words of somebody watching. */
export function doingKey(tool: string | null): TKey {
  const name = (tool ?? '').replace(/^.*computer_/, '');
  if (name.includes('click')) return 'cu.plate.click';
  if (name === 'type_text' || name === 'set_value') return 'cu.plate.type';
  if (name === 'press_key' || name === 'hotkey') return 'cu.plate.key';
  if (name === 'scroll') return 'cu.plate.scroll';
  if (name === 'drag') return 'cu.plate.drag';
  if (name === 'launch_app') return 'cu.plate.launch';
  if (name === 'bring_to_front') return 'cu.plate.front';
  if (name === 'invoke_menu') return 'cu.plate.menu';
  if (/^(?:window_state|list_windows|list_apps|zoom)$/.test(name)) return 'cu.plate.look';
  return 'cu.plate.work';
}

/** Whom the plate names: a helper by its own name, else the program or service that runs. */
function nameOf(who: LiveState['who']): string {
  const helper = displayHelperName(who?.helper ?? '');
  if (helper) return helper;
  const provider = (who?.provider ?? '').toLowerCase();
  const model = (who?.model ?? '').toLowerCase();
  const group = CLI_GROUPS.find(g => g.key === provider || g.availKey === provider)
    ?? (!provider || provider === 'subscription' ? CLI_GROUPS.find(g => model && g.matches(model)) : undefined);
  return group?.label ?? CLOUD_PROVIDER_META[provider.replace(/^api-/, '')]?.label ?? 'Gamachine';
}

/**
 * The plate at the top of the screen (pages/computer-live.tsx): who uses the computer, what it does and in
 * which app, whose the mouse is, and Stop. The grip moves the window; the body opens the live tab in the main
 * window; the eye folds the live picture out below. Stop goes through main, which holds the run's
 * conversation and the host's halt op. Nothing on it runs by itself: a page that animates all the time
 * costs a fifth of a core in a window like this (measured 23 Dec 2026).
 */
export function ComputerLiveIndicator() {
  const { t } = useLang();
  const { state: live, frame } = useComputerLive({ frames: true });
  // The words stay while the plate fades: the run they belong to is already gone.
  const kept = useRef(live);
  if (live.active) kept.current = live;
  const state = live.active ? live : kept.current;
  const now = useNow(live.active);
  const [stopping, setStopping] = useState(false);

  // A new run is a new Stop; the previous run's pending state must not disable it.
  useEffect(() => { setStopping(false); }, [state.conversationId]);
  useEffect(() => { void invoke({ op: 'calm', visible: calm() }); }, []);

  const current = useRef(state.conversationId);
  current.current = state.conversationId;
  const stop = async () => {
    const conversationId = state.conversationId;
    if (stopping || conversationId === null) return;
    setStopping(true);
    await invoke({ op: 'halt', conversationId });
    // Success idles the run (main closes this window) and a failure leaves the run live: either way Stop is usable again,
    // unless a new run took over meanwhile; its own state was reset when it arrived.
    if (current.current === conversationId) setStopping(false);
  };
  const open = () => { void invoke({ op: 'open-panel' }); };

  const small = state.plate.form === 'small';
  const preview = state.plate.preview && !small;
  const app = stripBidi(state.appName ?? t('cu.live.unknownApp')).replace(/\.exe$/i, '');
  const elapsed = state.startedAt !== null ? formatElapsed(now - state.startedAt) : '00:00';
  const thinking = !!state.last && now - state.last.at > THINKING_MS;
  const name = nameOf(state.who);
  const title = t('cu.plate.using', { ad: name });
  const [beforeName, afterName] = t('cu.plate.using').split('{ad}');
  const frontTool = state.frontTool ?? state.last?.tool ?? '';
  const hands: TKey = !state.front ? 'cu.plate.yours' : /bring_to_front$/.test(frontTool) ? 'cu.plate.itsWindow' : KEYS.test(frontTool) ? 'cu.plate.itsKeys' : 'cu.plate.itsMouse';
  const doing = t(thinking ? 'cu.plate.think' : doingKey(state.last?.tool ?? null));
  const bodyLabel = (small ? [title, t(hands)] : [title, app, doing, t(hands)]).join(' · ');
  const stopTitle = t('cu.live.stopTitle', { keys: haltKeys() });
  const robot = <StillRobot cast={castOf(state.who?.provider, state.who?.model)} className="cul-face" />;
  const icon = <svg className="cul-stop-ic" viewBox="0 0 12 12" aria-hidden="true"><rect x="2" y="2" width="8" height="8" rx="1" /></svg>;

  return (
    <div className="cul-ind" data-form={small ? 'small' : 'full'} data-leaving={live.active ? undefined : ''}>
      <div className="cul-tag" data-state={live.active ? 'active' : 'idle'}>
        {!small && <span className="cul-grip" title={t('cu.live.drag')} aria-hidden="true" />}
        <button type="button" className="cul-tag-body" onClick={open} title={small ? bodyLabel : t('cu.live.open')} aria-label={bodyLabel}>
          {robot}
          {!small && <span className="cul-tag-text">
            {state.haltError
              ? <span className="cul-tag-title cul-error">{t('cu.live.stopFailed')}</span>
              : <span className="cul-tag-title">{beforeName && <span>{beforeName}</span>}<bdi className="cul-agent-name">{name}</bdi><span>{afterName}</span></span>}
            <span className="cul-tag-meta">
              <span className="cul-app">{app}</span>
              <span className="cul-sep" aria-hidden="true">·</span>
              <span className="cul-doing">{doing}</span>
              <span className="cul-sep" aria-hidden="true">·</span>
              <span className="cul-hands" data-its={state.front || undefined} title={t(state.front ? 'cu.plate.itsHint' : 'cu.plate.yoursHint')}>{t(hands)}</span>
            </span>
          </span>}
        </button>
        {!small && <>
          <span className="cul-time" aria-label={t('cu.live.elapsed')}>{elapsed}</span>
          <button type="button" className="cul-eye" aria-pressed={preview} onClick={() => { void invoke({ op: 'plate-preview', visible: !preview }); }}
            title={t(preview ? 'cu.plate.hidePicture' : 'cu.plate.showPicture')} aria-label={t(preview ? 'cu.plate.hidePicture' : 'cu.plate.showPicture')}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.6 8C3.3 5 5.5 3.5 8 3.5S12.7 5 14.4 8c-1.7 3-3.9 4.5-6.4 4.5S3.3 11 1.6 8z" /><circle cx="8" cy="8" r="2" /></svg>
          </button>
        </>}
        <button type="button" className="cul-stop" onClick={stop} disabled={stopping || !live.active}
          title={small && state.haltError ? t('cu.live.stopFailed') : stopTitle} aria-label={small ? stopTitle : undefined}>
          {small && state.haltError
            ? <span className="cul-small-alert" aria-hidden="true">!</span>
            : icon}
          {!small && <>
            <span>{t(stopping ? 'cu.live.stopping' : 'cu.live.stop')}</span>
            <kbd className="cul-keys">{haltKeys()}</kbd>
          </>}
        </button>
        {state.haltError && <span className="cul-alert-message" role="alert">{t('cu.live.stopFailed')}</span>}
      </div>
      {preview && <button type="button" className="cul-ind-preview" onClick={open} title={t('cu.live.open')}>
        {frame
          ? <img className="cul-ind-frame" src={frame} alt={t('cu.live.frameAlt', { app })} draggable={false} />
          : <span className="cul-waiting">{t('cu.live.waiting')}</span>}
      </button>}
    </div>
  );
}
