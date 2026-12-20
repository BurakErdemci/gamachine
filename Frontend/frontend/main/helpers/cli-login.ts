import { execFileSync } from 'child_process'
import { existsSync } from 'fs'
import { posix, win32 } from 'path'

export const WINDOWS_LOGIN_CMDS = Object.freeze({
  cursor: 'agent login',
  copilot: 'copilot login',
  codex: 'codex login',
  opencode: 'opencode auth login',
  claude: 'claude auth login',
  agy: 'agy login',
  kimi: 'kimi login',
})

export const MAC_LOGIN_CMDS = Object.freeze({
  ...WINDOWS_LOGIN_CMDS,
  cursor: 'cursor-agent login',
})

export const MAC_CLI_PATH = 'export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$HOME/.claude/bin:$HOME/.volta/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"'

export function terminalShell(platform: NodeJS.Platform, env: NodeJS.ProcessEnv): string {
  if (platform === 'win32') return 'powershell.exe'
  const shell = env.SHELL || '/bin/zsh'
  if (shell.startsWith('/')) return shell
  return ['/bin/zsh', '/usr/bin/zsh', '/bin/bash', '/usr/bin/bash', '/bin/sh'].find(existsSync) ?? shell
}

export function readWindowsLoginPath(): string {
  // Use the live, expanded registry values so installers can update PATH
  // without an Electron restart. A failed read leaves the inherited PATH usable.
  const readPath = '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; ' +
    "[Environment]::GetEnvironmentVariable('Path', 'Machine'); " +
    "[Environment]::GetEnvironmentVariable('Path', 'User')"
  try {
    return execFileSync('powershell.exe', ['-NoLogo', '-NoProfile', '-NonInteractive', '-Command', readPath], {
      encoding: 'utf8', windowsHide: true, timeout: 2000, stdio: ['ignore', 'pipe', 'ignore'],
    }).split(/\r?\n/).filter(Boolean).join(';')
  } catch {
    return ''
  }
}

// Login shell profiles can reorder PATH. Apply the same precedence again after
// the profile and the common macOS export have made their additions.
const MAC_LOGIN_PATH_ORDER = `export PATH="$(/usr/bin/awk 'BEGIN {
  prefix = ENVIRON["GAMACHINE_CLI_PREFIX"]
  if (prefix != "") prefix = (key(prefix) == "/" ? "/bin" : key(prefix) "/bin")
  node = ENVIRON["GAMACHINE_NODE_DIR"]
  count = split(ENVIRON["PATH"], dirs, ":")
  path = prefix
  for (i = 1; i <= count; i++) {
    if (dirs[i] != "" && key(dirs[i]) != key(prefix) && key(dirs[i]) != key(node))
      path = path (path == "" ? "" : ":") dirs[i]
  }
  if (node != "" && key(node) != key(prefix)) path = path (path == "" ? "" : ":") node
  print path
}
function key(dir) {
  if (dir == "") return ""
  sub(/\\/+$/, "", dir)
  return dir == "" ? "/" : dir
}')"`

export function buildLoginSpawn(
  platform: NodeJS.Platform,
  family: unknown,
  env: NodeJS.ProcessEnv,
  readRegistryPath?: () => string,
) {
  if (platform !== 'win32' && platform !== 'darwin') return null
  const isWin = platform === 'win32'
  const commands = isWin ? WINDOWS_LOGIN_CMDS : MAC_LOGIN_CMDS
  if (typeof family !== 'string' || !Object.prototype.hasOwnProperty.call(commands, family)) return null

  const command = commands[family as keyof typeof commands]
  const loginEnv = { ...env }
  const prefix = env.GAMACHINE_CLI_PREFIX
  const prefixBin = prefix && (isWin ? prefix : posix.join(prefix, 'bin'))
  const node = env.GAMACHINE_NODE_DIR
  const registry = isWin ? readRegistryPath?.() : undefined
  if (prefixBin || node || registry) {
    const separator = isWin ? ';' : ':'
    const pathKey = (isWin && Object.keys(env).find(key => key.toUpperCase() === 'PATH')) || 'PATH'
    const key = (dir: string) => isWin
      ? win32.normalize(dir).replace(/\\+$/, '').toLowerCase()
      : posix.normalize(dir).replace(/\/+$/, '')
    // Reserve the bundled Node's place at the end even when the inherited
    // environment already has it earlier.
    const seen = new Set<string>(node ? [key(node)] : [])
    const current = [registry, env[pathKey]].filter(Boolean).join(separator).split(separator)
      .map(dir => isWin ? dir.trim().replace(/^"|"$/g, '') : dir)
      .filter(dir => {
        if (!dir || seen.has(key(dir))) return false
        seen.add(key(dir))
        return true
      })
    const middle = prefixBin ? current.filter(dir => key(dir) !== key(prefixBin)) : current
    loginEnv[pathKey] = [prefixBin, ...middle, (prefixBin && node && key(node) === key(prefixBin)) ? undefined : node]
      .filter(Boolean).join(separator)
  }

  return {
    file: terminalShell(platform, env),
    args: isWin
      ? ['-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', command]
      : ['-lc', [MAC_CLI_PATH, prefixBin || node ? MAC_LOGIN_PATH_ORDER : '', command].filter(Boolean).join('; ')],
    env: loginEnv,
  }
}

export function watchLoginRenderer(sender: Pick<NodeJS.EventEmitter, 'on' | 'once'>, onLost: () => void) {
  sender.once('destroyed', onLost)
  sender.on('render-process-gone', onLost)
  sender.on('did-start-navigation', (
    details: { isMainFrame?: boolean; isSameDocument?: boolean },
    _url: string, isInPlace: boolean, isMainFrame: boolean,
  ) => {
    if ((details.isMainFrame ?? isMainFrame) && !(details.isSameDocument ?? isInPlace)) onLost()
  })
}
