export const ALLOWED_INVOKE_CHANNELS = new Set([
  'get-backend-base-url',
  'open-file-dialog',
  'open-video-dialog',
  'open-folder-dialog',
  'read-directory',
  'read-file',
  'read-model-file',
  'read-image-file',
  'git-status',
  'git-original',
  'write-file',
  'file-exists',
  'create-file',
  'create-folder',
  'rename-entry',
  'delete-entry',
  'move-entry',
  'app-token-get',
  'approval-mode-set',
  'subagent-say',
  'subagent-continue',
  'app-zoom-set',
  'ui-language-set',
  'backend-workspace-path',
  'host-workspace-path',
  'path-exists',
  'delete-file',
  'terminal-spawn',
  'cli-login-spawn',
  'cli-login-kill',
  'terminal-write',
  'terminal-resize',
  'notify',
  'remote-control',
  'team-link',
  'computer-use',
  'computer-use-live',
  'profile-reset',
  'workspace-info',
  'open-unity-hub',
  'authorize-workspace',
  'browser-live',
  'connectors',
  'hub-list-editors',
  'hub-list-templates',
  'hub-create-project',
  'hub-cancel-create',
  'hub-install-catalog',
  'hub-install-plan',
  'hub-install-start',
  'hub-install-cancel',
  'hub-open-project',
  'hub-pick-parent-dir',
  'workspace-trash',
])

export const PRELOAD_ONLY_CHANNELS = new Set(['register-dropped-folder'])

export function assertRegistrableChannel(channel: string): void {
  if (!PRELOAD_ONLY_CHANNELS.has(channel)) assertAllowedInvokeChannel(channel)
}

export function assertAllowedInvokeChannel(channel: string): void {
  if (!ALLOWED_INVOKE_CHANNELS.has(channel)) {
    throw new Error(`IPC channel izinsiz: ${channel}`)
  }
}
