import React, { useCallback, useEffect, useState } from 'react';
import { Pencil, Plus, Server, Trash2, X, Zap } from 'lucide-react';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { McpClientServerItem, McpClientTestResponse } from '../../../types/openapi';
import { PluginManagerPanel } from '../PluginManagerPanel';
import { useOptionalSettingsConfig } from '../config/settingsConfigHook';
import { SettingsSectionRenderer } from '../config/SettingsSectionRenderer';
import { MCP_GLOBAL_SECTION } from '../config/settingsFieldCatalog';

const EMPTY_MCP_FORM = {
  name: '',
  transport: 'stdio' as 'stdio' | 'sse' | 'http',
  command: 'python',
  argsText: '',
  url: '',
  authToken: '',
  proxy: '',
  timeoutSeconds: '',
  allowLocalMcp: false,
  description: '',
  enabled: true,
};

export const PluginsMcpSettingsTab: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const cfgCtx = useOptionalSettingsConfig();
  const isAdmin = userRole === 'admin';
  const canReadServerTools = userRole === 'admin' || userRole === 'operator';

  const [servers, setServers] = useState<McpClientServerItem[]>([]);
  const [inboundToolsCount, setInboundToolsCount] = useState<number>(0);
  const [modalOpen, setModalOpen] = useState(false);
  const [editingName, setEditingName] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY_MCP_FORM);
  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(null);
  const [probeRes, setProbeRes] = useState<McpClientTestResponse | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; msg: string } | null>(null);

  const loadMcp = useCallback(async () => {
    if (isAdmin) {
      try {
        const res = await api.mcpClients();
        setServers(res.servers || []);
      } catch (err) {
        setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed loading MCP clients.' });
      }
    }
    if (canReadServerTools) {
      try {
        const toolsRes = await api.mcpTools();
        setInboundToolsCount(Number(toolsRes.count ?? 0));
      } catch {
        setInboundToolsCount(0);
      }
    }
  }, [isAdmin, canReadServerTools]);

  useEffect(() => {
    void loadMcp();
  }, [loadMcp]);

  const openCreateModal = () => {
    setEditingName(null);
    setForm(EMPTY_MCP_FORM);
    setModalOpen(true);
  };

  const openEditModal = (srv: McpClientServerItem) => {
    setEditingName(srv.name);
    setForm({
      name: srv.name,
      transport: (srv.transport as 'stdio' | 'sse' | 'http') || 'stdio',
      command: srv.command || 'python',
      argsText: (srv.args || []).join(' '),
      url: srv.url || '',
      authToken: srv.has_auth_token ? '********' : '',
      proxy: srv.proxy || '',
      timeoutSeconds: srv.timeout_seconds != null ? String(srv.timeout_seconds) : '',
      allowLocalMcp: Boolean(srv.allow_local_mcp),
      description: srv.description || '',
      enabled: Boolean(srv.enabled),
    });
    setModalOpen(true);
  };

  const handleSaveServer = async (e: React.FormEvent) => {
    e.preventDefault();
    const targetName = (editingName || form.name).trim();
    if (!targetName) {
      setFeedback({ type: 'err', msg: 'Server name is required.' });
      return;
    }
    setFeedback(null);
    try {
      const timeoutNum = form.timeoutSeconds.trim() ? Number(form.timeoutSeconds) : null;
      await api.upsertMcpClient({
        name: targetName,
        enabled: form.enabled,
        transport: form.transport,
        command: form.transport === 'stdio' ? form.command.trim() : '',
        args: form.argsText.trim() ? form.argsText.trim().split(/\s+/) : [],
        url: form.transport !== 'stdio' ? form.url.trim() : null,
        auth_token: form.authToken.trim() || null,
        proxy: form.proxy.trim() || null,
        allow_local_mcp: form.allowLocalMcp,
        timeout_seconds: timeoutNum && Number.isFinite(timeoutNum) ? timeoutNum : null,
        description: form.description.trim(),
      });
      setFeedback({ type: 'ok', msg: `MCP server '${targetName}' saved.` });
      setModalOpen(false);
      await loadMcp();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : 'Failed saving MCP server.' });
    }
  };

  const handleTest = async (name: string) => {
    setProbeRes(null);
    try {
      const res = await api.testMcpClient(name);
      setProbeRes(res);
    } catch (err) {
      setProbeRes({ name, ok: false, error: err instanceof Error ? err.message : 'MCP probe failed.' });
    }
  };

  const handleDelete = async (name: string) => {
    try {
      await api.deleteMcpClient(name);
      setConfirmDeleteName(null);
      setFeedback({ type: 'ok', msg: `Removed MCP client '${name}'.` });
      await loadMcp();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Failed deleting '${name}'.` });
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {cfgCtx && (
        <div className="ws-surface">
          <div className="ws-section-body" style={{ padding: '16px 20px' }}>
            <SettingsSectionRenderer
              section={MCP_GLOBAL_SECTION}
              isAdmin={cfgCtx.isAdmin}
              getFieldValue={cfgCtx.getFieldValue}
              updateField={cfgCtx.updateField}
              dirtyPathSet={cfgCtx.dirtyPathSet}
              validationErrors={cfgCtx.validationErrors}
            />
          </div>
        </div>
      )}

      <div className="ws-surface">
        <div className="ws-section-head">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Server size={14} color="var(--color-warn)" />
            <span className="ws-section-title">MCP CLIENT SERVERS &amp; INBOUND SSE SERVER</span>
          </div>
          <div className="ws-toolbar-group">
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>INBOUND TOOLS: {inboundToolsCount}</span>
            {isAdmin && (
              <button type="button" className="ws-btn-primary" onClick={openCreateModal}>
                <Plus size={12} /> ADD MCP SERVER
              </button>
            )}
          </div>
        </div>

        <div className="ws-section-body">
          {!isAdmin ? (
            <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              MCP Client Server management requires Admin role.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              {feedback && (
                <div
                  role="status"
                  style={{
                    padding: '8px 12px',
                    borderRadius: '8px',
                    fontSize: '12px',
                    fontFamily: 'var(--font-mono)',
                    background: feedback.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                    border: `1px solid ${feedback.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                    color: feedback.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
                  }}
                >
                  {feedback.msg}
                </div>
              )}

              {probeRes && (
                <div
                  style={{
                    fontSize: '12px',
                    fontFamily: 'var(--font-mono)',
                    padding: '8px 12px',
                    borderRadius: '8px',
                    background: probeRes.ok ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                    border: `1px solid ${probeRes.ok ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                    color: probeRes.ok ? 'var(--color-gain)' : 'var(--color-loss)',
                  }}
                >
                  MCP PROBE <b>{probeRes.name}</b>: {probeRes.ok ? `OK (${probeRes.tools_count ?? 0} tools: ${(probeRes.tools || []).join(', ')})` : probeRes.error}
                </div>
              )}

              {servers.length === 0 ? (
                <div style={{ padding: '16px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
                  No MCP client servers configured yet. Click &ldquo;Add MCP Server&rdquo; to register one.
                </div>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {servers.map((srv) => (
                    <div
                      key={srv.name}
                      className="ws-mini-card"
                      style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '10px 14px', gap: '10px', flexWrap: 'wrap' }}
                    >
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                          <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px', fontWeight: 700, color: 'var(--color-ink)' }}>
                            {srv.name}
                          </span>
                          <span className="ws-pill" style={{ fontSize: '10px', fontFamily: 'var(--font-mono)' }}>{srv.transport}</span>
                          <span className={`ws-pill ${srv.running ? 'ws-pill--gain' : ''}`} style={{ fontSize: '10px', fontFamily: 'var(--font-mono)' }}>
                            {srv.running ? 'RUNNING' : 'IDLE'}
                          </span>
                          {!srv.enabled && (
                            <span className="ws-pill ws-pill--warn" style={{ fontSize: '10px', fontFamily: 'var(--font-mono)' }}>DISABLED</span>
                          )}
                        </div>
                        <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginTop: '3px' }}>
                          {srv.transport === 'stdio' ? `${srv.command || '-'} ${(srv.args || []).join(' ')}`.trim() : srv.url || '-'} · {srv.cached_tools_count ?? 0} cached tools
                        </div>
                        {srv.description && (
                          <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>{srv.description}</div>
                        )}
                      </div>

                      <div style={{ display: 'flex', gap: '6px', flexShrink: 0, alignItems: 'center' }}>
                        <button type="button" className="ws-btn-subtle" onClick={() => void handleTest(srv.name)}>
                          <Zap size={11} /> TEST
                        </button>
                        <button type="button" className="ws-btn-subtle" aria-label={`Edit MCP ${srv.name}`} onClick={() => openEditModal(srv)}>
                          <Pencil size={11} /> EDIT
                        </button>
                        {confirmDeleteName === srv.name ? (
                          <>
                            <button
                              type="button"
                              className="ws-btn-subtle"
                              style={{ color: 'var(--color-loss)', borderColor: 'var(--color-loss-border)' }}
                              onClick={() => void handleDelete(srv.name)}
                            >
                              Confirm Delete
                            </button>
                            <button type="button" className="ws-btn-subtle" onClick={() => setConfirmDeleteName(null)}>
                              Cancel
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            aria-label={`Delete MCP ${srv.name}`}
                            onClick={() => setConfirmDeleteName(srv.name)}
                            className="ws-icon-btn"
                            style={{ color: 'var(--color-loss)' }}
                          >
                            <Trash2 size={12} />
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {modalOpen && isAdmin && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="MCP Server Editor"
          onClick={(e) => {
            if (e.target === e.currentTarget) setModalOpen(false);
          }}
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(0, 0, 0, 0.55)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 10000,
            padding: '20px',
          }}
        >
          <div className="ws-surface" style={{ width: '100%', maxWidth: '580px', maxHeight: '88vh', overflowY: 'auto', boxShadow: 'var(--shadow-modal)' }}>
            <div className="ws-section-head">
              <span className="ws-section-title">{editingName ? `Edit MCP Server: ${editingName}` : 'Add Outbound MCP Server'}</span>
              <button type="button" className="ws-icon-btn" aria-label="Close MCP editor" onClick={() => setModalOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <form onSubmit={handleSaveServer} className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '10px' }}>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Server Name
                  <input
                    placeholder="e.g. filesystem_workspace"
                    disabled={Boolean(editingName)}
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                    className="ws-field-control ws-field-control--full"
                    style={{ fontFamily: 'var(--font-mono)' }}
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Transport
                  <select
                    aria-label="MCP transport"
                    value={form.transport}
                    onChange={(e) => setForm({ ...form, transport: e.target.value as 'stdio' | 'sse' | 'http' })}
                    className="ws-field-control ws-field-control--full"
                    style={{ fontFamily: 'var(--font-mono)' }}
                  >
                    <option value="stdio">stdio (Local Process)</option>
                    <option value="sse">sse (Server-Sent Events)</option>
                    <option value="http">http (Streamable HTTP)</option>
                  </select>
                </label>
              </div>

              {form.transport === 'stdio' ? (
                <div style={{ display: 'grid', gridTemplateColumns: '160px 1fr', gap: '10px' }}>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                    Executable
                    <select
                      aria-label="MCP executable"
                      value={form.command}
                      onChange={(e) => setForm({ ...form, command: e.target.value })}
                      className="ws-field-control ws-field-control--full"
                      style={{ fontFamily: 'var(--font-mono)' }}
                    >
                      {['python', 'npx', 'uvx', 'node', 'docker', 'bun', 'deno'].map((exe) => (
                        <option key={exe} value={exe}>{exe}</option>
                      ))}
                    </select>
                  </label>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                    Arguments (Space-Separated)
                    <input
                      placeholder="e.g. -m monika_mcp_server"
                      value={form.argsText}
                      onChange={(e) => setForm({ ...form, argsText: e.target.value })}
                      className="ws-field-control ws-field-control--full"
                      style={{ fontFamily: 'var(--font-mono)' }}
                    />
                  </label>
                </div>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                    Server Endpoint URL
                    <input
                      placeholder="https://mcp.example.com/sse"
                      value={form.url}
                      onChange={(e) => setForm({ ...form, url: e.target.value })}
                      className="ws-field-control ws-field-control--full"
                      style={{ fontFamily: 'var(--font-mono)' }}
                    />
                  </label>
                  <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                    Auth Token (Optional, Write-Only Masked)
                    <input
                      type="password"
                      autoComplete="new-password"
                      placeholder="Bearer token"
                      value={form.authToken}
                      onChange={(e) => setForm({ ...form, authToken: e.target.value })}
                      className="ws-field-control ws-field-control--full"
                      style={{ fontFamily: 'var(--font-mono)' }}
                    />
                  </label>
                </div>
              )}

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 140px', gap: '10px' }}>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Description (Optional)
                  <input
                    placeholder="What tools does this server provide?"
                    value={form.description}
                    onChange={(e) => setForm({ ...form, description: e.target.value })}
                    className="ws-field-control ws-field-control--full"
                  />
                </label>
                <label style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11.5px', fontWeight: 600 }}>
                  Timeout (sec)
                  <input
                    type="number"
                    min={1}
                    max={300}
                    placeholder="30"
                    value={form.timeoutSeconds}
                    onChange={(e) => setForm({ ...form, timeoutSeconds: e.target.value })}
                    className="ws-field-control ws-field-control--full tabular-nums"
                  />
                </label>
              </div>

              <div style={{ display: 'flex', gap: '18px', flexWrap: 'wrap' }}>
                <label className="ws-switch" style={{ fontSize: '12px' }}>
                  <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
                  <span className="ws-switch-track" aria-hidden="true" />
                  <span>Enabled</span>
                </label>
                {form.transport !== 'stdio' && (
                  <label className="ws-switch" style={{ fontSize: '12px' }}>
                    <input type="checkbox" checked={form.allowLocalMcp} onChange={(e) => setForm({ ...form, allowLocalMcp: e.target.checked })} />
                    <span className="ws-switch-track" aria-hidden="true" />
                    <span>Allow Localhost MCP</span>
                  </label>
                )}
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
                <button type="button" className="ws-btn-subtle" onClick={() => setModalOpen(false)}>Cancel</button>
                <button type="submit" className="ws-btn-primary">SAVE MCP SERVER</button>
              </div>
            </form>
          </div>
        </div>
      )}

      <PluginManagerPanel />
    </div>
  );
};
