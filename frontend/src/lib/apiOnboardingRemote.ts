import { apiDel, apiGet, apiPost } from './apiClient';
import type {
  ActionStatusResponse,
  ApplyConfigSyncRequest,
  ApplyConfigSyncResponse,
  CompleteOnboardingRequest,
  ConfigSyncBundleResponse,
  EaInstallResponse,
  ExecutionLeaseStatusResponse,
  InstallEaRequest,
  Mt5ProbeResponse,
  Mt5TerminalsResponse,
  NodeIdentityResponse,
  OnboardingCompleteResponse,
  OnboardingStatusResponse,
  PairChallengeResponse,
  PairExchangeRequest,
  PairExchangeResponse,
  PairedDevicesListResponse,
  ProbeLlmRequest,
  ProbeMt5Request,
  ProbeResultResponse,
  ProbeTelegramRequest,
  PushTokenRequest,
  TraderProfileRequest,
  TunnelConfigureRequest,
  TunnelStatusResponse,
  UpgradeTierRequest,
  UpgradeTierResponse,
} from '../types/openapi';

export const onboardingRemoteApi = {
  // Onboarding Hub (9 endpoints)
  onboardingStatus: () => apiGet<OnboardingStatusResponse>('/onboarding/status'),
  probeLlm: (payload: ProbeLlmRequest) => apiPost<ProbeResultResponse>('/onboarding/probe-llm', payload),
  onboardingMt5Terminals: () => apiGet<Mt5TerminalsResponse>('/onboarding/mt5-terminals'),
  probeMt5: (payload: ProbeMt5Request) => apiPost<Mt5ProbeResponse>('/onboarding/probe-mt5', payload),
  installEa: (payload: InstallEaRequest) => apiPost<EaInstallResponse>('/onboarding/install-ea', payload),
  probeTelegram: (payload: ProbeTelegramRequest) =>
    apiPost<ProbeResultResponse>('/onboarding/probe-telegram', payload),
  saveTraderProfile: (payload: TraderProfileRequest) =>
    apiPost<ActionStatusResponse>('/onboarding/trader-profile', payload),
  completeOnboarding: (payload: CompleteOnboardingRequest = {}) =>
    apiPost<OnboardingCompleteResponse>('/onboarding/complete', payload),
  upgradeTier: (payload: UpgradeTierRequest = {}) =>
    apiPost<UpgradeTierResponse>('/onboarding/upgrade-tier', payload),

  // Multi-Node & Remote Pairing (11 endpoints)
  nodeIdentity: () => apiGet<NodeIdentityResponse>('/remote/node/identity'),
  executionLeaseStatus: (accountKey?: string) => {
    const qs = accountKey ? `?account_key=${encodeURIComponent(accountKey)}` : '';
    return apiGet<ExecutionLeaseStatusResponse>(`/remote/node/execution-lease${qs}`);
  },
  createPairChallenge: (ttlSeconds = 120) =>
    apiPost<PairChallengeResponse>(`/remote/pair/challenge?ttl_seconds=${encodeURIComponent(String(ttlSeconds))}`, {}),
  exchangePairChallenge: (payload: PairExchangeRequest) =>
    apiPost<PairExchangeResponse>('/remote/pair/exchange', payload),
  remoteDevices: () => apiGet<PairedDevicesListResponse>('/remote/devices'),
  revokeRemoteDevice: (deviceId: string) =>
    apiDel<ActionStatusResponse>(`/remote/devices/${encodeURIComponent(deviceId)}`),
  registerPushToken: (payload: PushTokenRequest) =>
    apiPost<ActionStatusResponse>('/remote/devices/push-token', payload),
  tunnelStatus: () => apiGet<TunnelStatusResponse>('/remote/tunnel/status'),
  configureTunnel: (payload: TunnelConfigureRequest) =>
    apiPost<TunnelStatusResponse>('/remote/tunnel/configure', payload),
  exportConfigSync: () => apiPost<ConfigSyncBundleResponse>('/remote/config/export-sync', {}),
  applyConfigSync: (payload: ApplyConfigSyncRequest) =>
    apiPost<ApplyConfigSyncResponse>('/remote/config/apply-sync', payload),
};
