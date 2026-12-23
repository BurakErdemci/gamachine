import React from 'react';
import { ToolBlock, lookedAt, toolKind, toolTarget, type ToolKind } from './ToolBlock';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { userStopped } from '../../lib/computerStep';
import { isScriptTool } from '../../lib/scriptReply';
import { ScriptBlock } from './ScriptBlock';
import { PlaytestCard } from './PlaytestCard';
import { Looks } from './PlayPictures';
import { playCall, playFacts, playShows, type PlayCall } from '../../lib/playtest';
import { useArrival } from '../../lib/arrival';

interface ToolItem { tool: string; args?: any; summary?: string; success?: boolean; output?: string; id?: string; }

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() || p;
/** Only an absolute path can be opened in the workspace as is. */
const isAbsolute = (p: string) => /^([A-Za-z]:[\\/]|\/)/.test(p);

export interface ToolSummaryPart { key: string; values: Record<string, string | number>; code?: string }

/**
 * The one-line summary of a turn's steps (mockup: "3 dosya okudu · ScoreManager.cs yazdı"):
 * reads and writes are named by file when there is one, everything else is counted by kind.
 * Exported for tests; the order is the reading order of the line.
 */
export function summarizeTools(tools: ToolItem[]): ToolSummaryPart[] {
  const by: Record<ToolKind, ToolItem[]> = { read: [], wrote: [], edited: [], searched: [], ran: [], unity: [], computer: [], browser: [], script: [], planned: [], web: [], other: [] };
  for (const tc of tools) by[toolKind(tc.tool)].push(tc);
  const parts: ToolSummaryPart[] = [];
  const named = (list: ToolItem[], one: string, many: string) => {
    if (list.length === 0) return;
    const target = list.length === 1 ? toolTarget(list[0]) : null;
    if (target) parts.push({ key: one, values: { ad: baseName(target) }, code: baseName(target) });
    else parts.push({ key: many, values: { sayi: list.length } });
  };
  named(by.read, 'tool.sum.readOne', 'tool.sum.read');
  named([...by.wrote, ...by.edited], 'tool.sum.wrote', 'tool.sum.wroteMany');
  if (by.searched.length) parts.push({ key: 'tool.sum.searched', values: { sayi: by.searched.length } });
  if (by.ran.length) parts.push({ key: 'tool.sum.ran', values: { sayi: by.ran.length } });
  if (by.unity.length) parts.push({ key: 'tool.sum.unity', values: { sayi: by.unity.length } });
  if (by.computer.length) parts.push({ key: 'tool.sum.computer', values: { sayi: by.computer.length } });
  if (by.browser.length) parts.push({ key: 'tool.sum.browser', values: { sayi: by.browser.length } });
  if (by.script.length) parts.push({ key: 'tool.sum.script', values: { sayi: by.script.length } });
  const rest = by.planned.length + by.web.length + by.other.length;
  if (rest) parts.push({ key: 'tool.sum.other', values: { sayi: rest } });
  const stopped = tools.filter(tc => tc.success === false && userStopped(tc.tool, tc.output)).length;
  if (stopped) parts.push({ key: 'tool.sum.stopped', values: { sayi: stopped } });
  const failed = tools.filter(tc => tc.success === false && !userStopped(tc.tool, tc.output)).length;
  if (failed) parts.push({ key: 'tool.sum.failed', values: { sayi: failed } });
  return parts;
}

/**
 * A turn's tool calls as the mockup's summary chip: one line that says what happened, unfolding
 * into the step list (each step still opens its parameters and output). "Details" opens the last
 * file the turn wrote (or read) in the workspace, when its path can be opened as is.
 */
export const ToolGroup = ({ tools, onOpenFile, live, last: newest = true, earlier, workspacePath }: {
  tools?: ToolItem[]; onOpenFile?: (path: string) => void;
  /** The turn is still streaming: a script call without a result is running, not lost. */
  live?: boolean;
  /** The newest part of the answer: only there can the game still be playing. */
  last?: boolean;
  /** Play calls from before the words in between. */
  earlier?: PlayCall[];
  workspacePath?: string | null;
}) => {
  if (!tools || tools.length === 0) return null;
  // A look at a picture the game cards of this answer do not show already.
  const all = tools.map(playCall);
  const onCards = new Set(playFacts([...(earlier ?? []), ...all.filter((c): c is PlayCall => c !== null)]).reel.map(shot => samePath(shot.path)));
  const look = (tc: ToolItem) => {
    const path = lookedAt(tc);
    return path && !onCards.has(samePath(path)) ? path : null;
  };
  // The calls that play the game are one card, at the place of the first of them. A program that plays
  // after the agent has looked at a picture is the next test: played, looked, played again. A test
  // that showed nothing (the session closing alone) stays ordinary steps.
  const tests: PlayCall[][] = [];
  let looked = false;
  tools.forEach((tc, i) => {
    const call = all[i];
    if (!call) { looked ||= !!look(tc); return; }
    if (!tests.length || (looked && call.tool === 'run_script')) { tests.push([]); looked = false; }
    tests[tests.length - 1].push(call);
  });
  const cards = tests.map((calls, i) => {
    const before = [...(earlier ?? []), ...tests.slice(0, i).flat()];
    const facts = playFacts(calls, before);
    const going = !!live && newest && i === tests.length - 1;
    return { calls, before, going, shows: playShows(facts) || !!facts.failed || (going && facts.busy) };
  }).filter(card => card.shows);
  if (!cards.length && !tools.some(tc => isScriptTool(tc.tool) || look(tc))) return <ToolRow tools={tools} onOpenFile={onOpenFile} live={live} />;
  // A script is its own row (INFO_DESIGN.md A), and so are pictures the agent looked at: the steps
  // around them keep their summary rows, in the order they ran.
  type Segment = { kind: 'steps'; tools: ToolItem[] } | { kind: 'script'; tool: ToolItem } | { kind: 'card'; card: typeof cards[number] } | { kind: 'looks'; paths: string[] };
  const segments: Segment[] = [];
  let looks: string[] | null = null;
  tools.forEach((tc, i) => {
    const last = segments[segments.length - 1];
    const card = cards.find(c => c.calls.includes(all[i]!));
    const path = look(tc);
    if (card) {
      if (!segments.some(s => s.kind === 'card' && s.card === card)) { segments.push({ kind: 'card', card }); looks = null; }
    } else if (isScriptTool(tc.tool)) { segments.push({ kind: 'script', tool: tc }); looks = null; }
    else if (path) {
      if (!looks) segments.push({ kind: 'looks', paths: looks = [] });
      if (!looks.includes(path)) looks.push(path);
    } else if (last?.kind === 'steps') last.tools.push(tc);
    else segments.push({ kind: 'steps', tools: [tc] });
  });
  return <>
    {segments.map((seg, i) => seg.kind === 'card'
      ? <PlaytestCard key={`play${cards.indexOf(seg.card)}`} calls={seg.card.calls} earlier={seg.card.before} live={seg.card.going} workspacePath={workspacePath} onOpenFile={onOpenFile} />
      : seg.kind === 'looks' ? <LookRow key={`look${seg.paths[0]}`} paths={seg.paths} workspacePath={workspacePath} />
      : seg.kind === 'steps'
      ? <ToolRow key={i} tools={seg.tools} onOpenFile={onOpenFile} live={live} />
      : <ScriptBlock key={seg.tool.id || i} args={seg.tool.args} output={seg.tool.output} success={seg.tool.success}
          live={live} onOpenFile={onOpenFile} />)}
  </>;
};

const samePath = (p: string) => p.replace(/\\/g, '/').toLowerCase();

const LookRow = ({ paths, workspacePath }: { paths: string[]; workspacePath?: string | null }) => {
  const { t } = useLang();
  return <Looks paths={paths} workspacePath={workspacePath}
    line={paths.length === 1 ? renderNamed(t('tool.look.one', { ad: '\u0000' }), stripBidi(baseName(paths[0]))) : t('tool.look.many', { n: paths.length })} />;
};

/** While the turn runs only finished steps are in the line: "read BellGlow.cs" is not true yet while it reads. */
const ToolRow = ({ tools, onOpenFile, live }: { tools: ToolItem[]; onOpenFile?: (path: string) => void; live?: boolean }) => {
  const done = live ? tools.filter(tc => tc.success !== undefined) : tools;
  return done.length ? <ToolSummary tools={done} onOpenFile={onOpenFile} /> : null;
};

const ToolSummary = ({ tools, onOpenFile }: { tools: ToolItem[]; onOpenFile?: (path: string) => void }) => {
  const { t } = useLang();
  const row = useArrival<HTMLDivElement>();
  const parts = summarizeTools(tools);
  const failed = tools.some(tc => tc.success === false && !userStopped(tc.tool, tc.output));
  const fileTargets = tools
    .filter(tc => ['wrote', 'edited', 'read'].includes(toolKind(tc.tool)))
    .map(toolTarget)
    .filter((p): p is string => !!p && isAbsolute(p));
  const lastWritten = [...tools].reverse()
    .filter(tc => ['wrote', 'edited'].includes(toolKind(tc.tool)))
    .map(toolTarget).find((p): p is string => !!p && isAbsolute(p));
  const openTarget = lastWritten || fileTargets[fileTargets.length - 1];

  return (
    <div ref={row} className="tool-row" data-testid="tool-row">
      <details className="tool fold-host" data-failed={failed || undefined}>
        <summary>
          <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M12.5 3.5a3.5 3.5 0 00-3.2 4.9L3.8 14a1.5 1.5 0 002.1 2.1l5.6-5.5a3.5 3.5 0 004.9-3.2l-2 2-2.1-.5-.5-2.1z" /></svg>
          <span className="tool-text" data-testid="tool-summary">
            {parts.map((part, i) => (
              <React.Fragment key={part.key}>
                {i > 0 && <span className="tool-sep"> · </span>}
                {part.code
                  ? renderNamed(t(part.key as any, { ...part.values, ad: '\u0000' }), stripBidi(part.code))
                  : t(part.key as any, part.values)}
              </React.Fragment>
            ))}
          </span>
          <svg className="ic ic-sm tool-chev" viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg>
        </summary>
        <div className="fold"><div className="fold-in">
          <ol className="tool-steps">
            {tools.map((tc, idx) => (
              <ToolBlock key={tc.id || idx} tool={tc.tool} args={tc.args} summary={tc.summary} success={tc.success} output={tc.output} />
            ))}
          </ol>
        </div></div>
      </details>
      {openTarget && onOpenFile && (
        <button type="button" className="tool-open" onClick={() => onOpenFile(openTarget)}>
          <svg className="ic ic-sm" viewBox="0 0 20 20" aria-hidden="true"><rect x="3" y="4" width="14" height="12" rx="1.2" /><path d="M12.5 4v12" /></svg>
          {t('tool.detail')}
        </button>
      )}
    </div>
  );
};

/** "{ad} okudu" with the file name drawn as a code chip, in the sentence's own word order. */
function renderNamed(sentence: string, name: string) {
  const [before, after = ''] = sentence.split('\u0000');
  return <>{before}<code>{name}</code>{after}</>;
}
