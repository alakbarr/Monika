import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

function createMockAudioContext(state: AudioContextState = 'running', shouldResumeReject = false) {
  const oscNodes: Array<{
    type: OscillatorType;
    frequency: { setValueAtTime: ReturnType<typeof vi.fn>; exponentialRampToValueAtTime: ReturnType<typeof vi.fn> };
    connect: ReturnType<typeof vi.fn>;
    start: ReturnType<typeof vi.fn>;
    stop: ReturnType<typeof vi.fn>;
  }> = [];
  const gainNodes: Array<{
    gain: { value: number; setValueAtTime: ReturnType<typeof vi.fn>; exponentialRampToValueAtTime: ReturnType<typeof vi.fn> };
    connect: ReturnType<typeof vi.fn>;
  }> = [];

  const resume = vi.fn().mockImplementation(() =>
    shouldResumeReject ? Promise.reject(new Error('autoplay blocked')) : Promise.resolve(),
  );

  class MockAudioContext {
    currentTime = 1.5;
    state = state;
    destination = {};
    resume = resume;
    createGain = vi.fn(() => {
      const node = {
        gain: {
          value: 1,
          setValueAtTime: vi.fn(),
          exponentialRampToValueAtTime: vi.fn(),
        },
        connect: vi.fn(),
      };
      gainNodes.push(node);
      return node;
    });
    createOscillator = vi.fn(() => {
      const osc = {
        type: 'sine' as OscillatorType,
        frequency: {
          setValueAtTime: vi.fn(),
          exponentialRampToValueAtTime: vi.fn(),
        },
        connect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
      };
      oscNodes.push(osc);
      return osc;
    });
  }

  return { MockAudioContext, oscNodes, gainNodes, resume };
}

describe('soundEffects SoundEngine', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('initializes mute state from localStorage and unlocks via window events', async () => {
    localStorage.setItem('monika_audio_muted', 'true');
    const { MockAudioContext, gainNodes, resume } = createMockAudioContext('suspended', true);
    vi.stubGlobal('AudioContext', MockAudioContext);

    const { sounds } = await import('../soundEffects');
    expect(sounds.getMuted()).toBe(true);

    // Ignored when muted
    sounds.playClick();
    sounds.playAlert();
    sounds.playTradeChime();
    expect(gainNodes).toHaveLength(0);

    // Global unlock listener unlocks audio context even when muted
    window.dispatchEvent(new Event('pointerdown'));
    expect(gainNodes).toHaveLength(1);
    expect(gainNodes[0].gain.value).toBe(0);
    expect(resume).toHaveBeenCalled();

    // Unmute updates masterGain
    expect(sounds.toggleMute()).toBe(false);
    expect(gainNodes[0].gain.setValueAtTime).toHaveBeenCalledWith(0.65, 1.5);
    expect(localStorage.getItem('monika_audio_muted')).toBe('false');
  });

  it('synthesizes typewriter, toggle, shutter, bell, alert, and trade chime waveforms', async () => {
    const { MockAudioContext, oscNodes, gainNodes } = createMockAudioContext('running');
    vi.stubGlobal('AudioContext', MockAudioContext);

    const { sounds } = await import('../soundEffects');
    expect(sounds.getMuted()).toBe(false);

    sounds.unlock();
    expect(gainNodes[0].gain.value).toBe(0.65);

    sounds.playClick('typewriter');
    sounds.playClick('toggle');
    sounds.playClick('shutter');
    sounds.playClick('bell');
    sounds.playAlert();
    sounds.playTradeChime();

    expect(oscNodes).toHaveLength(6);
    expect(oscNodes[0].frequency.setValueAtTime).toHaveBeenCalledWith(220, 1.5);
    expect(oscNodes[2].frequency.setValueAtTime).toHaveBeenCalledWith(160, 1.5);
    expect(oscNodes[3].frequency.setValueAtTime).toHaveBeenCalledWith(880, 1.5);
    expect(oscNodes[4].type).toBe('triangle');
    expect(oscNodes[4].frequency.setValueAtTime).toHaveBeenCalledWith(523.25, 1.5);
    expect(oscNodes[5].frequency.setValueAtTime).toHaveBeenCalledWith(880.0, 1.5 + 0.085);
  });

  it('supports webkitAudioContext fallback, suspended unlock, and catches synthesis/storage errors', async () => {
    const { MockAudioContext, resume } = createMockAudioContext('suspended', false);
    vi.stubGlobal('AudioContext', undefined);
    (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext =
      MockAudioContext as unknown as typeof AudioContext;

    const { sounds } = await import('../soundEffects');
    sounds.unlock();
    expect(resume).toHaveBeenCalledTimes(2); // once in initContext, once in unlock

    // Force createOscillator to throw in playClick, playAlert, playTradeChime
    const ctxInstance = (sounds as unknown as { ctx: { createOscillator: () => never } }).ctx;
    ctxInstance.createOscillator = () => {
      throw new Error('audio restricted');
    };
    expect(() => sounds.playClick()).not.toThrow();
    expect(() => sounds.playAlert()).not.toThrow();
    expect(() => sounds.playTradeChime()).not.toThrow();

    // Force localStorage.setItem to throw in toggleMute
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    expect(sounds.toggleMute()).toBe(true);
    expect(sounds.toggleMute()).toBe(false);

    delete (window as unknown as { webkitAudioContext?: unknown }).webkitAudioContext;
  });

  it('falls back to ctx.destination when masterGain initialization fails on first unlock', async () => {
    const { MockAudioContext, oscNodes, gainNodes } = createMockAudioContext('running');
    const OrigMock = MockAudioContext;
    class FailingMasterGainAudioContext extends OrigMock {
      private gainAttempts = 0;
      override createGain = vi.fn(() => {
        this.gainAttempts += 1;
        if (this.gainAttempts === 1) {
          throw new Error('master gain unavailable');
        }
        const node = {
          gain: {
            value: 1,
            setValueAtTime: vi.fn(),
            exponentialRampToValueAtTime: vi.fn(),
          },
          connect: vi.fn(),
        };
        gainNodes.push(node);
        return node;
      });
    }
    vi.stubGlobal('AudioContext', FailingMasterGainAudioContext);

    const { sounds } = await import('../soundEffects');
    expect(() => sounds.unlock()).toThrow('master gain unavailable');

    sounds.playClick('typewriter');
    sounds.playClick('shutter');
    sounds.playClick('bell');
    sounds.playAlert();
    sounds.playTradeChime();

    expect(oscNodes).toHaveLength(5);
    expect(gainNodes).toHaveLength(5);
    for (const g of gainNodes) {
      expect(g.connect).toHaveBeenCalled();
    }
  });

  it('handles missing AudioContext and SSR window === undefined cleanly', async () => {
    vi.stubGlobal('AudioContext', undefined);
    delete (window as unknown as { webkitAudioContext?: unknown }).webkitAudioContext;
    const { sounds: noAudio } = await import('../soundEffects');
    noAudio.unlock();
    noAudio.playClick();
    noAudio.playAlert();
    noAudio.playTradeChime();
    expect(noAudio.toggleMute()).toBe(true);

    vi.resetModules();
    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      const { sounds: ssrSounds } = await import('../soundEffects');
      expect(ssrSounds.getMuted()).toBe(false);
      ssrSounds.unlock();
      ssrSounds.playClick();
      expect(ssrSounds.toggleMute()).toBe(true);
    } finally {
      vi.stubGlobal('window', originalWindow);
    }
  });

  it('restores saved volume and cues from localStorage and clamps/handles malformed cue JSON', async () => {
    vi.resetModules();
    localStorage.setItem('monika_audio_volume', '0.4');
    localStorage.setItem('monika_audio_cues', JSON.stringify({ click: false, alert: true, trade: false }));
    const { sounds: restored } = await import('../soundEffects');
    expect(restored.getSettings()).toEqual({
      muted: false,
      volume: 0.4,
      cues: { click: false, alert: true, trade: false },
    });

    vi.resetModules();
    localStorage.setItem('monika_audio_volume', 'not-a-number');
    localStorage.setItem('monika_audio_cues', '{invalid-json');
    const { sounds: recovered } = await import('../soundEffects');
    expect(recovered.getSettings()).toEqual({
      muted: false,
      volume: 0.65,
      cues: { click: true, alert: true, trade: true },
    });

    const spy = vi.fn();
    const unsub = recovered.subscribe(spy);
    recovered.setMuted(true);
    recovered.setVolume(2.0);
    recovered.setCueEnabled('alert', false);
    expect(spy).toHaveBeenCalledTimes(3);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    expect(() => recovered.setVolume(0.5)).not.toThrow();
    expect(() => recovered.setCueEnabled('trade', true)).not.toThrow();
    unsub();
  });
});
