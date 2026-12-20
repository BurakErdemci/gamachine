import { existsSync } from 'fs'
import { posix } from 'path'

export const WINDOWS_LOGIN_CMDS = Object.freeze({
  cursor: 'agent login',
  copilot: 'copilot login',
  codex: 'codex login',
  opencode: 'opencode auth login',
  claude: 'claude auth login',
  agy: 'agy login',
  kimi: 'kimi',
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

export function buildLoginSpawn(platform: NodeJS.Platform, family: unknown, env: NodeJS.ProcessEnv) {
  if (platform !== 'win32' && platform !== 'darwin') return null
  const isWin = platform === 'win32'
  const commands = isWin ? WINDOWS_LOGIN_CMDS : MAC_LOGIN_CMDS
  if (typeof family !== 'string' || !Object.prototype.hasOwnProperty.call(commands, family)) return null

  const command = commands[family as keyof typeof commands]
  const loginEnv = { ...env }
  const prefix = env.GAMACHINE_CLI_PREFIX
  const dirs = [env.GAMACHINE_NODE_DIR, prefix && (isWin ? prefix : posix.join(prefix, 'bin'))].filter(Boolean)
  if (dirs.length) {
    const pathKey = (isWin && Object.keys(env).find(key => key.toUpperCase() === 'PATH')) || 'PATH'
    loginEnv[pathKey] = [...dirs, env[pathKey]].filter(Boolean).join(isWin ? ';' : ':')
  }

  return {
    file: terminalShell(platform, env),
    args: isWin ? ['-NoLogo', '-NoProfile', '-Command', command] : ['-lc', `${MAC_CLI_PATH}; ${command}`],
    env: loginEnv,
  }
}
