import type { UnityMCPDialog, UnityMCPStatus } from '../hooks/home/useAIConfig';
import type { LangContextValue } from './i18n';

type TKey = Parameters<LangContextValue['t']>[0];

/** Why a press could not go on by itself. The first two are found before anything is started. */
export type UnityProblem =
  | { kind: 'otherProject'; other: string }
  | { kind: 'notProject' }
  | { kind: 'launch'; message: string; installVersion?: string }
  | { kind: 'refused'; message: string }
  | { kind: 'stopped' };

/** One press of the switch, from "connect me" until the editor answers or the user gives up. */
export interface UnityAttempt {
  id: number;
  /** The project had no Gamachine package at the press. */
  firstTime: boolean;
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
}

/** The process table is cached for 15 s and polled every 3 s; a shorter silence proves nothing. */
export const EDITOR_GONE_MS = 45_000;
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
}

export interface JourneyFacts {
  status: UnityMCPStatus;
  editorOpen: boolean | null;
  loadingSince: number | null;
  dialog: UnityMCPDialog | null;
  reasonCode: string | null;
  reasonLines: string[];
  project: string;
  now: number;
}

/** What the card says. Every branch reads a measured fact; there is no step the code cannot see. */
export function unityJourney(attempt: UnityAttempt, facts: JourneyFacts): UnityJourney {
  const name = facts.project;
  const make = (step: UnityJourney['step'], tone: UnityJourney['tone'], title: TKey, body: TKey | null,
    more: Partial<UnityJourney> = {}): UnityJourney => ({
    step, tone, title, body, values: { name }, lines: [], since: null, action: null, ...more,
  });
  const problem = attempt.problem;
  if (facts.status === 'connected') return make(3, 'done', 'uj.done', 'uj.doneBody');
  if (problem?.kind === 'notProject') return make(0, 'need', 'uj.notProject', 'uj.notProjectBody', { action: 'project' });
  if (problem?.kind === 'refused') return make(0, 'need', 'uj.refused', null, { lines: [problem.message], action: 'retry' });
  if (problem?.kind === 'stopped') return make(0, 'need', 'uj.stopped', 'uj.stoppedBody', { action: 'retry' });
  if (problem?.kind === 'otherProject') {
    return make(1, 'need', 'uj.other', 'uj.otherBody', { values: { name, other: problem.other }, action: 'beside' });
  }
  if (!attempt.sent) {
    return attempt.firstTime ? make(0, 'go', 'uj.adding', 'uj.addingBody') : make(0, 'go', 'uj.preparing', null);
  }
  // An answer Unity itself is waiting for comes before every guess about time.
  if (facts.dialog) {
    return make(facts.editorOpen ? 2 : 1, 'need', 'uj.dialog', 'uj.dialogBody',
      { values: { name, title: facts.dialog.title }, action: facts.editorOpen ? 'focus' : null });
  }
  if (facts.editorOpen !== true) {
    const opening = facts.loadingSince !== null || (attempt.launchedAt !== null && facts.now - attempt.seenAt < EDITOR_GONE_MS);
    if (opening) {
      const since = Number.isFinite(facts.loadingSince) ? facts.loadingSince : attempt.launchedAt;
      return make(1, 'go', 'uj.opening', attempt.firstOpen ? 'uj.openingFirstBody' : 'uj.openingBody', { since });
    }
    if (problem?.kind === 'launch') {
      return problem.installVersion
        ? make(1, 'need', 'uj.missing', 'uj.missingBody', { values: { name, version: problem.installVersion }, action: 'install' })
        : make(1, 'need', 'uj.launchFailed', 'uj.launchFailedBody', { lines: problem.message ? [problem.message] : [], action: 'launch' });
    }
    // Between the backend's answer and the launch, or before the first status poll.
    if (facts.now - attempt.seenAt < EDITOR_GONE_MS && attempt.canLaunch) return make(1, 'go', 'uj.opening', attempt.firstOpen ? 'uj.openingFirstBody' : 'uj.openingBody');
    return make(1, 'need', 'uj.closed', attempt.canLaunch ? 'uj.closedBody' : 'uj.closedRemoteBody',
      { action: attempt.canLaunch ? 'launch' : null });
  }
  if (facts.reasonCode === 'bridge_compile_failed') return make(2, 'need', 'uj.bridge', 'uj.bridgeBody', { lines: facts.reasonLines });
  if (facts.reasonCode === 'project_compile_failed') {
    return make(2, 'need', 'uj.scripts', 'uj.scriptsBody', { lines: facts.reasonLines, action: 'focus' });
  }
  // Unity looks for a new package only when its window comes to the front, so an editor that was
  // already open at the press needs that one click, and waiting for it silently would never end.
  if (attempt.firstTime && attempt.wasOpen && attempt.focusedAt === null) {
    return make(2, 'need', 'uj.front', 'uj.frontBody', { action: 'focus' });
  }
  const waited = facts.now - Math.max(attempt.openSince ?? facts.now, attempt.focusedAt ?? 0);
  if (facts.status === 'running' && waited >= NO_ANSWER_MS) return make(2, 'need', 'uj.front', 'uj.silentBody', { action: 'focus' });
  return attempt.firstTime ? make(2, 'go', 'uj.loading', 'uj.loadingBody') : make(2, 'go', 'uj.linking', null);
}

/** A press on a project that is set up and open lands within seconds: only the switch moves. */
export const journeyIsQuiet = (attempt: UnityAttempt, journey: UnityJourney): boolean =>
  journey.tone !== 'need' && attempt.wasOpen && !attempt.firstTime;
