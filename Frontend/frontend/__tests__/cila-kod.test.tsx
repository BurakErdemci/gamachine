import React from 'react'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import axios from 'axios'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, expect, it, vi } from 'vitest'
import { ControlPanel } from '../renderer/components/home/ControlPanel'
import { ModelSelector } from '../renderer/components/home/ModelSelector'
import { messageAgent } from '../renderer/components/home/messageAgent'
import { ProfileView } from '../renderer/components/home/ProfileView'
import { TerminalPanel } from '../renderer/components/home/TerminalPanel'
import { AnimatedChatInput } from '../renderer/components/ui/animated-ai-chat'
import { aktifDilAyarla, ceviriUygula, LangContext } from '../renderer/lib/i18n'
import { normalizeProfileStats } from '../renderer/lib/profileStats'
import { FULL } from './fixtures/profileStats'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function renderThinking(onTitleClick = vi.fn()) {
  render(<>
    <button type="button" onClick={onTitleClick}>Sohbet başlığı</button>
    <ControlPanel
      thinkingLevel="medium"
      setThinkingLevel={vi.fn()}
      effortCaps={{ levels: ['low', 'medium', 'high'] }}
      activeConvId={1}
      compactConversation={async () => {}}
      isCompacting={false}
    />
  </>)
  const trigger = screen.getByRole('button', { name: /^Düşünme:/ })
  fireEvent.click(trigger)
  expect(trigger.getAttribute('aria-expanded')).toBe('true')
  return trigger
}

it('closes thinking on Escape and returns focus to its trigger', () => {
  const trigger = renderThinking()
  const choice = document.querySelector<HTMLButtonElement>('.strip-effort .seg-btn')!
  choice.focus()
  fireEvent.keyDown(choice, { key: 'Escape' })
  expect(trigger.getAttribute('aria-expanded')).toBe('false')
  expect(document.activeElement).toBe(trigger)
})

it('dismisses thinking when the chat title is clicked', () => {
  const onTitleClick = vi.fn()
  const trigger = renderThinking(onTitleClick)
  fireEvent.click(screen.getByRole('button', { name: 'Sohbet başlığı' }))
  expect(trigger.getAttribute('aria-expanded')).toBe('false')
  expect(onTitleClick).toHaveBeenCalledOnce()
})

it('switches from thinking to Add & chat and back', () => {
  const thinking = renderThinking()
  const more = screen.getByRole('button', { name: 'Ekle ve sohbet' })
  fireEvent.click(more)
  expect(thinking.getAttribute('aria-expanded')).toBe('false')
  expect(more.getAttribute('aria-expanded')).toBe('true')
  fireEvent.click(thinking)
  expect(more.getAttribute('aria-expanded')).toBe('false')
  expect(thinking.getAttribute('aria-expanded')).toBe('true')
})

it('translates the thinking heading and group name into Turkish', () => {
  renderThinking()
  expect(screen.getByRole('group', { name: 'Düşünme' })).toBeTruthy()
  expect(document.querySelector('.strip-effort .strip-pop-k')?.textContent).toBe('Düşünme')
})

it('names the send button in the composer language', () => {
  const composer = <AnimatedChatInput value="Merhaba" setValue={vi.fn()} onSendMessage={vi.fn()} isLoading={false} />
  const { rerender } = render(composer)
  expect(screen.getByRole('button', { name: 'Gönder' })).toBeTruthy()
  aktifDilAyarla('en')
  rerender(React.cloneElement(composer))
  expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
})

it.each([
  ['tr', 'Bağlı', 'Bağlı değil'],
  ['en', 'Online', 'Offline'],
] as const)('translates the drawer connection states in %s', async (lang, online, offline) => {
  vi.spyOn(axios, 'get').mockImplementation(async url => ({
    data: url.endsWith('/mcp/unity/status') ? { status: 'stopped' } : {},
  }))
  render(
    <LangContext.Provider value={{ lang, setLang: vi.fn(), t: (key, values) => ceviriUygula(lang, key, values) }}>
      <TerminalPanel id="cila" isOpen onClose={vi.fn()} apiUrl="http://localhost:8000"
        workspacePath="/ws" tabRequest={{ tab: 'baglantilar' }} />
    </LangContext.Provider>,
  )
  expect((await screen.findByText(online)).closest('.connection-row')?.textContent).toContain('Backend API')
  expect((await screen.findByText(offline)).closest('.connection-row')?.textContent).toContain('Unity MCP')
})

const modelCatalog = {
  cloud: [
    { id: 'claude-opus-5-5', name: 'Anthropic: Claude Opus 5.5', provider: 'anthropic', openrouter_id: 'anthropic/claude-opus-5.5' },
    { id: 'api-only-model', name: 'API Only', provider: 'anthropic' },
  ],
  local: [{ id: 'llama:8b', name: 'Llama 8B', provider: 'ollama' }],
  subscription: [{ id: 'claude-opus-5-5', name: 'Claude Opus 5.5 (CLI)', provider: 'subscription' }],
  dynamic: { opencode: [{ id: 'opencode:opencode/big-pickle', name: 'Big Pickle' }] },
}

it('looks up model names in the recorded provider catalog and preserves unknown labels', () => {
  const label = (provider: string, id: string) => messageAgent(provider, id, modelCatalog)?.model
  expect(label('claude', 'claude-opus-5-5')).toBe('Opus 5.5')
  expect(label('api-anthropic', 'claude-opus-5-5')).toBe('Anthropic: Claude Opus 5.5')
  expect(label('api-openrouter', 'anthropic/claude-opus-5.5')).toBe('Anthropic: Claude Opus 5.5')
  expect(label('api-ollama', 'llama:8b')).toBe('Llama 8B')
  expect(label('opencode', 'opencode:opencode/big-pickle')).toBe('Big Pickle')
  expect(label('claude', 'api-only-model')).toBe('api-only-model')
  expect(label('opencode', 'opencode:vendor/unlisted')).toBe('unlisted')
})

it('shows the same catalog name in the profile favourite', () => {
  render(<ProfileView open onClose={vi.fn()} data={normalizeProfileStats(FULL)} range="6m"
    onRangeChange={vi.fn()} modelCatalog={modelCatalog} />)
  expect(document.querySelector('.pf-fav-name')?.textContent).toBe('Opus 5.5')
})

const workspaceCss = readFileSync(resolve(__dirname, '../renderer/styles/gm/workspace.css'), 'utf8')

it('gives the drawer status only the width left after the tabs and controls', () => {
  const tabs = workspaceCss.match(/\.term-bar > \.term-tabs\s*\{([^}]*)\}/)?.[1]
  const status = workspaceCss.match(/\.term-bar > \.term-last\s*\{([^}]*)\}/)?.[1]
  expect(tabs).toMatch(/flex:\s*0 1 auto/)
  expect(status).toMatch(/flex:\s*1 1 0px/)
})

it('keeps each drawer tab label on one line when the tab strip scrolls', () => {
  const tab = workspaceCss.match(/\.term-tab\s*\{([^}]*)\}/)?.[1]
  expect(tab).toMatch(/white-space:\s*nowrap/)
})

async function renderModelMenu() {
  const subscription = [
    { id: 'claude-opus-5-5', name: 'Claude Opus 5.5 (CLI)', provider: 'subscription' },
    { id: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5 (CLI)', provider: 'subscription', disabled: true },
  ]
  render(<ModelSelector
    aiConfig={{ provider_type: 'subscription', model_name: 'claude-opus-5-5', api_key: '', thinking_level: 'medium' }}
    setAiConfig={vi.fn()}
    availableModels={{
      cloud: [],
      local: [],
      subscription,
    }}
    providersWithKeys={[]}
    effectiveProvider="subscription"
    displayModelName="Claude Opus 5.5 (CLI)"
    isModelDropdownOpen
    setIsModelDropdownOpen={vi.fn()}
    modelOrToggles={{}}
    setModelOrToggles={vi.fn()}
    user={{ id: 1, name: 'Tester', sessionToken: 't' }}
    fetchAvailableModels={vi.fn()}
    setShowSettings={vi.fn()}
    API="http://test"
    axios={{ get: vi.fn(async () => ({ data: { claude: { installed: true, loggedIn: true } } })) }}
    showToast={vi.fn()}
  />)
  await act(async () => {})
}

it('omits the repeated CLI suffix from both regular and locked Claude Code rows', async () => {
  await renderModelMenu()
  const pane = within(screen.getByTestId('mm-pane'))
  expect(pane.getByRole('option', { name: 'Claude Opus 5.5' })).toBeTruthy()
  expect(pane.getByRole('option', { name: /^Claude Sonnet 5\.5/ }).querySelector('.model-opt-name')?.textContent)
    .toBe('Claude Sonnet 5.5')
})

it('keeps the CLI suffix in standalone search results', async () => {
  await renderModelMenu()
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Opus' } })
  expect(screen.getByRole('option', { name: 'Claude Opus 5.5 (CLI)' })).toBeTruthy()
})
