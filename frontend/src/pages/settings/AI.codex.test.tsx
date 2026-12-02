// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SettingsAIPanel } from './AI'

const mocks = vi.hoisted(() => ({
  settings: { data: null as Record<string, unknown> | null },
  saveAiSettings: vi.fn(),
}))

vi.mock('@/lib/useSharedQueries', () => ({
  useSettings: () => mocks.settings,
}))

vi.mock('@/lib/api', () => ({
  api: {
    saveAiSettings: mocks.saveAiSettings,
    clearAiSettings: vi.fn(),
    strategyAiTest: vi.fn(),
  },
}))

const makeSettings = (codexModel: string, effort: string) => ({
  mode: 'none',
  tickflow_api_key_masked: '',
  has_tickflow_key: false,
  tier_label: '',
  current_endpoint: '',
  probe_log: [],
  missing_caps: [],
  extras_caps: [],
  onboarding_completed: true,
  ai_provider: 'codex_cli',
  ai_base_url: '',
  ai_api_key_masked: '',
  has_ai_key: false,
  ai_configured: true,
  ai_model: codexModel,
  ai_openai_model: '',
  ai_reasoning_effort: '',
  ai_codex_model: codexModel,
  ai_codex_reasoning_effort: effort,
  ai_codex_command: 'codex',
  ai_user_agent: '',
  ai_max_output_tokens: 16384,
  ai_context_window: 128000,
})

let host: HTMLDivElement
let root: Root
let queryClient: QueryClient

const renderPanel = async () => {
  await act(async () => {
    root.render(
      <QueryClientProvider client={queryClient}>
        <SettingsAIPanel />
      </QueryClientProvider>,
    )
  })
}

const clickPreset = async (label: string) => {
  const button = [...host.querySelectorAll('button')].find(item => item.textContent?.includes(label))
  if (!button) throw new Error(`Could not find preset button: ${label}`)
  await act(async () => button.click())
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  mocks.settings.data = makeSettings('gpt-6.1-sol', 'xhigh')
  mocks.saveAiSettings.mockReset().mockImplementation(async (payload: Record<string, unknown>) => ({
    ok: true,
    ai_provider: payload.provider,
    ai_model: payload.model,
    ai_codex_model: payload.model,
    ai_codex_reasoning_effort: payload.codex_reasoning_effort,
    ai_codex_command: payload.codex_command,
    ai_configured: true,
  }))
  queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  queryClient.clear()
  host.remove()
})

describe('Codex CLI model settings', () => {
  it('offers only the two 6.2 max models and makes legacy migration explicit until saved', async () => {
    await renderPanel()

    const select = host.querySelector('select')!
    expect([...select.options].map(option => option.textContent)).toEqual([
      'GPT-6.2 Astra · 最大',
      'GPT-6.2 Sol · 最大（默认）',
    ])
    expect(select.value).toBe('gpt-6.2-sol:max')
    expect(host.textContent).toContain('原配置为 gpt-6.1-sol · 极高，当前草稿为 gpt-6.2-sol · 最大')

    const saveButton = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('保存配置'))!
    await act(async () => saveButton.click())

    expect(mocks.saveAiSettings).toHaveBeenCalledWith(expect.objectContaining({
      provider: 'codex_cli',
      model: 'gpt-6.2-sol',
      codex_reasoning_effort: 'max',
    }))
  })

  it('preserves an Astra choice across provider presets and saves Astra max independently', async () => {
    mocks.settings.data = makeSettings('gpt-6.2-astra', 'xhigh')
    await renderPanel()

    const select = host.querySelector('select')!
    expect(select.value).toBe('gpt-6.2-astra:max')
    expect(host.textContent).toContain('原配置为 gpt-6.2-astra · 极高，当前草稿为 gpt-6.2-astra · 最大')

    await clickPreset('OpenAI')
    expect(host.querySelector<HTMLInputElement>('input[placeholder="输入模型名称"]')?.value).toBe('gpt-5.5')
    await clickPreset('Codex CLI')
    expect(host.querySelector('select')?.value).toBe('gpt-6.2-astra:max')

    const saveButton = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('保存配置'))!
    await act(async () => saveButton.click())

    expect(mocks.saveAiSettings).toHaveBeenCalledWith(expect.objectContaining({
      provider: 'codex_cli',
      model: 'gpt-6.2-astra',
      codex_reasoning_effort: 'max',
    }))
  })
})
