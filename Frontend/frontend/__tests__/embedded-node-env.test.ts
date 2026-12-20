// @vitest-environment node
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import vm from 'node:vm'
import ts from 'typescript'
import { describe, expect, it, vi } from 'vitest'
import { terminalShell } from '../main/helpers/cli-login'

const require = createRequire(import.meta.url)
const source = readFileSync(new URL('../main/background.ts', import.meta.url), 'utf8')
const { load: parseYaml } = require('js-yaml')
const builderConfig = parseYaml(readFileSync(new URL('../electron-builder.yml', import.meta.url), 'utf8'))
const release = parseYaml(readFileSync(new URL('../../../.github/workflows/release.yml', import.meta.url), 'utf8'))
const envSource = source.slice(source.indexOf('function withManagedNodeEnv('), source.indexOf("handleSecure('terminal-spawn'"))

describe('embedded Node launch environment', () => {
  it.each([
    ['win32', true, true],
    ['darwin', true, true],
    ['win32', false, true],
    ['darwin', false, false],
  ] as const)('orders PATH for %s (packaged %s, bundled Node %s)', (platform, isPackaged, hasNode) => {
    const windows = platform === 'win32'
    const paths = windows ? path.win32 : path.posix
    const root = windows ? 'C:\\Gamachine test' : '/Gamachine test'
    const appPath = paths.join(root, 'Frontend', 'frontend')
    const resourcesPath = paths.join(root, 'resources')
    const userData = paths.join(root, 'user data')
    const system = paths.join(root, 'system-node')
    const prefix = paths.join(userData, 'cli', 'prefix')
    const cliBin = windows ? prefix : paths.join(prefix, 'bin')
    const runtime = isPackaged ? paths.join(resourcesPath, 'node') : paths.join(root, 'Backend', 'vendor', 'node')
    const nodeDir = windows ? runtime : paths.join(runtime, 'bin')
    const mkdirSync = vi.fn()
    const existsSync = vi.fn(() => hasNode)
    const env = {
      [windows ? 'Path' : 'PATH']: [hasNode ? nodeDir : system, system, cliBin].join(paths.delimiter),
      GAMACHINE_NODE_DIR: 'stale',
    }

    const result = vm.runInNewContext(ts.transpileModule(envSource + '\nwithManagedNodeEnv(env)', {}).outputText, {
      app: { isPackaged, getAppPath: () => appPath, getPath: () => userData },
      process: { platform, resourcesPath },
      fs: { mkdirSync, existsSync }, path: paths, env,
    })

    expect(result.GAMACHINE_NODE_DIR).toBe(hasNode ? nodeDir : undefined)
    expect(result.GAMACHINE_CLI_PREFIX).toBe(prefix)
    const keys = Object.keys(result).filter(key => key.toUpperCase() === 'PATH')
    expect(keys).toHaveLength(1)
    const entries = result[keys[0]].split(paths.delimiter)
    expect(entries[0]).toBe(cliBin)
    expect(entries.filter((entry: string) => entry === cliBin)).toHaveLength(1)
    expect(entries.indexOf(system)).toBeGreaterThan(0)
    if (hasNode) {
      expect(entries.at(-1)).toBe(nodeDir)
      expect(entries.filter((entry: string) => entry === nodeDir)).toHaveLength(1)
    }
    expect(existsSync).toHaveBeenCalledWith(paths.join(nodeDir, windows ? 'node.exe' : 'node'))
    expect(mkdirSync).toHaveBeenCalledWith(cliBin, { recursive: true })
  })

  it.each(['win32', 'darwin'])('spawns the %s terminal with its shell arguments', platform => {
    const start = source.indexOf("handleSecure('terminal-spawn'")
    const end = source.indexOf("handleSecure('terminal-write'", start)
    const terminalSource = source.slice(start, end)
    const spawn = vi.fn(() => ({ onData: vi.fn(), onExit: vi.fn() }))
    const withManagedNodeEnv = vi.fn(env => ({ ...env, GAMACHINE_CLI_PREFIX: 'test-prefix' }))
    const handleSecure = (_name: string, handler: (event: object, args: object) => unknown) =>
      handler({}, { id: 'test', cwd: '/work' })

    vm.runInNewContext(ts.transpileModule(terminalSource, {}).outputText, {
      handleSecure, process: { platform, env: { PATH: 'user-tools', HOME: '/home' } },
      fs: { existsSync: () => true }, isTrustedRoot: () => true, console: { log: vi.fn(), error: console.error },
      os: { userInfo: () => ({ username: 'test' }) },
      pty: { spawn }, ptyProcesses: new Map(), withManagedNodeEnv, terminalShell,
    })

    const shell = platform === 'win32' ? 'powershell.exe' : '/bin/zsh'
    const args = platform === 'win32' ? ['-ExecutionPolicy', 'Bypass'] : []
    expect(spawn).toHaveBeenCalledWith(shell, args, expect.objectContaining({
      env: expect.objectContaining({ PATH: 'user-tools', GAMACHINE_CLI_PREFIX: 'test-prefix' }),
    }))
    expect(withManagedNodeEnv).toHaveBeenCalledOnce()
  })

  it('passes the managed environment to the backend process', () => {
    expect(/pyBackendProcess = spawn\([^]*?env: withManagedNodeEnv\(\{/.test(source)).toBe(true)
  })
})

describe('embedded Node packaging gate', () => {
  it.each([
    ['win32', 'node.exe', 'node_modules/npm/bin/npm-cli.js', '--platform win32 --arch x64'],
    ['darwin', 'bin/node', 'lib/node_modules/npm/bin/npm-cli.js', '--platform darwin --arch arm64'],
  ])('requires the complete %s runtime before packing', (electronPlatformName, binary, npm, fetchArgs) => {
    expect(builderConfig.beforePack).toBe('scripts/sign-mac-nested.js')
    const { beforePack } = require(path.resolve(__dirname, '..', builderConfig.beforePack))
    const projectDir = path.resolve('sample', 'Frontend', 'frontend')
    const runtime = path.resolve(projectDir, '../../Backend/vendor/node')
    const context = { electronPlatformName, packager: { projectDir } }
    const expected = [binary, npm, 'LICENSE'].map(file => path.join(runtime, file))
    for (const missing of expected) {
      const statSync = vi.fn((file: string) =>
        file === missing ? undefined : { isFile: () => expected.includes(file) })
      expect(() => beforePack(context, { fs: { statSync } })).toThrow(fetchArgs)
    }
    const statSync = vi.fn((file: string) => ({ isFile: () => expected.includes(file) }))
    expect(() => beforePack(context, { fs: { statSync } })).not.toThrow()
    expect(statSync.mock.calls.map(([file]) => file)).toEqual(expected)
  })
})


interface WorkflowStep {
  if?: string
  run?: string
  'continue-on-error'?: boolean
}

function findNodeFetch(steps: WorkflowStep[], platform: string, arch: string) {
  const command = 'python scripts/fetch_node.py --platform ' + platform + ' --arch ' + arch
  return steps.findIndex(step => step.run?.split('\n').some(line => line.trim() === command))
}

describe('release runtime inputs', () => {
  it.each([
    ['Windows', 'win32', 'x64'],
    ['macOS', 'darwin', 'arm64'],
  ])('requires the pinned Node fetch before the %s build', (runner, platform, arch) => {
    const steps: WorkflowStep[] = release.jobs.build.steps
    const runnerSteps = steps.filter(step => step.if === `runner.os == '${runner}'`)
    const fetch = findNodeFetch(runnerSteps, platform, arch)
    const build = runnerSteps.findIndex(step => step.run?.includes('npm run build'))
    expect(fetch).toBeGreaterThanOrEqual(0)
    expect(build).toBeGreaterThan(fetch)
    expect(runnerSteps[fetch]['continue-on-error']).not.toBe(true)

    const removed = runnerSteps.filter((_, index) => index !== fetch)
    expect(findNodeFetch(removed, platform, arch)).toBe(-1)
    const commented = runnerSteps.map((step, index) =>
      index === fetch ? { ...step, run: '# ' + step.run + '\necho skipped' } : step)
    expect(findNodeFetch(commented, platform, arch)).toBe(-1)
  })

  it('copies the Node distribution into resources on both platforms', () => {
    expect(builderConfig.extraResources).toContainEqual({
      from: '../../Backend/vendor/node', to: 'node', filter: ['**/*'],
    })
  })
})
