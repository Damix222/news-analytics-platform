import { describe, expect, it } from 'vitest';
import { readConfig } from './config';

describe('readConfig', () => {
  it('defaults to live mode, same origin, no actor', () => {
    expect(readConfig({})).toEqual({ apiBaseUrl: '', mode: 'live', demoActorId: null });
  });

  it('trims the base URL trailing slash', () => {
    expect(readConfig({ VITE_API_BASE_URL: 'https://api.example/ ' }).apiBaseUrl).toBe('https://api.example');
  });

  it('refuses an unknown mode instead of silently using fixtures', () => {
    expect(() => readConfig({ VITE_API_MODE: 'demo' })).toThrow();
  });
});
