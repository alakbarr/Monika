export interface PlaybookNode {
  name: string;
  type?: string;
  status?: string;
  rule_text?: string;
  win_rate?: number;
  times_triggered?: number;
  children?: PlaybookNode[];
}

export interface PromptCacheCycle {
  cycle_id: string;
  hit_rate_pct: number;
  cached_tokens: number;
  input_tokens: number;
  cache_creation_tokens: number;
  output_tokens: number;
}

export interface PromptCacheData {
  overall_hit_rate_pct: number;
  total_cached_tokens: number;
  total_input_tokens: number;
  total_cache_creation_tokens: number;
  cycles: PromptCacheCycle[];
}

export interface ToolStat {
  tool_name: string;
  call_count: number;
  avg_ms: number;
  p50_ms: number;
  p90_ms: number;
  p99_ms: number;
  buckets: Record<string, number>;
}
