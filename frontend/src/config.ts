export type ApiMode = 'live' | 'fixtures';

export interface AppConfig {
  /** Prefix before `/api/v1`, without trailing slash. Empty = same origin. */
  apiBaseUrl: string;
  mode: ApiMode;
  /** Sent as X-Demo-Actor-Id. Demo selector only, not authentication. */
  demoActorId: string | null;
}

type Env = Partial<Record<'VITE_API_BASE_URL' | 'VITE_API_MODE' | 'VITE_DEMO_ACTOR_ID', string>>;

export function readConfig(env: Env): AppConfig {
  const rawMode = env.VITE_API_MODE?.trim() || 'live';
  if (rawMode !== 'live' && rawMode !== 'fixtures') {
    // Never fall back to fixtures silently: synthetic data must be an explicit choice.
    throw new Error(`VITE_API_MODE должен быть "live" или "fixtures", получено "${rawMode}"`);
  }
  return {
    apiBaseUrl: (env.VITE_API_BASE_URL ?? '').trim().replace(/\/+$/, ''),
    mode: rawMode,
    demoActorId: env.VITE_DEMO_ACTOR_ID?.trim() || null,
  };
}

export const config: AppConfig = readConfig(import.meta.env);
