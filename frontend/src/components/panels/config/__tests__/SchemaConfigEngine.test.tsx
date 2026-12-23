import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ApiError, api } from '../../../../lib/api';
import { useDashboardStore } from '../../../../store/dashboardStore';
import { FieldControlRenderer } from '../FieldControlRenderer';
import { SettingsConfigProvider } from '../SettingsConfigContext';
import { SettingsSectionRenderer } from '../SettingsSectionRenderer';
import { StickySaveBar } from '../StickySaveBar';
import {
  type SettingsFieldDef,
  type SettingsSectionDef,
  computeConfigDiff,
  getAtPath,
  setAtPath,
} from '../settingsCatalogTypes';
import { useOptionalSettingsConfig, useSettingsConfig } from '../settingsConfigHook';
import {
  ALL_FIELD_SEARCH_ENTRIES,
  INTERNAL_EXCLUDED_PATHS,
  findFieldDefById,
  getAllCatalogPaths,
  getSectionFieldPaths,
} from '../settingsFieldCatalog';
import { GlobalSettingsSearch } from '../../settings/GlobalSettingsSearch';
import { PluginConfigDrawer } from '../../plugins/PluginConfigDrawer';

describe('Declarative Settings Engine, Global Search & PluginConfigDrawer', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({
      isAuthenticated: true,
      authMode: 'local_session',
      activeTab: 'settings_trade_risk',
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('exercises settingsCatalogTypes & settingsFieldCatalog pure helpers', () => {
    const obj: Record<string, unknown> = { a: { b: 42 }, prim: 'hello' };
    expect(getAtPath(obj, ['a', 'b'])).toBe(42);
    expect(getAtPath(obj, ['a', 'missing'], 'fb')).toBe('fb');
    expect(getAtPath(obj, ['prim', 'nested'], 'fb2')).toBe('fb2');

    const updated = setAtPath(obj, ['prim', 'sub'], 99);
    expect(getAtPath(updated, ['prim', 'sub'])).toBe(99);
    const createdNested = setAtPath({}, ['x', 'y', 'z'], true);
    expect(getAtPath(createdNested, ['x', 'y', 'z'])).toBe(true);

    const diffs = computeConfigDiff(
      {
        kept: 1,
        removed: 'gone',
        nested: { a: 1, b: [1, 2] },
        arr: ['x'],
      },
      {
        kept: 1,
        added: 'new',
        nested: { a: 2, b: [1, 2, 3] },
        arr: ['y'],
      },
      { 'nested.a': 'Nested A' },
    );
    expect(diffs.find((d) => d.path === 'added')?.newVal).toBe('new');
    expect(diffs.find((d) => d.path === 'removed')?.oldVal).toBe('gone');
    expect(diffs.find((d) => d.path === 'nested.a')?.label).toBe('Nested A');
    expect(diffs.find((d) => d.path === 'arr')?.newVal).toEqual(['y']);
    expect(computeConfigDiff({ x: 1 }, { x: 1 })).toEqual([]);

    const allPaths = getAllCatalogPaths();
    expect(allPaths.size).toBeGreaterThan(400);
    expect(allPaths.has('trading.risk.risk_percent_per_trade')).toBe(true);
    expect(allPaths.has('trading.schedule.analysis_cycle_hours')).toBe(true);
    expect(INTERNAL_EXCLUDED_PATHS.has('trading.force_live_override')).toBe(true);
    expect(ALL_FIELD_SEARCH_ENTRIES.length).toBeGreaterThan(400);
    expect(findFieldDefById('trading.risk.risk_percent_per_trade')?.label).toBeTruthy();
    expect(findFieldDefById('non_existent_id_xyz')).toBeUndefined();

    const dummySec: SettingsSectionDef = {
      id: 's1',
      tab: 'settings_trade_risk',
      label: 'S1',
      shortDesc: 'S1',
      title: 'S1',
      subtitle: 'S1',
      groups: [
        {
          id: 'g1',
          title: 'G1',
          description: 'G1',
          fields: [
            {
              id: 'f1',
              path: ['a', 'b'],
              syncPaths: [['c', 'd']],
              label: 'F1',
              description: 'desc',
              kind: 'boolean',
            },
          ],
        },
      ],
    };
    const secPaths = getSectionFieldPaths(dummySec);
    expect(secPaths.has('a.b')).toBe(true);
    expect(secPaths.has('c.d')).toBe(true);
  });

  it('throws when useSettingsConfig is called outside provider and handles SettingsConfigProvider lifecycle', async () => {
    const BadConsumer: React.FC = () => {
      useSettingsConfig();
      return null;
    };
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<BadConsumer />)).toThrow('useSettingsConfig must be used inside SettingsConfigProvider');
    errSpy.mockRestore();

    const OptionalConsumer: React.FC = () => {
      const ctx = useOptionalSettingsConfig();
      return <div data-testid="opt">{ctx ? 'present' : 'null'}</div>;
    };
    const optView = render(<OptionalConsumer />);
    expect(screen.getByTestId('opt').textContent).toBe('null');
    optView.unmount();

    // Provider full lifecycle: load error -> reload -> empty {} -> reload -> edit with syncPaths -> 422 field errors -> edit clears field error -> generic error -> success
    vi.spyOn(api, 'configSettings')
      .mockRejectedValueOnce(new Error('load failed'))
      .mockRejectedValueOnce('string load err')
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        settings: {
          scheduler: { cycle_interval_hours: 8 },
          trading: { schedule: { analysis_cycle_hours: 8 } },
        },
      } as never);
    vi.spyOn(api, 'strategyProfiles')
      .mockRejectedValueOnce(new Error('no profiles'))
      .mockResolvedValue({ active_profile: 'penta_multi_asset', decision_mode: 'hybrid', profiles: [] } as never);

    vi.spyOn(api, 'updateConfigSettings')
      .mockRejectedValueOnce(
        new ApiError('Validation failed', 422, {
          validation_errors: [
            { path: 'scheduler.cycle_interval_hours', message: 'Must be >= 0.1' },
            { path: '', message: 'ignored empty path' },
          ],
        }),
      )
      .mockRejectedValueOnce(new Error('Disk full'))
      .mockRejectedValueOnce('raw save string')
      .mockResolvedValueOnce({ reloaded: true, backup_path: 'settings.yaml.bak1' } as never)
      .mockResolvedValueOnce({ reloaded: false } as never);

    const Harness: React.FC = () => {
      const ctx = useSettingsConfig();
      return (
        <div>
          <span data-testid="loading">{String(ctx.loading)}</span>
          <span data-testid="dirty">{String(ctx.hasChanges)}</span>
          <span data-testid="fb">{ctx.feedback?.message || ''}</span>
          <span data-testid="err">{ctx.validationErrors['scheduler.cycle_interval_hours'] || ''}</span>
          <span data-testid="focus">{ctx.focusTarget ? `${ctx.focusTarget.tab}:${ctx.focusTarget.credentialKey || ctx.focusTarget.fieldId || ''}` : ''}</span>
          <button type="button" onClick={() => ctx.loadConfig()}>reload</button>
          <button type="button" onClick={() => ctx.updateField(['scheduler', 'cycle_interval_hours'], 4, [['trading', 'schedule', 'analysis_cycle_hours']])}>edit</button>
          <button type="button" onClick={() => ctx.resetChanges()}>reset</button>
          <button type="button" onClick={() => ctx.saveChanges()}>save</button>
          <button type="button" onClick={() => ctx.navigateToTarget({ tab: 'settings_engine_data', sectionId: 'timesfm', fieldId: 'trading.timesfm.enabled' })}>navTarget</button>
          <button type="button" onClick={() => ctx.navigateToCredential('GEMINI_API_KEY')}>navCred</button>
          <button type="button" onClick={() => ctx.clearFocusTarget()}>clearFocus</button>
        </div>
      );
    };

    render(
      <SettingsConfigProvider>
        <Harness />
      </SettingsConfigProvider>,
    );

    expect(await screen.findByText(/Failed to load config: load failed/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('reload'));
    expect(await screen.findByText(/Failed to load config: string load err/i)).toBeInTheDocument();
    fireEvent.click(screen.getByText('reload'));
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toBe(''));
    expect(screen.getByTestId('loading').textContent).toBe('false');
    fireEvent.click(screen.getByText('reload'));
    expect(screen.getByTestId('loading').textContent).toBe('false');
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toBe(''));

    // Edit & beforeunload guard
    fireEvent.click(screen.getByText('edit'));
    expect(screen.getByTestId('dirty').textContent).toBe('true');
    const unloadEv = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unloadEv);
    expect(unloadEv.defaultPrevented).toBe(true);

    // Unauthenticated guard
    act(() => {
      useDashboardStore.setState({ isAuthenticated: false });
    });
    fireEvent.click(screen.getByText('save'));
    expect(await screen.findByText('Authentication required: Saving settings requires an authenticated owner session.')).toBeInTheDocument();

    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
    });
    // 422 field-level validation error, then editing the field clears its validation error
    fireEvent.click(screen.getByText('save'));
    await waitFor(() => expect(screen.getByTestId('err').textContent).toBe('Must be >= 0.1'));
    expect(screen.getByTestId('fb').textContent).toContain('Validation failed');
    fireEvent.click(screen.getByText('edit'));
    expect(screen.getByTestId('err').textContent).toBe('');

    // Error instance & raw string error
    fireEvent.click(screen.getByText('save'));
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toContain('Disk full'));
    fireEvent.click(screen.getByText('save'));
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toContain('raw save string'));

    // Save success with backup_path
    fireEvent.click(screen.getByText('save'));
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toContain('settings.yaml.bak1'));
    expect(screen.getByTestId('dirty').textContent).toBe('false');

    // Save success without backup_path
    fireEvent.click(screen.getByText('edit'));
    fireEvent.click(screen.getByText('save'));
    await waitFor(() => expect(screen.getByTestId('fb').textContent).toContain('Hot-reloaded: NO'));

    // Reset & navigation helpers
    fireEvent.click(screen.getByText('edit'));
    fireEvent.click(screen.getByText('reset'));
    expect(screen.getByTestId('dirty').textContent).toBe('false');

    fireEvent.click(screen.getByText('navTarget'));
    expect(screen.getByTestId('focus').textContent).toBe('settings_engine_data:trading.timesfm.enabled');
    fireEvent.click(screen.getByText('navCred'));
    expect(screen.getByTestId('focus').textContent).toBe('settings_credential:GEMINI_API_KEY');
    fireEvent.click(screen.getByText('clearFocus'));
    expect(screen.getByTestId('focus').textContent).toBe('');
  });

  it('renders and operates all 9 FieldControlRenderer kinds, SettingsSectionRenderer, and StickySaveBar', () => {
    const onChange = vi.fn();
    const onNavCred = vi.fn();

    const fields: SettingsFieldDef[] = [
      { id: 'f_ro_on', path: ['ro1'], label: 'Locked On', description: 'desc', kind: 'readonly_guard', defaultVal: true, badge: 'Locked ON' },
      { id: 'f_ro_off', path: ['ro2'], label: 'Locked Off', description: 'desc', kind: 'readonly_guard', defaultVal: false },
      { id: 'f_ro_url', path: ['ro3'], label: 'Locked URL', description: 'desc', kind: 'readonly_guard', defaultVal: 'http://127.0.0.1:8002' },
      { id: 'f_ro_empty', path: ['ro4'], label: 'Locked Empty', description: 'desc', kind: 'readonly_guard', defaultVal: '' },
      { id: 'f_sec', path: ['sec'], label: 'API Secret', description: 'desc', kind: 'secret_link', credentialKey: 'TELEGRAM_BOT_TOKEN' },
      { id: 'f_sec_nolink', path: ['sec2'], label: 'Secret Fallback', description: 'desc', kind: 'secret_link' },
      { id: 'f_bool', path: ['b'], label: 'Toggle Flag', description: 'desc', kind: 'boolean', defaultVal: false },
      { id: 'f_sel_seg', path: ['s1'], label: 'Small Select', description: 'desc', kind: 'select', defaultVal: 'a', options: [{ value: 'a', label: 'Alpha' }, { value: 'b', label: 'Beta' }] },
      { id: 'f_sel_drop', path: ['s2'], label: 'Large Select', description: 'desc', kind: 'select', options: [{ value: '1', label: 'One' }, { value: '2', label: 'Two' }, { value: '3', label: 'Three' }, { value: '4', label: 'Four' }] },
      { id: 'f_null_num', path: ['nn'], label: 'Nullable Cap', description: 'desc', kind: 'nullable_number', min: 50, unit: 'USD', isInteger: true },
      { id: 'f_null_float', path: ['nnf'], label: 'Nullable Float', description: 'desc', kind: 'nullable_number', min: 0 },
      { id: 'f_num_int', path: ['ni'], label: 'Int Count', description: 'desc', kind: 'number', defaultVal: 5, isInteger: true, unit: '%', rangeText: '1-10' },
      { id: 'f_num_flt', path: ['nf'], label: 'Float Rate', description: 'desc', kind: 'number', step: 0.1 },
      { id: 'f_tags_str', path: ['ts'], label: 'String Tags', description: 'desc', kind: 'tags', defaultVal: ['EURUSD'], placeholder: 'Add symbol' },
      { id: 'f_tags_num', path: ['tn'], label: 'Number Tags', description: 'desc', kind: 'tags', tagValueType: 'number' },
      { id: 'f_map_num', path: ['mn'], label: 'Num Map', description: 'desc', kind: 'kv_map', mapValueType: 'number' },
      { id: 'f_map_int', path: ['mi'], label: 'Int Map', description: 'desc', kind: 'kv_map', mapValueType: 'integer' },
      { id: 'f_map_json', path: ['mj'], label: 'Json Map', description: 'desc', kind: 'kv_map', mapValueType: 'json' },
      { id: 'f_map_str', path: ['ms'], label: 'Str Map', description: 'desc', kind: 'kv_map', mapValueType: 'string' },
      { id: 'f_text', path: ['tx'], label: 'Text Input', description: 'desc', kind: 'text', defaultVal: 'def', placeholder: 'type...' },
    ];

    const values: Record<string, unknown> = {
      ro1: true,
      ro2: false,
      b: true,
      s1: 'a',
      s2: undefined,
      nn: 250,
      nnf: null,
      ni: 'bad-num',
      nf: '',
      ts: ['EURUSD'],
      tn: 'not-array',
      mn: { XAUUSD: 2.5 },
      mi: {},
      mj: { cfg: { enabled: true } },
      ms: 'not-object',
      tx: 'custom',
    };

    const section: SettingsSectionDef = {
      id: 'sec_test',
      tab: 'settings_engine_data',
      label: 'Sec Test',
      shortDesc: 'desc',
      title: 'Section Title',
      subtitle: 'Section Subtitle',
      groups: [
        { id: 'core_g', title: 'Core Group', description: 'Core desc', fields: fields.slice(0, 10) },
        { id: 'adv_g', title: 'Advanced Group', description: 'Adv desc', advanced: true, fields: fields.slice(10) },
      ],
    };

    const { rerender } = render(
      <SettingsSectionRenderer
        section={section}
        canEdit={true}
        getFieldValue={(p, fb) => (values[p[0]] !== undefined ? values[p[0]] : fb)}
        updateField={(p, v) => onChange(p, v)}
        dirtyPathSet={new Set(['b', 'tx'])}
        validationErrors={{ tx: 'Too short' }}
        highlightedFieldId="f_text"
        onNavigateCredential={onNavCred}
      />,
    );

    // Highlighted field in advanced group auto-expanded it!
    expect(screen.getByText('ENFORCED (ON)')).toBeInTheDocument();
    expect(screen.getByText('DISABLED (LOCKED OFF)')).toBeInTheDocument();
    expect(screen.getByText('Too short')).toBeInTheDocument();
    expect(screen.getAllByText('1 edited').length).toBe(2);

    // Secret link click
    fireEvent.click(screen.getAllByRole('button', { name: /Open Vault/i })[0]);
    expect(onNavCred).toHaveBeenCalledWith('TELEGRAM_BOT_TOKEN');

    // Boolean & reset to default
    fireEvent.click(screen.getByLabelText('Toggle Flag'));
    expect(onChange).toHaveBeenCalledWith(['b'], false);
    fireEvent.click(screen.getByRole('button', { name: /Reset Toggle Flag to default/i }));
    expect(onChange).toHaveBeenCalledWith(['b'], false);

    // Segmented & dropdown select
    fireEvent.click(screen.getByRole('button', { name: 'Beta' }));
    expect(onChange).toHaveBeenCalledWith(['s1'], 'b');
    fireEvent.change(screen.getByLabelText('Large Select'), { target: { value: '3' } });
    expect(onChange).toHaveBeenCalledWith(['s2'], '3');

    // Nullable numbers (toggle uncapped & edit number including NaN ignore)
    fireEvent.change(screen.getByLabelText('Nullable Cap'), { target: { value: '300' } });
    expect(onChange).toHaveBeenCalledWith(['nn'], 300);
    fireEvent.change(screen.getByLabelText('Nullable Cap'), { target: { value: '' } });
    fireEvent.click(screen.getByLabelText('Nullable Cap uncapped'));
    expect(onChange).toHaveBeenCalledWith(['nn'], null);
    fireEvent.click(screen.getByLabelText('Nullable Float uncapped'));
    expect(onChange).toHaveBeenCalledWith(['nnf'], 100);

    // Number inputs (int valid/NaN, float valid/NaN)
    fireEvent.change(screen.getByLabelText('Int Count'), { target: { value: '8' } });
    expect(onChange).toHaveBeenCalledWith(['ni'], 8);
    fireEvent.change(screen.getByLabelText('Int Count'), { target: { value: '' } });
    expect(onChange).toHaveBeenCalledWith(['ni'], 5);
    fireEvent.change(screen.getByLabelText('Float Rate'), { target: { value: '1.5' } });
    expect(onChange).toHaveBeenCalledWith(['nf'], 1.5);

    // Tags: string add via Enter, duplicate ignore, blank ignore, remove; number valid/invalid
    const strTagInput = screen.getByLabelText('Add item to String Tags');
    fireEvent.keyDown(strTagInput, { key: 'Enter' }); // blank ignored
    fireEvent.change(strTagInput, { target: { value: 'EURUSD' } });
    fireEvent.keyDown(strTagInput, { key: 'Enter' }); // duplicate ignored
    fireEvent.change(strTagInput, { target: { value: 'GBPUSD' } });
    fireEvent.keyDown(strTagInput, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(['ts'], ['EURUSD', 'GBPUSD']);
    fireEvent.click(screen.getByRole('button', { name: /Remove EURUSD from String Tags/i }));
    expect(onChange).toHaveBeenCalledWith(['ts'], []);

    const numTagInput = screen.getByLabelText('Add item to Number Tags');
    fireEvent.change(numTagInput, { target: { value: 'not-num' } });
    fireEvent.keyDown(numTagInput, { key: 'Enter' });
    fireEvent.change(numTagInput, { target: { value: '50' } });
    fireEvent.keyDown(numTagInput, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(['tn'], [50]);

    // KV Maps: number valid/invalid/blur/remove, integer valid/invalid, json valid/invalid, string
    const numMapExisting = screen.getByLabelText('Num Map value for XAUUSD');
    fireEvent.blur(numMapExisting, { target: { value: '2.5' } }); // unchanged
    fireEvent.blur(numMapExisting, { target: { value: 'bad' } });
    expect(screen.getByText('Enter a valid number.')).toBeInTheDocument();
    fireEvent.blur(numMapExisting, { target: { value: '3.2' } });
    expect(onChange).toHaveBeenCalledWith(['mn'], { XAUUSD: 3.2 });
    fireEvent.click(screen.getByRole('button', { name: /Remove XAUUSD from Num Map/i }));
    expect(onChange).toHaveBeenCalledWith(['mn'], {});

    const setBtns = screen.getAllByRole('button', { name: /^Set$/i });
    fireEvent.click(setBtns[0]); // empty key ignored
    fireEvent.change(screen.getByLabelText('New key for Num Map'), { target: { value: 'BTCUSD' } });
    fireEvent.change(screen.getByLabelText('New value for Num Map'), { target: { value: '4.0' } });
    fireEvent.click(setBtns[0]);
    expect(onChange).toHaveBeenCalledWith(['mn'], { XAUUSD: 2.5, BTCUSD: 4 });

    fireEvent.change(screen.getByLabelText('New key for Int Map'), { target: { value: 'k1' } });
    fireEvent.change(screen.getByLabelText('New value for Int Map'), { target: { value: 'nope' } });
    fireEvent.click(setBtns[1]);
    expect(screen.getByText('Enter a whole integer.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('New value for Int Map'), { target: { value: '12' } });
    fireEvent.click(setBtns[1]);
    expect(onChange).toHaveBeenCalledWith(['mi'], { k1: 12 });

    fireEvent.change(screen.getByLabelText('New key for Json Map'), { target: { value: 'j1' } });
    fireEvent.change(screen.getByLabelText('New value for Json Map'), { target: { value: '{bad' } });
    fireEvent.click(setBtns[2]);
    expect(screen.getByText(/Enter valid JSON/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('New value for Json Map'), { target: { value: '{"ok":true}' } });
    fireEvent.click(setBtns[2]);
    expect(onChange).toHaveBeenCalledWith(['mj'], { cfg: { enabled: true }, j1: { ok: true } });

    fireEvent.change(screen.getByLabelText('New key for Str Map'), { target: { value: 's1' } });
    fireEvent.change(screen.getByLabelText('New value for Str Map'), { target: { value: 'val' } });
    fireEvent.click(setBtns[3]);
    expect(onChange).toHaveBeenCalledWith(['ms'], { s1: 'val' });

    // Text change & collapse advanced accordion
    fireEvent.change(screen.getByLabelText('Text Input'), { target: { value: 'hello' } });
    expect(onChange).toHaveBeenCalledWith(['tx'], 'hello');
    fireEvent.click(screen.getByRole('button', { name: /Advanced Group/i }));

    // Re-render hideHeader + non-editable + standalone FieldControlRenderer edge cases
    rerender(
      <SettingsSectionRenderer
        section={section}
        canEdit={false}
        hideHeader={true}
        getFieldValue={() => undefined}
        updateField={onChange}
        dirtyPathSet={new Set()}
      />,
    );
    const fSingle = render(
      <div>
        <FieldControlRenderer
          field={{ id: 'nn_bad', path: ['nn_bad'], label: 'Bad Null Num', description: 'd', kind: 'nullable_number' }}
          value="NaN"
          canEdit={true}
          isDirty={false}
          onChange={onChange}
        />
        <FieldControlRenderer
          field={{ id: 'sel_empty', path: ['se'], label: 'Empty Select', description: 'd', kind: 'select' }}
          value={undefined}
          canEdit={true}
          isDirty={false}
          onChange={onChange}
        />
        <FieldControlRenderer
          field={{ id: 'tags_def', path: ['td'], label: 'Tags Default', description: 'd', kind: 'tags', defaultVal: ['X'] }}
          value={undefined}
          canEdit={true}
          isDirty={false}
          onChange={onChange}
        />
        <FieldControlRenderer
          field={{ id: 'map_null', path: ['mnu'], label: 'Map Null', description: 'd', kind: 'kv_map', mapValueType: 'string' }}
          value={{ k: null }}
          canEdit={true}
          isDirty={false}
          onChange={onChange}
        />
        <FieldControlRenderer
          field={{ id: 'txt_undef', path: ['tu'], label: 'Text Undef', description: 'd', kind: 'text' }}
          value={undefined}
          canEdit={true}
          isDirty={false}
          onChange={onChange}
        />
      </div>,
    );
    fireEvent.change(screen.getByLabelText('Bad Null Num'), { target: { value: '12.5' } });
    expect(onChange).toHaveBeenCalledWith(12.5);
    fSingle.unmount();

    // StickySaveBar: 0 changes (null), 1 change, 2 changes + saving
    const onReset = vi.fn();
    const onReview = vi.fn();
    const bar = render(
      <StickySaveBar changeCount={0} canEdit={true} saving={false} onReset={onReset} onOpenReview={onReview} />,
    );
    expect(screen.queryByRole('region')).toBeNull();
    bar.rerender(
      <StickySaveBar changeCount={1} canEdit={true} saving={false} onReset={onReset} onOpenReview={onReview} />,
    );
    expect(screen.getByText('1 unsaved change')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Discard/i }));
    fireEvent.click(screen.getByRole('button', { name: /Review & Save/i }));
    expect(onReset).toHaveBeenCalled();
    expect(onReview).toHaveBeenCalled();
    bar.rerender(
      <StickySaveBar changeCount={2} canEdit={true} saving={true} onReset={onReset} onOpenReview={onReview} />,
    );
    expect(screen.getByText('2 unsaved changes')).toBeInTheDocument();
    expect(screen.getByText('Saving...')).toBeInTheDocument();
  });

  it('operates GlobalSettingsSearch keyboard shortcuts, filters, and selection', () => {
    const onSelect = vi.fn();
    render(
      <div>
        <input aria-label="other input" />
        <GlobalSettingsSearch onSelect={onSelect} />
      </div>,
    );

    // Typing '/' while focused in another input should NOT hijack
    const other = screen.getByLabelText('other input');
    other.focus();
    fireEvent.keyDown(other, { key: '/' });
    expect(screen.queryByRole('listbox')).toBeNull();

    // Pressing '/' on window opens search
    other.blur();
    fireEvent.keyDown(window, { key: '/' });
    expect(screen.getByRole('listbox')).toBeInTheDocument();

    // Escape closes it
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();

    // Search for credential, pick result, clear button, no match, outside click
    const input = screen.getByLabelText('Search all settings and credentials');
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: 'gemini' } });
    const opts = screen.getAllByRole('option');
    expect(opts.length).toBeGreaterThan(0);
    fireEvent.click(opts[0]);
    expect(onSelect).toHaveBeenCalled();

    fireEvent.change(input, { target: { value: 'zzzz_no_such_setting_999' } });
    expect(screen.getByText(/No settings or credentials match/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear settings search' }));
    expect((input as HTMLInputElement).value).toBe('');

    // Search hitting >=16 field limit and clicking outside closes dropdown
    fireEvent.change(input, { target: { value: 'a' } });
    expect(screen.getAllByRole('option').length).toBeLessThanOrEqual(16);
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('renders PluginConfigDrawer across all category paths, states, and property types', async () => {
    const onClose = vi.fn();
    const basePlugin = {
      id: 'demo_plug',
      name: 'Demo Plugin',
      version: '1.0.0',
      category: 'analysis_pipeline',
      origin: 'core',
      enabled: true,
      status: 'ACTIVE',
      can_toggle: true,
      can_uninstall: false,
      description: 'Demo',
    };

    // Outside provider (read-only) + loading + error + empty
    const standalone = render(
      <PluginConfigDrawer plugin={basePlugin} schema={null} loading={true} error={null} onClose={onClose} />,
    );
    expect(screen.getByText('Loading plugin schema...')).toBeInTheDocument();
    expect(screen.getByText('plugins.analysis_pipeline.available.demo_plug')).toBeInTheDocument();

    standalone.rerender(
      <PluginConfigDrawer
        plugin={{ ...basePlugin, category: 'broker' }}
        schema={null}
        loading={false}
        error="Schema error"
        onClose={onClose}
      />,
    );
    expect(screen.getByText('Schema error')).toBeInTheDocument();
    expect(screen.getByText('plugins.broker.available.demo_plug')).toBeInTheDocument();

    standalone.rerender(
      <PluginConfigDrawer
        plugin={{ ...basePlugin, category: 'risk_rules' }}
        schema={{ properties: {} }}
        loading={false}
        error={null}
        onClose={onClose}
      />,
    );
    expect(screen.getByText(/no additional configurable properties/i)).toBeInTheDocument();
    expect(screen.getByText('plugins.risk_rules.modular_rules.demo_plug')).toBeInTheDocument();

    // Check remaining category path resolvers
    for (const [cat, expectedPrefix] of [
      ['schedulers', 'plugins.schedulers.demo_plug'],
      ['data_sources', 'plugins.data_sources.demo_plug'],
      ['notifications', 'plugins.notifications.demo_plug'],
      ['other_custom', 'plugins.custom.demo_plug'],
    ] as const) {
      standalone.rerender(
        <PluginConfigDrawer
          plugin={{ ...basePlugin, category: cat }}
          schema={{
            properties: {
              flag: { type: 'boolean', default: true },
              mode: { type: 'string', enum: ['a'] },
              note: { type: 'string' },
            },
          }}
          loading={false}
          error={null}
          onClose={onClose}
        />,
      );
      expect(screen.getByText(expectedPrefix)).toBeInTheDocument();
    }
    // Backdrop click closes
    fireEvent.click(screen.getByRole('dialog'));
    expect(onClose).toHaveBeenCalledTimes(1);
    standalone.unmount();

    // Inside SettingsConfigProvider (admin editing all property types)
    vi.spyOn(api, 'configSettings').mockResolvedValue({ settings: {} } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValue({ active_profile: 'penta_multi_asset', profiles: [] } as never);
    render(
      <SettingsConfigProvider>
        <PluginConfigDrawer
          plugin={basePlugin}
          schema={{
            properties: {
              enabled: { type: 'boolean', default: false, description: 'Toggle plugin' },
              mode: { type: 'string', enum: ['fast', 'accurate'] },
              preset: { type: 'string', enum: ['a', 'b'], default: 'a' },
              limit: { type: 'integer' },
              tag: { type: 'string' },
              label: { type: 'string', default: 'v1' },
            },
          }}
          loading={false}
          error={null}
          onClose={onClose}
        />
      </SettingsConfigProvider>,
    );

    await waitFor(() => expect(screen.getByText('Changes stage into the Save bar below.')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.change(screen.getAllByRole('combobox')[0], { target: { value: 'accurate' } });
    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '25' } });
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'v2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('validates group_slot_decay_weights as JSON arrays of finite numbers in (0, 1] and fails closed', () => {
    const field = findFieldDefById('trading.risk.group_slot_decay_weights');
    expect(field).toBeDefined();
    expect(field?.mapValueType).toBe('json');
    expect(field?.mapValueSchema).toBe('decay_weight_array');

    const onChange = vi.fn();
    render(
      <FieldControlRenderer
        field={field as SettingsFieldDef}
        value={{ US_EQUITIES: [1.0, 0.88, 0.78] }}
        isDirty={false}
        canEdit={true}
        onChange={onChange}
        onReset={vi.fn()}
      />,
    );

    // Invalid JSON on blur fails closed
    const existingInput = screen.getByLabelText('Group Slot Decay Weights value for US_EQUITIES');
    fireEvent.change(existingInput, { target: { value: 'not-json' } });
    fireEvent.blur(existingInput);
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText(/Enter valid JSON/i)).toBeInTheDocument();

    // Non-array, empty, string element, out-of-range (0, -0.2, 1.5), and non-finite (1e309) all fail closed
    const keyInput = screen.getByLabelText('New key for Group Slot Decay Weights');
    const valInput = screen.getByLabelText('New value for Group Slot Decay Weights');
    const setBtn = screen.getByRole('button', { name: /Set/i });

    for (const bad of ['0.85', '[]', '["0.8"]', '[0]', '[-0.2]', '[1.5]', '[1e309]']) {
      fireEvent.change(keyInput, { target: { value: 'FX_MAJORS' } });
      fireEvent.change(valInput, { target: { value: bad } });
      fireEvent.click(setBtn);
      expect(onChange).not.toHaveBeenCalled();
      expect(screen.getByText(/non-empty JSON array of finite numbers in \(0, 1\]/i)).toBeInTheDocument();
    }

    // Valid array updates state cleanly
    fireEvent.change(keyInput, { target: { value: 'FX_MAJORS' } });
    fireEvent.change(valInput, { target: { value: '[1.0, 0.9, 0.75]' } });
    fireEvent.click(setBtn);
    expect(onChange).toHaveBeenCalledWith({
      US_EQUITIES: [1.0, 0.88, 0.78],
      FX_MAJORS: [1.0, 0.9, 0.75],
    });
  });
});
