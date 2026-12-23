import { useState } from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import { readJson } from '../../lib/playtest-json';
import { asObject, picturePath } from '../../lib/playtest-motion';
import { isScriptTool } from '../../lib/scriptReply';
import { browserStepLabel, describeComputerArgs, describeComputerOutput, unwrapComputerArgs, userStopped } from '../../lib/computerStep';

interface ToolBlockProps {
  tool: string;
  args?: any;
  summary?: string;
  success?: boolean;
  output?: string;
}

export type ToolKind = 'read' | 'wrote' | 'edited' | 'searched' | 'ran' | 'unity' | 'computer' | 'browser' | 'script' | 'planned' | 'web' | 'other';

// Claude Code built-ins plus the old MCP names still found in stored chats.
const KIND: Record<string, ToolKind> = {
  Read: 'read', read_file: 'read', NotebookRead: 'read',
  Write: 'wrote', write_file: 'wrote',
  Edit: 'edited', MultiEdit: 'edited', NotebookEdit: 'edited',
  Glob: 'searched', Grep: 'searched', search_in_project: 'searched', find_files: 'searched', list_directory: 'searched',
  Bash: 'ran',
  TodoWrite: 'planned',
  WebSearch: 'web', WebFetch: 'web',
};

export const toolKind = (tool: string): ToolKind =>
  KIND[tool] ?? (isScriptTool(tool) ? 'script' : browserStepLabel(tool) !== null ? 'browser' : tool.startsWith('mcp__gamachineComputer__') || tool.startsWith('computer_') ? 'computer' : /^mcp__[^_]*unity/i.test(tool) ? 'unity' : 'other');

/** The file or thing a step acted on: its path argument first, then the stream's summary. */
export const toolTarget = (tc: { args?: any; summary?: string }): string | null => {
  const a = tc.args && typeof tc.args === 'object' ? tc.args : null;
  for (const k of ['file_path', 'path', 'notebook_path']) {
    if (a && typeof a[k] === 'string' && a[k]) return a[k];
  }
  return null;
};

/** The picture a finished step opened to look at (Claude's Read, Codex's view_image). */
export const lookedAt = (tc: { tool: string; args?: any; success?: boolean }): string | null => {
  if (tc.success !== true) return null;
  // Codex and agy put a server's tool and its arguments inside one call of their own.
  const outer = asObject(tc.args);
  const inner = outer.tool ?? outer.ToolName;
  const wrapped = typeof inner === 'string' && /^(?:mcpToolCall|call_mcp_tool|mcp_tool)$/.test(tc.tool);
  const given = wrapped ? outer.arguments ?? outer.Arguments : tc.args;
  const tool = wrapped ? inner as string : tc.tool;
  const path = toolTarget({ args: typeof given === 'string' ? readJson(given).value : given });
  return picturePath(path) && (toolKind(tool) === 'read' || /(?:^|[_.])(?:view_image|view_file)$/.test(tool)) ? path : null;
};

/**
 * One step of a turn (mockup `.tool-steps li`): the verb, then what it acted on. A click opens
 * the recorded parameters and output, as the old chip did.
 */
export const ToolBlock = ({ tool, args, summary, success, output }: ToolBlockProps) => {
  const [open, setOpen] = useState(false);
  const { t } = useLang();
  const toolKindOf = toolKind(tool);
  // Browser steps render as computer steps; a script step keeps the Unity verb it always had.
  const kind = toolKindOf === 'browser' ? 'computer' : toolKindOf === 'script' ? 'unity' : toolKindOf;
  const isSuccess = success ?? true;
  const stopped = success === false && userStopped(tool, output);
  const unityName = tool.replace('mcp__unityMCP__', '').replace('mcp__', '');
  const unwrappedArgs = kind === 'computer' ? unwrapComputerArgs(args) : null;
  const computerName = tool.replace(/^mcp__gamachineComputer__/, '').replace(/^computer_/, '');
  const steps = unwrappedArgs && typeof unwrappedArgs === 'object' && 'steps' in unwrappedArgs ? unwrappedArgs.steps : null;
  const browserLabel = browserStepLabel(tool);
  const target = browserLabel !== null ? browserLabel : kind === 'computer'
    ? computerName + (computerName === 'run_steps' && Array.isArray(steps) ? ' · ' + t('tool.cu.stepsCount', { n: steps.length }) : '')
    : toolTarget({ args, summary }) || summary || (kind === 'unity' || kind === 'other' ? unityName : tool);
  const hasArgs = args != null && (typeof args !== 'object' || Object.keys(args).length > 0);
  const hasOutput = !!(output && output.trim());
  const computerArgs = kind === 'computer' && hasArgs ? describeComputerArgs(tool, args) : null;
  const computerOutput = kind === 'computer' && hasOutput ? describeComputerOutput(output) : null;
  const rawBlocks = open && <>
    {hasArgs && (
      <div>
        <p className="tool-out-k">{t('tool.params')}</p>
        <pre>{stripBidi(JSON.stringify(args, null, 2) ?? '')}</pre>
      </div>
    )}
    {hasOutput && (
      <div>
        <p className="tool-out-k">{t('tool.output')}</p>
        <pre>{stripBidi(output ?? '')}</pre>
      </div>
    )}
  </>;

  return (
    <li className="tool-step" data-failed={(!isSuccess && !stopped) || undefined} data-stopped={stopped || undefined}>
      <button type="button" className="tool-step-btn" aria-expanded={open} onClick={() => setOpen(v => !v)}>
        <span className="tool-verb">{t(`tool.verb.${kind}` as any)}</span>
        <code className="tool-target">{stripBidi(String(target))}</code>
        {stopped
          ? <span className="tool-stopped">{t('tool.verb.stopped')}</span>
          : !isSuccess && <span className="tool-fail">{t('tool.verb.failed')}</span>}
      </button>
      {open && (
        <div className="tool-out custom-scrollbar">
          {!hasArgs && !hasOutput ? (
            <p className="tool-out-k">{t('tool.noDetail')}</p>
          ) : kind === 'computer' ? (
            <>
              {computerArgs && (
                <div>
                  <p className="tool-out-k">{t('tool.params')}</p>
                  <p className="tool-cu-meta">{stripBidi(computerArgs.meta.join(' · '))}</p>
                  {!!computerArgs.steps.length && (
                    <ol className="tool-cu-steps">
                      {computerArgs.steps.map((step, index) => <li key={index}>{stripBidi(step)}</li>)}
                    </ol>
                  )}
                </div>
              )}
              {computerOutput && (
                <div>
                  <p className="tool-out-k">{t('tool.output')}</p>
                  <p className="tool-cu-result">
                    {t('tool.cu.ran', { n: computerOutput.executed, t: computerOutput.total })}
                    {computerOutput.stopped ? ' · ' + t('tool.cu.stopped')
                      : computerOutput.failedStep != null ? ' · ' + t('tool.cu.failedAt', { n: computerOutput.failedStep + 1 }) : ''}
                  </p>
                  {!!computerOutput.steps.length && (
                    <ol className="tool-cu-steps">
                      {computerOutput.steps.map((step, index) => (
                        <li key={index} data-ok={step.ok}>{step.ok ? '✓ ' : '✗ '}{stripBidi(step.message)}</li>
                      ))}
                    </ol>
                  )}
                </div>
              )}
              {!computerOutput && hasOutput && (
                <div>
                  <p className="tool-out-k">{t('tool.output')}</p>
                  <pre>{stripBidi(output ?? '')}</pre>
                </div>
              )}
              <details className="tool-raw">
                <summary>{t('tool.raw')}</summary>
                {rawBlocks}
              </details>
            </>
          ) : rawBlocks}
        </div>
      )}
    </li>
  );
};
