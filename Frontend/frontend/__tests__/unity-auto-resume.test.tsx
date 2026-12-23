import React from 'react';
import axios from 'axios';
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

import { UnityPage, UnitySettingsAPI } from '../renderer/components/home/settings/SettingsPages';
import { UnityMcpToggle } from '../renderer/components/home/UnityMcpToggle';
import type { UserData } from '../renderer/components/home/types';
import { useAIConfig } from '../renderer/hooks/home/useAIConfig';
import { useFileSystem } from '../renderer/hooks/home/useFileSystem';
import { aktifDilAyarla } from '../renderer/lib/i18n';

const mocks = vi.hoisted(() => {
  const invoke = vi.fn();
  (window as any).ipc = { invoke };
  return { invoke, remote: false };
});
vi.mock('axios', () => ({ default: { get: vi.fn(), put: vi.fn(), post: vi.fn() } }));
vi.mock('../renderer/lib/remote/transport', async importOriginal => ({
  ...(await importOriginal<typeof import('../renderer/lib/remote/transport')>()),
  isRemotePage: () => mocks.remote,
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
  vi.useRealTimers();
  mocks.remote = false;
});

it.each([
  ['en', 'Connect to Unity by itself'],
  ['tr', "Unity'ye kendiliğinden bağlan"],
] as const)('shows and saves the Unity setting in %s', async (lang, label) => {
  aktifDilAyarla(lang);
  vi.mocked(axios.get).mockResolvedValue({ data: { enabled: true } });
  vi.mocked(axios.put).mockResolvedValue({ data: { enabled: false } });
  const saved = vi.fn();
  render(<UnitySettingsAPI.Provider value="http://backend">
    <UnityPage status="off" toggling={false} onToggle={vi.fn()} saved={saved} />
  </UnitySettingsAPI.Provider>);
  const setting = screen.getByRole('switch', { name: label });
  await waitFor(() => expect((setting as HTMLButtonElement).disabled).toBe(false));
  expect(setting.getAttribute('aria-checked')).toBe('true');
  fireEvent.click(setting);
  await waitFor(() => expect(setting.getAttribute('aria-checked')).toBe('false'));
  expect(axios.put).toHaveBeenCalledWith('http://backend/mcp/unity/auto-resume-setting', { enabled: false });
  expect(saved).toHaveBeenCalledOnce();
});

it('does not show or fetch the setting outside the desktop provider', () => {
  render(<UnityPage status="off" toggling={false} onToggle={vi.fn()} saved={vi.fn()} />);
  expect(screen.queryByTestId('unity-auto-resume-setting')).toBeNull();
  expect(axios.get).not.toHaveBeenCalled();
});

const api = 'http://backend';
const user = { id: 1, sessionToken: 'token' } as UserData;
const showToast = vi.fn();
const launch = vi.fn(async () => ({ opened: true as const }));
const launcher = { current: launch };
const post = vi.mocked(axios.post);

function ProjectSwitch() {
  const fs = useFileSystem(api, user, showToast);
  const ai = useAIConfig(api, user, showToast, fs.workspacePath, launcher, fs.savedWorkspacePath);
  return <>
    <button onClick={() => void fs.selectWorkspace('/host/A')}>A</button>
    <button onClick={() => void fs.selectWorkspace('/host/B')}>B</button>
    <UnityMcpToggle status={ai.unityMcpStatus} toggling={ai.unityMcpToggling}
      autoResuming={ai.unityAutoResuming} reason={ai.unityMcpReason} error={ai.unityMcpError}
      workspaceConnected={ai.unityWorkspaceConnected} editorOpen={ai.unityEditorOpen}
      attempt={ai.unityAttempt} onLaunchUnity={async () => (await launch()).opened} onToggle={ai.toggleUnityMcp} />
  </>;
}

function desktop() {
  mocks.invoke.mockImplementation(async (channel: string, path: string) => {
    if (channel === 'path-exists') return true;
    if (channel === 'read-directory') return [];
    if (channel === 'backend-workspace-path') return path.replace('/host/', '/backend/');
    return null;
  });
  vi.mocked(axios.get).mockResolvedValue({ data: { status: 'off', editor_open: false, workspace_active: false } });
}

const open = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const calls = () => post.mock.calls.map(([url]) => url.replace(api, ''));

it.each([
  ['en', 'You can open Unity whenever you like.'],
  ['tr', "Unity'yi istediğinde açabilirsin."],
] as const)('waits after the workspace save and sees an editor opened later in %s', async (lang, hint) => {
  vi.useFakeTimers();
  aktifDilAyarla(lang);
  desktop();
  let saved!: (value: { data: { status: string } }) => void;
  post.mockImplementationOnce(() => new Promise(resolve => { saved = resolve; }));
  post.mockResolvedValueOnce({ data: { status: 'started', generation: 7 } });
  render(<ProjectSwitch />);
  await act(async () => { open('A'); });
  expect(calls()).toEqual(['/save-workspace']);
  vi.mocked(axios.get).mockResolvedValue({
    data: { status: 'running', editor_open: false, workspace_active: true, auto_resuming: true, generation: 7 },
  });
  await act(async () => { saved({ data: { status: 'success' } }); });
  expect(calls()).toEqual(['/save-workspace', '/mcp/unity/auto-resume']);
  expect(post.mock.calls[1][1]).toMatchObject({ workspace_path: '/backend/A' });
  expect(screen.getByText(hint)).toBeTruthy();
  expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('true');
  expect(screen.queryByTestId('unity-launch')).toBeNull();
  expect(screen.queryByTestId('unity-journey')).toBeNull();
  vi.mocked(axios.get).mockResolvedValue({
    data: { status: 'connected', workspace_connected: true, editor_open: true, workspace_active: true,
      auto_resuming: true, generation: 7 },
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('connected');
  expect(screen.queryByText(hint)).toBeNull();
  expect(launch).not.toHaveBeenCalled();
  expect(showToast).not.toHaveBeenCalled();
});

it.each(['starting', 'off'])('turns the waiting switch off when the server reports %s', async processStatus => {
  desktop();
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockImplementationOnce(async () => {
    vi.mocked(axios.get).mockResolvedValue({
      data: { status: processStatus, editor_open: false, workspace_active: true, auto_resuming: true, generation: 7 },
    });
    return { data: { status: 'started', generation: 7 } };
  });
  post.mockResolvedValueOnce({ data: { status: 'stopped' } });
  render(<ProjectSwitch />);
  open('A');
  await waitFor(() => expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('starting'));
  fireEvent.click(screen.getByRole('switch'));
  await waitFor(() => expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('off'));
  expect(calls()).toEqual(['/save-workspace', '/mcp/unity/auto-resume', '/mcp/unity/toggle']);
  expect(post.mock.calls[2][1]).toMatchObject({ workspace_path: '/backend/A', enabled: false, generation: 7 });
  expect(launch).not.toHaveBeenCalled();
});

it('checks the new project while the previous project is still being turned off', async () => {
  desktop();
  let stopped!: (value: { data: { status: string } }) => void;
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockImplementationOnce(async () => {
    vi.mocked(axios.get).mockResolvedValue({
      data: { status: 'running', editor_open: false, workspace_active: true, auto_resuming: true, generation: 7 },
    });
    return { data: { status: 'started', generation: 7 } };
  });
  post.mockImplementationOnce(() => new Promise(resolve => { stopped = resolve; }));
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockResolvedValueOnce({ data: { status: 'skipped' } });
  render(<ProjectSwitch />);
  open('A');
  await waitFor(() => expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('running'));
  fireEvent.click(screen.getByRole('switch'));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3));
  vi.mocked(axios.get).mockResolvedValue({
    data: { status: 'off', editor_open: false, workspace_active: false, generation: 8 },
  });
  open('B');
  await waitFor(() => expect(post).toHaveBeenCalledTimes(5));
  expect(post.mock.calls[4][0]).toBe(api + '/mcp/unity/auto-resume');
  expect(post.mock.calls[4][1]).toMatchObject({ workspace_path: '/backend/B' });
  await act(async () => { stopped({ data: { status: 'stopped' } }); });
  expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('off');
});

it('ignores a late quiet start from the previous project', async () => {
  desktop();
  let resume!: (value: { data: { status: string; generation: number } }) => void;
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockImplementationOnce(() => new Promise(resolve => { resume = resolve; }));
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockResolvedValueOnce({ data: { status: 'skipped' } });
  render(<ProjectSwitch />);
  open('A');
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  open('B');
  await waitFor(() => expect(post).toHaveBeenCalledTimes(4));
  await act(async () => { resume({ data: { status: 'started', generation: 7 } }); });
  expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('off');
  expect(post.mock.calls[3][1]).toMatchObject({ workspace_path: '/backend/B' });
  expect(screen.queryByTestId('unity-journey')).toBeNull();
  expect(showToast).not.toHaveBeenCalled();
});

it.each(['refused', 'remote'])('opens a %s project quietly', async scenario => {
  desktop();
  mocks.remote = scenario === 'remote';
  post.mockResolvedValueOnce({ data: { status: 'success' } });
  post.mockResolvedValueOnce({ data: { status: 'skipped' } });
  render(<ProjectSwitch />);
  await act(async () => { open('A'); });
  expect(calls()).toEqual(scenario === 'remote' ? ['/save-workspace'] : ['/save-workspace', '/mcp/unity/auto-resume']);
  expect(screen.getByTestId('unity-bay').getAttribute('data-status')).toBe('off');
  expect(screen.queryByTestId('unity-journey')).toBeNull();
  expect(showToast).not.toHaveBeenCalled();
});
