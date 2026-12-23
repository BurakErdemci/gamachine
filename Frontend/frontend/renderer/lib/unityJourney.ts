import type { UnityMCPDialog, UnityMCPStatus } from '../hooks/home/useAIConfig';
import type { LangContextValue } from './i18n';

type TKey = Parameters<LangContextValue['t']>[0];

/** Why a press could not go on by itself. The first two are found before anything is started. */
export type UnityProblem =
  | { kind: 'otherProject'; other: string }
  | { kind: 'notProject' }
  | { kind: 'launch'; message: string; installVersion?: string }
  | { kind: 'refused'; reasonCode?: string }
  | { kind: 'stopped' };

/** One press of the switch, from "connect me" until the editor answers or the user gives up. */
export interface UnityAttempt {
  id: number;
  /** The project had no Gamachine package at the press. */
  firstTime: boolean;
  /** The backend confirmed that this press added the package. */
  packageAdded?: boolean;
  /** Unity had never opened the project on this computer at the press. Kept from then: Unity creates the
   * folder this is read from in the first seconds of that very open. */
  firstOpen: boolean;
  /** The backend took the request: the package is in the project and the server is on its way. */
  sent: boolean;
  /** The project was already open in Unity at the press. */
  wasOpen: boolean;
  /** Gamachine itself started the editor, at this time. */
  launchedAt: number | null;
  /** Last time this project's editor was seen open or opening. */
  seenAt: number;
  /** Since when the project is open in Unity. */
  openSince: number | null;
  /** The user asked for the Unity window with the card's button. */
  focusedAt: number | null;
  /** This page can start Unity itself (the desktop app). */
  canLaunch: boolean;
  problem: UnityProblem | null;
  /** The switch position before the request, shown again if the press is refused. */
  statusBefore?: UnityMCPStatus;
}

/** The process table is cached for 15 s and polled every 3 s; a shorter silence proves nothing. */
export const EDITOR_GONE_MS = 45_000;
/** A press whose first status answer is still on its way. */
export const FIRST_ANSWER_MS = 5_000;
/** An open editor that has not answered for this long is most likely in the background. */
export const NO_ANSWER_MS = 30_000;

export type JourneyAction = 'launch' | 'beside' | 'install' | 'retry' | 'focus' | 'project';

export interface UnityJourney {
  /** Steps finished: 0 project, 1 Unity, 2 link, 3 connected. */
  step: 0 | 1 | 2 | 3;
  /** go: Gamachine carries on by itself. need: the user must do something. done: linked. */
  tone: 'go' | 'need' | 'done';
  title: TKey;
  body: TKey | null;
  values: Record<string, string>;
  /** Raw text from the machine (a reason, compiler lines), shown as it came. */
  lines: string[];
  /** The step's real start, for the clock. */
  since: number | null;
  action: JourneyAction | null;
  secondaryAction?: JourneyAction;
}

export interface JourneyFacts {
  status: UnityMCPStatus;
  workspaceConnected?: boolean;
  canFocus?: boolean;
  editorOpen: boolean | null;
  loadingSince: number | null;
  dialog: UnityMCPDialog | null;
  reasonCode: string | null;
  reasonLines: string[];
  project: string;
  now: number;
}

export const unityRefusalText = (code: unknown): TKey => {
  switch (code) {
    case 'disabled': return 'uj.refusedDisabled';
    case 'server_start_failed': return 'uj.refusedServer';
    case 'package_install_failed': return 'uj.refusedPackage';
    default: return 'uj.refusedBody';
  }
};

/** What the card says. Every branch reads a measured fact; there is no step the code cannot see. */
export function unityJourney(attempt: UnityAttempt, facts: JourneyFacts): UnityJourney {
  const name = facts.project;
  const make = (step: UnityJourney['step'], tone: UnityJourney['tone'], title: TKey, body: TKey | null,
    more: Partial<UnityJourney> = {}): UnityJourney => ({
    step, tone, title, body, values: { name }, lines: [], since: null, action: null, ...more,
  });
  const problem = attempt.problem;
  const focus = facts.canFocus === false ? null : 'focus';
  if (problem?.kind === 'refused') return make(0, 'need', 'uj.refused', unityRefusalText(problem.reasonCode), { action: 'retry' });
  if (facts.status === 'connected' && facts.workspaceConnected === true) return make(3, 'done', 'uj.done', 'uj.doneBody');
  if (problem?.kind === 'notProject') return make(0, 'need', 'uj.notProject', 'uj.notProjectBody', { action: 'project' });
  if (problem?.kind === 'stopped') return make(0, 'need', 'uj.stopped', 'uj.stoppedBody', { action: 'retry' });
  if (problem?.kind === 'otherProject') {
    return make(1, 'need', 'uj.other', 'uj.otherBody', { values: { name, other: problem.other }, action: 'beside' });
  }
  if (!attempt.sent) {
    return attempt.firstTime ? make(0, 'go', 'uj.adding', 'uj.addingBody') : make(0, 'go', 'uj.preparing', null);
  }
  const editorOpen = facts.status === 'unknown' ? null : facts.editorOpen;
  const loadingSince = facts.status === 'unknown' ? null : facts.loadingSince;
  // An answer Unity itself is waiting for comes before every guess about time.
  if (facts.status !== 'unknown' && facts.dialog) {
    return make(editorOpen ? 2 : 1, 'need', 'uj.dialog', 'uj.dialogBody',
      { values: { name, title: facts.dialog.title }, action: editorOpen ? focus : null });
  }
  if (editorOpen !== true) {
    const opening = loadingSince !== null || (attempt.launchedAt !== null && facts.now - attempt.seenAt < EDITOR_GONE_MS);
    if (opening) {
      const since = Number.isFinite(loadingSince) ? loadingSince : attempt.launchedAt;
      return make(1, 'go', 'uj.opening', attempt.firstOpen ? 'uj.openingFirstBody' : 'uj.openingBody', { since });
    }
    if (problem?.kind === 'launch') {
      return problem.installVersion
        ? make(1, 'need', 'uj.missing', 'uj.missingBody', { values: { name, version: problem.installVersion }, action: 'install' })
        : make(1, 'need', 'uj.launchFailed', 'uj.launchFailedBody', { lines: problem.message ? [problem.message] : [], action: 'launch' });
    }
    // The first status answer comes about a second after the press; until then nothing is wrong yet.
    if (editorOpen === null && facts.now - attempt.seenAt < FIRST_ANSWER_MS) return make(1, 'go', 'uj.preparing', null);
    if (editorOpen === null) {
      return make(1, 'need', 'uj.statusUnknown', null,
        { action: 'retry', secondaryAction: attempt.canLaunch ? 'launch' : undefined });
    }
    return make(1, 'need', 'uj.closed', attempt.canLaunch ? 'uj.closedBody' : 'uj.closedRemoteBody',
      { action: attempt.canLaunch ? 'launch' : null });
  }
  if (facts.reasonCode === 'bridge_compile_failed') return make(2, 'need', 'uj.bridge', 'uj.bridgeBody');
  if (facts.reasonCode === 'project_compile_failed') {
    return make(2, 'need', 'uj.scripts', 'uj.scriptsBody', { lines: facts.reasonLines, action: focus });
  }
  // Unity looks for a new package only when its window comes to the front, so an editor that was
  // already open at the press needs that one click, and waiting for it silently would never end.
  if (focus && (attempt.packageAdded ?? attempt.firstTime) && attempt.wasOpen && attempt.focusedAt === null) {
    return make(2, 'need', 'uj.front', 'uj.frontBody', { action: focus });
  }
  const waited = facts.now - Math.max(attempt.openSince ?? facts.now, attempt.focusedAt ?? 0);
  if (focus && (facts.status === 'running' || facts.status === 'connected') && waited >= NO_ANSWER_MS) {
    return make(2, 'need', 'uj.front', 'uj.silentBody', { action: focus });
  }
  return attempt.firstTime ? make(2, 'go', 'uj.loading', 'uj.loadingBody') : make(2, 'go', 'uj.linking', null);
}

/** A press on a project that is set up and open lands within seconds: only the switch moves. */
export const journeyIsQuiet = (attempt: UnityAttempt, journey: UnityJourney): boolean =>
  journey.tone !== 'need' && attempt.wasOpen && !attempt.firstTime;
