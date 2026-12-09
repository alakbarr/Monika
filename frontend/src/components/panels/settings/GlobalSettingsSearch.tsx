import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowRight, KeyRound, Search, SlidersHorizontal, X } from 'lucide-react';
import type { SettingsTabId } from '../config/settingsCatalogTypes';
import { ALL_FIELD_SEARCH_ENTRIES } from '../config/settingsFieldCatalog';
import type { SettingsFocusTarget } from '../config/settingsConfigHook';

interface SearchResultItem {
  key: string;
  title: string;
  subtitle: string;
  location: string;
  badge: 'setting' | 'credential' | 'tab';
  target: Omit<SettingsFocusTarget, 'nonce'>;
}

const QUICK_DESTINATION_ITEMS: SearchResultItem[] = [
  { key: 'dest:strategy', title: 'Strategy Profiles & Decision Mode', subtitle: 'Switch Hybrid, Quant, or AI-Only profiles and toggle strategies', location: 'Trade & Risk', badge: 'tab', target: { tab: 'settings_trade_risk', sectionId: 'strategy' } },
  { key: 'dest:assets', title: 'Asset Universe & Spread Multipliers', subtitle: 'Permitted instruments, restricted denylist, and spread guardrails', location: 'Trade & Risk', badge: 'tab', target: { tab: 'settings_trade_risk', sectionId: 'symbols' } },
  { key: 'dest:paper', title: 'Paper Trading & Capital Shield', subtitle: 'Toggle Paper/Live mode and simulation realism rules', location: 'Trade & Risk', badge: 'tab', target: { tab: 'settings_trade_risk', sectionId: 'paper' } },
  { key: 'dest:engine_data', title: 'Engine & Data Pipeline', subtitle: 'AI debate, SSVP verification, scrapers, TimesFM, notifications & harness', location: 'Engine & Data', badge: 'tab', target: { tab: 'settings_engine_data', sectionId: 'ai_pipeline' } },
  { key: 'dest:llm_roles', title: 'LLM Task Role Routing', subtitle: 'Assign primary & fallback models, temperature, and thinking levels', location: 'LLM', badge: 'tab', target: { tab: 'settings_llm', sectionId: 'routing' } },
  { key: 'dest:llm_providers', title: 'LLM Providers & Harnesses', subtitle: 'Add, sync, or configure OpenRouter, Gemini, Anthropic, and custom endpoints', location: 'LLM', badge: 'tab', target: { tab: 'settings_llm', sectionId: 'providers' } },
  { key: 'dest:llm_catalog', title: 'Model Catalog & Live Probe', subtitle: 'Browse, test, edit, or import discovered LLM models', location: 'LLM', badge: 'tab', target: { tab: 'settings_llm', sectionId: 'catalog' } },
  { key: 'dest:budget', title: 'Budget Ceilings & Provider Rate Limiters', subtitle: 'Daily/weekly/monthly spend limits, buckets, and concurrency controls', location: 'Budget', badge: 'tab', target: { tab: 'settings_budget' } },
  { key: 'dest:plugins_mcp', title: 'Plugins & MCP Client Servers', subtitle: 'Manage outbound MCP tool servers and installed harness plugins', location: 'Plugins & MCP', badge: 'tab', target: { tab: 'settings_plugins_mcp' } },
  { key: 'dest:cookies', title: 'Playwright Cookie Sessions (Twitter / TradingView)', subtitle: 'Upload, test, or clear quarantine on browser session cookies', location: 'Credential', badge: 'credential', target: { tab: 'settings_credential', sectionId: 'cookies' } },
  { key: 'dest:app_safe', title: 'Theme, Audio Cues & Session Access', subtitle: 'Alabaster Light / Graphite Dark, clock timezone, audio, and owner API key access', location: 'App', badge: 'tab', target: { tab: 'settings_app' } },
];

const COMMON_CREDENTIAL_KEYWORDS: Array<{ key: string; label: string; desc: string }> = [
  { key: 'GEMINI_API_KEYS', label: 'Google Gemini API Keys', desc: 'Free-tier rotation pool & paid Gemini key' },
  { key: 'OPENROUTER_API_KEYS', label: 'OpenRouter API Keys', desc: 'Multi-model OpenRouter gateway keys' },
  { key: 'ANTHROPIC_API_KEY', label: 'Anthropic Claude API Key', desc: 'Claude API key & Claude Code OAuth token' },
  { key: 'OPENAI_API_KEY', label: 'OpenAI / Codex API Key', desc: 'OpenAI keys & Codex access token' },
  { key: 'GROQ_API_KEYS', label: 'Groq Cloud API Keys', desc: 'Fast Llama inference keys' },
  { key: 'DEEPSEEK_API_KEY', label: 'DeepSeek API Key', desc: 'DeepSeek V3 / R1 keys' },
  { key: 'MT5_ACCOUNT', label: 'MetaTrader 5 Credentials', desc: 'MT5 account login, password, and broker server' },
  { key: 'IBKR_HOST', label: 'Interactive Brokers Connection', desc: 'IBKR TWS/Gateway host, port, client ID, account' },
  { key: 'FRED_API_KEY', label: 'FRED Macro Data Key', desc: 'Federal Reserve macro series API key' },
  { key: 'FINNHUB_API_KEY', label: 'Finnhub Market Data Key', desc: 'Economic calendar & news feed key' },
  { key: 'EIA_API_KEY', label: 'EIA Energy API Key', desc: 'Crude & energy inventory feed key' },
  { key: 'TAVILY_API_KEYS', label: 'Tavily / Brave Search Keys', desc: 'Web research & literature grounding keys' },
  { key: 'TELEGRAM_BOT_TOKEN', label: 'Telegram Bot & Chat ID', desc: 'Telegram alerts, briefs, and mobile approvals' },
  { key: 'DISCORD_WEBHOOK_URL', label: 'Discord / Slack Webhooks', desc: 'Strict HTTPS outbound notification webhooks' },
  { key: 'TRADINGVIEW_WEBHOOK_SECRET', label: 'TradingView Webhook & Watchlist', desc: 'TradingView alert secret, passphrase, and watchlist ID' },
  { key: 'NOTION_API_KEY', label: 'Notion & Google Workspace', desc: 'Notion integration key & Google Drive report settings' },
  { key: 'HF_TOKEN', label: 'Hugging Face & TimesFM Token', desc: 'TimesFM weights & forecasting sidecar tokens' },
];

interface GlobalSettingsSearchProps {
  activeTab: SettingsTabId;
  onSelect: (target: Omit<SettingsFocusTarget, 'nonce'>) => void;
}

export const GlobalSettingsSearch: React.FC<GlobalSettingsSearchProps> = ({ onSelect }) => {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inEditable = Boolean(target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable));
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !inEditable) {
        e.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      } else if (e.key === 'Escape' && open) {
        setOpen(false);
        inputRef.current?.blur();
      }
    };
    const onMouseDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('mousedown', onMouseDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('mousedown', onMouseDown);
    };
  }, [open]);

  const results = useMemo<SearchResultItem[]>(() => {
    const q = query.trim().toLowerCase();
    if (!q) return QUICK_DESTINATION_ITEMS.slice(0, 6);

    const out: SearchResultItem[] = [];
    for (const d of QUICK_DESTINATION_ITEMS) {
      if (`${d.title} ${d.subtitle} ${d.location}`.toLowerCase().includes(q)) {
        out.push(d);
      }
    }
    for (const c of COMMON_CREDENTIAL_KEYWORDS) {
      if (`${c.key} ${c.label} ${c.desc}`.toLowerCase().includes(q)) {
        out.push({
          key: `cred:${c.key}`,
          title: c.label,
          subtitle: `${c.key} — ${c.desc}`,
          location: 'Credential Vault',
          badge: 'credential',
          target: { tab: 'settings_credential', credentialKey: c.key },
        });
      }
    }
    for (const f of ALL_FIELD_SEARCH_ENTRIES) {
      if (f.keywords.includes(q)) {
        out.push({
          key: `field:${f.id}`,
          title: f.label,
          subtitle: f.description,
          location: `${f.tabLabel} › ${f.sectionLabel}`,
          badge: 'setting',
          target: { tab: f.tab, sectionId: f.sectionId, fieldId: f.id },
        });
      }
      if (out.length >= 16) break;
    }
    return out.slice(0, 16);
  }, [query]);

  const handlePick = (item: SearchResultItem) => {
    onSelect(item.target);
    setQuery('');
    setOpen(false);
  };

  return (
    <div ref={wrapRef} className="ws-settings-search-wrap">
      <Search size={15} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
      <input
        ref={inputRef}
        type="search"
        aria-label="Search all settings and credentials"
        placeholder="Jump to any setting, risk rule, scraper, LLM role, or .env credential..."
        value={query}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        className="ws-settings-search-input"
      />
      {query ? (
        <button
          type="button"
          aria-label="Clear settings search"
          className="ws-icon-btn"
          style={{ width: '22px', height: '22px', border: 'none' }}
          onClick={() => {
            setQuery('');
            inputRef.current?.focus();
          }}
        >
          <X size={12} />
        </button>
      ) : (
        <span className="ws-kbd-chip" aria-hidden="true">/</span>
      )}

      {open && (
        <div className="ws-settings-search-dropdown" role="listbox" aria-label="Settings search results">
          {results.length === 0 ? (
            <div style={{ padding: '14px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
              No settings or credentials match &ldquo;{query}&rdquo;.
            </div>
          ) : (
            results.map((item) => (
              <button
                key={item.key}
                type="button"
                role="option"
                aria-selected={false}
                className="ws-settings-search-item"
                onClick={() => handlePick(item)}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0 }}>
                  {item.badge === 'credential' ? (
                    <KeyRound size={14} color="var(--color-warn)" style={{ flexShrink: 0 }} />
                  ) : (
                    <SlidersHorizontal size={14} color="var(--color-ink-muted)" style={{ flexShrink: 0 }} />
                  )}
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: '12.5px', fontWeight: 600, color: 'var(--color-ink)' }}>{item.title}</div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {item.subtitle}
                    </div>
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
                  <span className="ws-pill" style={{ fontSize: '10.5px' }}>{item.location}</span>
                  <ArrowRight size={12} color="var(--color-ink-muted)" />
                </div>
              </button>
            ))
          )}
        </div>
      )}
    </div>
  );
};
