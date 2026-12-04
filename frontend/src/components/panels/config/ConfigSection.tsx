import React, { useState } from 'react';
import { ConfirmModal } from '../../ui/ConfirmModal';
import { RiskConfigSection, SchedulerConfigSection } from './RiskAndSchedulerSections';
import {
  LlmConfigSection,
  PaperConfigSection,
  RawConfigSection,
  SymbolsConfigSection,
} from './SymbolsLlmPaperRawSections';

export type ConfigSectionType = 'risk' | 'symbols' | 'llm' | 'scheduler' | 'paper' | 'raw';

interface ConfigSectionProps {
  activeSection: ConfigSectionType;
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
  rawViewMode: 'yaml' | 'schema';
  setRawViewMode: (mode: 'yaml' | 'schema') => void;
  rawYaml: string;
  setRawYaml?: (val: string) => void;
  schema: Record<string, unknown> | null;
}

export const ConfigSection: React.FC<ConfigSectionProps> = ({
  activeSection,
  isAdmin,
  getFieldValue,
  updateField,
  rawViewMode,
  setRawViewMode,
  rawYaml,
  setRawYaml,
  schema,
}) => {
  const [showLiveConfirm, setShowLiveConfirm] = useState(false);

  return (
    <>
      {activeSection === 'risk' && <RiskConfigSection isAdmin={isAdmin} getFieldValue={getFieldValue} updateField={updateField} />}
      {activeSection === 'symbols' && (
        <SymbolsConfigSection isAdmin={isAdmin} getFieldValue={getFieldValue} updateField={updateField} />
      )}
      {activeSection === 'llm' && <LlmConfigSection getFieldValue={getFieldValue} />}
      {activeSection === 'scheduler' && <SchedulerConfigSection isAdmin={isAdmin} getFieldValue={getFieldValue} updateField={updateField} />}
      {activeSection === 'paper' && (
        <PaperConfigSection isAdmin={isAdmin} getFieldValue={getFieldValue} updateField={updateField} onRequestDisablePaper={() => setShowLiveConfirm(true)} />
      )}
      {activeSection === 'raw' && (
        <RawConfigSection isAdmin={isAdmin} rawViewMode={rawViewMode} setRawViewMode={setRawViewMode} rawYaml={rawYaml} setRawYaml={setRawYaml} schema={schema} />
      )}

      <ConfirmModal
        isOpen={showLiveConfirm}
        title="S0 CAPITAL SHIELD — LIVE EXECUTION CONFIRMATION"
        actionSummary="WARNING: Disabling paper_trading.enabled will route orders to LIVE broker execution. Confirm switch to LIVE mode?"
        danger={true}
        confirmLabel="DISARM SHIELD & SWITCH TO LIVE"
        cancelLabel="KEEP PAPER TRADING SAFE"
        onConfirm={() => {
          updateField(['paper_trading', 'enabled'], false);
          updateField(['trading', 'paper_trading', 'enabled'], false);
          setShowLiveConfirm(false);
        }}
        onCancel={() => setShowLiveConfirm(false)}
      />
    </>
  );
};
