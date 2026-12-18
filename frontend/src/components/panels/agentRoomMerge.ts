// ==============================================================================
// File: src/components/panels/agentRoomMerge.ts
// Description: Pure state-merge, filtering, and WS extraction helpers for 9 Living Agent Rooms
// ==============================================================================

import type { AgentGroupItem, AgentGroupMessageItem } from '../../types/openapi';

export type RoomFeedFilter = 'all' | 'reports' | 'obstacles' | 'feedback';

export function mergeMessagesById(
  prev: AgentGroupMessageItem[],
  incoming: AgentGroupMessageItem[],
  cap = 200,
): AgentGroupMessageItem[] {
  const byId = new Map<number, AgentGroupMessageItem>();
  for (const m of prev) {
    byId.set(m.id, m);
  }
  for (const m of incoming) {
    byId.set(m.id, m);
  }
  const sorted = Array.from(byId.values()).sort((a, b) => a.id - b.id);
  return sorted.length > cap ? sorted.slice(sorted.length - cap) : sorted;
}

export function filterRoomMessages(
  messages: AgentGroupMessageItem[],
  filter: RoomFeedFilter,
): AgentGroupMessageItem[] {
  if (filter === 'all') return messages;
  if (filter === 'reports') {
    return messages.filter((m) => m.message_type === 'report' || m.message_type === 'proposal' || m.message_type === 'activity');
  }
  if (filter === 'obstacles') {
    return messages.filter((m) => m.message_type === 'obstacle' || m.message_type === 'interrupt');
  }
  return messages.filter((m) => m.message_type === 'feedback' || m.message_type === 'delegation');
}

export function computeDomainLeadCount(groups: AgentGroupItem[], fallbackSubagentCount: number): number {
  const domainCount = groups.filter((g) => !g.is_orchestration).length;
  return domainCount > 0 ? domainCount : fallbackSubagentCount;
}

function isRoomMessage(val: unknown): val is AgentGroupMessageItem {
  return Boolean(
    val &&
      typeof val === 'object' &&
      typeof (val as AgentGroupMessageItem).id === 'number' &&
      typeof (val as AgentGroupMessageItem).content === 'string',
  );
}

export function extractLiveRoomMessages(payload: Record<string, unknown>): AgentGroupMessageItem[] {
  const out: AgentGroupMessageItem[] = [];
  if (isRoomMessage(payload.user_message)) out.push(payload.user_message);
  if (isRoomMessage(payload.agent_message)) out.push(payload.agent_message);
  if (isRoomMessage(payload.message)) out.push(payload.message);
  return out;
}
