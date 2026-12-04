import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { PluginManagerPanel } from '../PluginManagerPanel';
import type { McpClientServerItem, McpClientTestResponse } from '../../../types/openapi';
import { Server, Trash2, Zap } from 'lucide-react';

export const PluginsMcpSettingsTab: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const isAdmin = userRole === 'admin';
  const canReadServerTools = userRole === 'admin' || userRole === 'operator';

  const [servers, setServers] = useState<McpClientServerItem[]>([]);
  const [inboundToolsCount, setInboundToolsCount] = useState<number>(0);
  const [form, setForm] = useState({
    name: '',
    transport: 'stdio' as 'stdio' | 'sse' | 'http',
    command: 'python',
    argsText: '',
    url: '',
    description: '',
    enabled: true,
  });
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
    loadMcp();
  }, [loadMcp]);

  const handleSaveServer = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!form.name.trim()) {
      setFeedback({ type: 'err', msg: 'Server name is required.' });
      return;
    }
    setFeedback(null);
    try {
      await api.upsertMcpClient({
        name: form.name.trim(),
        enabled: form.enabled,
        transport: form.transport,
        command: form.transport === 'stdio' ? form.command.trim() : '',
        args: form.argsText.trim() ? form.argsText.trim().split(/\s+/) : [],
        url: form.transport !== 'stdio' ? form.url.trim() : null,
        description: form.description.trim(),
      });
      setFeedback({ type: 'ok', msg: `MCP server '${form.name.trim()}' saved.` });
      setForm({ ...form, name: '', argsText: '', url: '', description: '' });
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
      setFeedback({ type: 'ok', msg: `Removed MCP client '${name}'.` });
      await loadMcp();
    } catch (err) {
      setFeedback({ type: 'err', msg: err instanceof Error ? err.message : `Failed deleting '${name}'.` });
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card
        header={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
              <Server size={15} color="var(--color-brass)" />
              <span>MCP CLIENT SERVERS &amp; INBOUND SSE SERVER</span>
            </div>
            <Badge variant="neutral">INBOUND TOOLS: {inboundToolsCount}</Badge>
          </div>
        }
      >
        {!isAdmin ? (
          <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            MCP Client Server management requires Admin role.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <form onSubmit={handleSaveServer} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '8px', alignItems: 'center' }}>
              <input placeholder="Server name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px' }} />
              <select aria-label="MCP transport" value={form.transport} onChange={(e) => setForm({ ...form, transport: e.target.value as 'stdio' | 'sse' | 'http' })} style={{ padding: '6px 8px', fontSize: '12px' }}>
                <option value="stdio">stdio</option>
                <option value="sse">sse</option>
                <option value="http">http</option>
              </select>
              {form.transport === 'stdio' ? (
                <>
                  <input placeholder="Executable (python/npx/uvx)" value={form.command} onChange={(e) => setForm({ ...form, command: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px' }} />
                  <input placeholder="Args (space separated)" value={form.argsText} onChange={(e) => setForm({ ...form, argsText: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px' }} />
                </>
              ) : (
                <input placeholder="https://..." value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} style={{ padding: '6px 8px', fontSize: '12px' }} />
              )}
              <TypewriterButton type="submit" size="sm" variant="primary">SAVE MCP SERVER</TypewriterButton>
            </form>

            {feedback && (
              <div role="status" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: feedback.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                {feedback.msg}
              </div>
            )}

            {probeRes && (
              <div style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', padding: '8px 10px', border: `1px solid ${probeRes.ok ? 'var(--color-profit)' : 'var(--color-loss)'}` }}>
                MCP PROBE <b>{probeRes.name}</b>: {probeRes.ok ? `OK (${probeRes.tools_count ?? 0} tools: ${(probeRes.tools || []).join(', ')})` : probeRes.error}
              </div>
            )}

            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              {servers.map((srv) => (
                <div key={srv.name} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                  <div>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>
                      {srv.name} ({srv.transport}) · {srv.running ? 'RUNNING' : 'IDLE'}
                    </div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {srv.command || srv.url || '-'} · cached tools: {srv.cached_tools_count ?? 0}
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '6px' }}>
                    <TypewriterButton size="sm" onClick={() => handleTest(srv.name)}>
                      <Zap size={11} /> TEST
                    </TypewriterButton>
                    <button
                      type="button"
                      aria-label={`Delete MCP ${srv.name}`}
                      onClick={() => handleDelete(srv.name)}
                      style={{ background: 'transparent', border: '1px solid var(--color-rule)', color: 'var(--color-loss)', cursor: 'pointer', padding: '4px 6px' }}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </Card>

      <PluginManagerPanel />
    </div>
  );
};
