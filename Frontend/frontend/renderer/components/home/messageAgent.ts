import { chipModelName, CLI_GROUPS, CLOUD_PROVIDER_META, type ModelItem } from './providerGroups';
import type { AvailableModels } from './types';
import { shortModelId, stripBidi } from '../../lib/modelText';

export type MessageModelCatalog = AvailableModels & { dynamic?: Record<string, ModelItem[]> };

export interface MessageAgent {
  /** Agent display name, as the model selector shows it ("Codex", "OpenCode"). */
  name: string;
  /** `ModelAvatar` brand key. */
  brand: string;
  /** Catalog display name, or the short recorded id when the catalog has no entry. */
  model: string | null;
}

// API providers the selector's cloud groups do not list.
const EXTRA_API_LABELS: Record<string, string> = { openrouter: 'OpenRouter', ollama: 'Ollama' };

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/**
 * The agent that wrote an assistant message, from the message's own stored
 * `provider`/`model` (Burak, 27 Sep 2026). Null when the message has none: a
 * row stored before the columns existed must show no model rather than the
 * chat's current one, which is what relabelled OpenCode answers as Codex.
 *
 * `provider` is the backend's agent family, which is the selector group's
 * `availKey` for CLIs and `api-<provider_type>` for API loops.
 */
export const messageAgent = (
  provider?: string | null, model?: string | null, catalog?: MessageModelCatalog,
): MessageAgent | null => {
  const p = (provider || '').toLowerCase();
  if (!p) return null;
  let name: string;
  let brand: string;
  let row: { name: string } | undefined;
  if (p.startsWith('api-')) {
    const key = p.slice(4);
    name = CLOUD_PROVIDER_META[key]?.label || EXTRA_API_LABELS[key] || capitalize(key);
    brand = key;
    if (model && key === 'ollama') {
      row = catalog?.local?.find(m => m.id === model);
    } else if (model) {
      row = catalog?.cloud?.find(m => m.provider === key && m.id === model);
      if (!row && key === 'openrouter') row = catalog?.cloud?.find(m => m.openrouter_id === model);
    }
  } else {
    const group = CLI_GROUPS.find(g => g.availKey === p);
    name = group?.label || capitalize(p);
    brand = group?.brand || p;
    if (model && group) {
      if (group.dynamic) row = catalog?.dynamic?.[group.dynamic]?.find(m => m.id === model);
      if (!row && group.matches(model)) row = catalog?.subscription?.find(m => m.id === model);
    }
  }
  // Sanitised because this is a label: model ids come from provider
  // catalogues, and a directional override would reorder the name the user
  // reads while the stored id stays what it is.
  const label = row && chipModelName(stripBidi(row.name), p === 'claude' || p === 'api-anthropic');
  return { name: stripBidi(name), brand, model: label || (model ? stripBidi(shortModelId(model)) : null) };
};
