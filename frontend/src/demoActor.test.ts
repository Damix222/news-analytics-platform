import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./config', () => ({ config: { apiBaseUrl: '', mode: 'live', demoActorId: 'demo_cfo' } }));

const { getDemoActorId, resetDemoActorMemory, setDemoActorId } = await import('./demoActor');

describe('demo actor', () => {
  beforeEach(() => {
    window.localStorage.clear();
    resetDemoActorMemory();
  });

  it('uses VITE_DEMO_ACTOR_ID until the user chooses', () => {
    expect(getDemoActorId()).toBe('demo_cfo');
  });

  it('keeps the chosen role after reload', () => {
    setDemoActorId('demo_ceo');
    resetDemoActorMemory();
    expect(getDemoActorId()).toBe('demo_ceo');
  });

  it('does not bring the env default back after an explicit reset and reload', () => {
    setDemoActorId(null);
    resetDemoActorMemory();
    expect(getDemoActorId()).toBeNull();
  });
});
