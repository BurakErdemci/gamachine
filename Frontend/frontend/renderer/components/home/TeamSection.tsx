import { useEffect, useMemo, useState } from 'react';

import { useLang, type TKey } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { createTeamLink, teamErrorKey, type TeamInvite, type TeamStatus } from '../../lib/teamLink';
import type { PendingPair, RemoteResult } from '../../lib/remoteControl';
import { confirmDialog } from '../ui/ConfirmDialog';
import { qrPath } from './RemoteControlSection';
import { TeamBoard } from './TeamBoard';
import { Chev, Lamp, SetCard, SetGroup, SetRow, SetSwitch } from './settings/controls';

interface Props {
  api: string;
  token: string;
  projects: readonly { backendPath: string; name: string }[];
  projectsLoading?: boolean;
  projectsFailed?: boolean;
  displayName?: string;
  remoteEnabled?: boolean;
  onSaved?: () => void;
  statusPollMs?: number;
  pendingPollMs?: number;
}

type Setup = { kind: 'invite'; offer?: TeamInvite } | { kind: 'join'; sas?: string };

const STATUS_KEYS: Record<Exclude<TeamStatus['state'], 'off'>, TKey> = {
  connecting: 'team.connecting',
  online: 'team.online',
  teammate_offline: 'team.offline',
  version_mismatch: 'team.err.version',
};

function InviteLink({ offer, back }: { offer: TeamInvite; back: React.ReactNode }) {
  const { t } = useLang();
  const [copyState, setCopyState] = useState<'copied' | 'failed' | null>(null);
  const { size, d } = qrPath(offer.qr_url ?? offer.link);
  const full = size + 8;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(offer.link);
      setCopyState('copied');
    } catch {
      setCopyState('failed');
    }
  };

  return (
    <SetRow name={t('team.inviteReady')} hint={t('team.inviteHint')} control={back} extra={(
      <>
        <div className="set-qr mt-2">
          <svg role="img" aria-label={t('team.qr')} viewBox={`-4 -4 ${full} ${full}`} shapeRendering="crispEdges">
            <rect x={-4} y={-4} width={full} height={full} fill="#fff" />
            <path d={d} fill="#000" />
          </svg>
        </div>
        <div className="set-field">
          <code className="set-input-mono break-all">{offer.link}</code>
          <button type="button" className="btn btn-ghost btn-sm" onClick={copy}>{t('remote.pairCopyLink')}</button>
          {copyState && <span className="set-hint" role="status">{t(copyState === 'copied' ? 'remote.pairCopied' : 'remote.pairCopyFailed')}</span>}
        </div>
      </>
    )} />
  );
}

export function TeamSection({
  api, token, projects, projectsLoading, projectsFailed, displayName, remoteEnabled, onSaved,
  statusPollMs = 3000, pendingPollMs = 1500,
}: Props) {
  const { t } = useLang();
  const team = useMemo(() => createTeamLink(api, token), [api, token]);
  const [status, setStatus] = useState<TeamStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [wakeError, setWakeError] = useState<string | null>(null);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [pending, setPending] = useState<PendingPair | null>(null);
  const [project, setProject] = useState('');
  const [link, setLink] = useState('');
  const [name, setName] = useState(displayName ?? '');
  const [busy, setBusy] = useState<'team' | 'wake' | null>(null);
  const [error, setError] = useState<string | null>(null);

  const offer = setup?.kind === 'invite' ? setup.offer : undefined;
  const sas = setup?.kind === 'join' ? setup.sas : undefined;
  const linked = !!status && status.state !== 'off' && !(setup && status.state === 'connecting');
  const pairingBusy = busy === 'team';
  const hasPending = !!pending;

  useEffect(() => {
    if (pairingBusy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const result = await team.status(controller.signal);
      if (controller.signal.aborted) return;
      if (result.ok === false) {
        setStatusError(result.code);
      } else {
        setStatusError(null);
        setStatus(result.data);
        if (result.data.state !== 'off' && result.data.state !== 'connecting') {
          setSetup(null);
          setPending(null);
        }
      }
      timer = setTimeout(poll, statusPollMs);
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [team, pairingBusy, statusPollMs]);

  useEffect(() => {
    const controller = new AbortController();
    void team.getAutoWake(controller.signal).then(result => {
      if (controller.signal.aborted) return;
      if (result.ok === false) setWakeError(result.code);
      else setEnabled(result.data.enabled);
    });
    return () => controller.abort();
  }, [team]);

  useEffect(() => {
    if (!offer || linked || pairingBusy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const result = await team.pending(controller.signal);
      if (controller.signal.aborted) return;
      if (result.ok === true) {
        const next = result.data.pending;
        if (!next && (hasPending || (offer.expires_at && Date.now() >= offer.expires_at))) {
          setPending(null);
          setSetup({ kind: 'invite' });
          setError('invite_expired');
          return;
        }
        setPending(next);
      }
      timer = setTimeout(poll, pendingPollMs);
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [team, offer, linked, pairingBusy, hasPending, pendingPollMs]);

  const run = async <T,>(action: () => Promise<RemoteResult<T>>, apply: (data: T) => void, target: 'team' | 'wake' = 'team') => {
    const reportError = target === 'wake' ? setWakeError : setError;
    setBusy(target);
    reportError(null);
    try {
      const result = await action();
      if (result.ok === false) reportError(result.code);
      else apply(result.data);
    } finally {
      setBusy(null);
    }
  };

  const closeSetup = () => {
    setSetup(null);
    setPending(null);
    setLink('');
    setError(null);
  };

  const disconnect = async () => {
    if (await confirmDialog(t('team.disconnectConfirm'), t('team.disconnect'))) {
      await run(team.disconnect, () => { setStatus({ state: 'off' }); closeSetup(); onSaved?.(); });
    }
  };

  const inviteDisabled = remoteEnabled === false;
  const canPickProject = projects.some(item => item.backendPath === project);
  const forming = setup && !offer && !sas;
  const action = setup?.kind === 'invite' ? t('team.createInvite') : t('team.join');
  const projectHint = projectsLoading ? t('team.loading') : projectsFailed ? t('welcome.loadFailed') : t('team.noProjects');
  const back = <button type="button" className="btn btn-ghost btn-sm" disabled={!!busy} onClick={closeSetup}>{t('team.back')}</button>;

  return (
    <SetGroup title={t('team.title')} testId="team-section">
      <SetCard>
        {statusError && <SetRow name={<span role="alert">{t(teamErrorKey(statusError))}</span>} />}
        {error && <SetRow name={<span role="alert">{t(teamErrorKey(error))}</span>} />}
        {!status && !statusError && <SetRow name={t('team.loading')} />}
        {linked && status.state !== 'off' && (
          <SetRow
            name={stripBidi(status.teammate ?? '') || t('team.teammate')}
            hint={(
              <>
                <span className="[&>.lamp-dot]:h-[13px] [&>.lamp-dot]:w-[13px]">
                  <Lamp tone={status.state === 'online' ? 'ok' : status.state === 'connecting' ? 'busy' : 'warn'} />
                </span>
                {t(STATUS_KEYS[status.state])}
                {status.project && <div>{t('team.boundProject', { project: stripBidi(status.project) })}</div>}
              </>
            )}
            control={<button type="button" className="btn btn-ghost btn-sm btn-danger" disabled={!!busy || !!statusError} onClick={disconnect}>{t('team.disconnect')}</button>}
          />
        )}
        {status && !linked && !setup && (
          <>
            <SetRow name={t('team.invite')} hint={inviteDisabled ? t('team.err.remoteOff') : undefined}
              control={<button type="button" className="btn btn-ghost btn-sm" disabled={inviteDisabled || !!busy || !!statusError}
                onClick={() => { setError(null); setSetup({ kind: 'invite' }); }}>{t('team.inviteAction')}</button>} />
            <SetRow name={t('team.join')}
              control={<button type="button" className="btn btn-ghost btn-sm" disabled={!!busy || !!statusError}
                onClick={() => { setError(null); setSetup({ kind: 'join' }); }}>{t('team.joinAction')}</button>} />
          </>
        )}
        {!linked && forming && (
          <SetRow name={setup.kind === 'invite' ? t('team.invite') : t('team.join')} hint={!projects.length ? projectHint : undefined} extra={(
            <form className="set-field" onSubmit={event => {
              event.preventDefault();
              if (busy || !canPickProject || statusError) return;
              if (setup.kind === 'invite' && !inviteDisabled) {
                void run(() => team.invite(project), next => setSetup({ kind: 'invite', offer: next }));
              } else if (setup.kind === 'join' && link.trim() && name.trim()) {
                void run(() => team.join(link.trim(), project, name.trim()), next => setSetup({ kind: 'join', sas: next.sas }));
              }
            }}>
              {setup.kind === 'join' && (
                <input className="set-input set-input-mono" aria-label={t('team.link')} placeholder={t('team.link')}
                  value={link} onChange={event => setLink(event.target.value)} disabled={!!busy} required />
              )}
              <span className="set-select">
                <select aria-label={t('team.project')} value={project} onChange={event => setProject(event.target.value)} disabled={!projects.length || !!busy} required>
                  <option value="" disabled>{t('team.project')}</option>
                  {projects.map(item => <option value={item.backendPath} key={item.backendPath}>{stripBidi(item.name)}</option>)}
                </select>
                <Chev />
              </span>
              {setup.kind === 'join' && (
                <input className="set-input" aria-label={t('team.name')} placeholder={t('team.name')}
                  value={name} onChange={event => setName(event.target.value)} disabled={!!busy} required />
              )}
              <button type="submit" className="btn btn-primary btn-sm" disabled={!!busy || !!statusError || !canPickProject ||
                (setup.kind === 'invite' ? inviteDisabled : !link.trim() || !name.trim())}>{action}</button>
              <button type="button" className="btn btn-ghost btn-sm" disabled={!!busy} onClick={closeSetup}>{t('confirm.cancel')}</button>
              {setup.kind === 'invite' && inviteDisabled && <span className="set-hint">{t('team.err.remoteOff')}</span>}
            </form>
          )} />
        )}
        {!linked && offer && !pending && <InviteLink key={offer.link} offer={offer} back={back} />}
        {!linked && offer && pending && (
          <SetRow name={t('team.request', { name: stripBidi(pending.device_name) })} hint={t('remote.pairCodeHint')}
            extra={<div className="set-field">{t('remote.pairCode')} <code className="set-sas">{pending.sas}</code></div>}
            control={<span className="set-acts">
              <button type="button" className="btn btn-primary btn-sm" disabled={!!busy || inviteDisabled} onClick={() => run(team.approve, closeSetup)}>{t('remote.approve')}</button>
              <button type="button" className="btn btn-ghost btn-sm btn-danger" disabled={!!busy} onClick={() => run(team.reject, closeSetup)}>{t('remote.reject')}</button>
            </span>} />
        )}
        {!linked && sas && (
          <SetRow name={t('team.waiting')} hint={t('team.waitHint')} control={back}
            extra={<div className="set-field">{t('remote.pairCode')} <code className="set-sas">{sas}</code></div>} />
        )}
      </SetCard>
      {linked && <TeamBoard team={team} side={status.role} />}
      <SetCard>
        <SetRow name={t('team.autoWake')} hint={t('team.autoWakeRisk')}
          extra={wakeError && <div className="set-msg-err" role="alert">{t(teamErrorKey(wakeError))}</div>}
          control={<SetSwitch checked={enabled ?? true} label={t('team.autoWake')} disabled={enabled === null || !!busy}
            busy={busy === 'wake'} onToggle={() => run(() => team.setAutoWake(!enabled), next => { setEnabled(next.enabled); onSaved?.(); }, 'wake')} />} />
        <SetRow name={t('team.notesAuto')} hint={t('team.notesAutoHint')} />
      </SetCard>
    </SetGroup>
  );
}
