import { config } from './config';

/** Demo actor allowlist agreed with backend. A demo selector, NOT authentication. */
export const DEMO_ACTOR_IDS = ['demo_ceo', 'demo_cfo'] as const;

const STORAGE_KEY = 'alfa-hack.demo-actor-id';
// Stored when the user explicitly resets the role, so VITE_DEMO_ACTOR_ID does not come back.
const NO_ACTOR = '';
// Used when localStorage is blocked (private mode, sandboxed previews).
let memoryActorId: string | null | undefined;

/** Explicit user choice (including "no role") wins over the VITE_DEMO_ACTOR_ID default. */
export function getDemoActorId(): string | null {
  if (memoryActorId !== undefined) return memoryActorId;
  let stored: string | null = null;
  try {
    stored = window.localStorage.getItem(STORAGE_KEY);
  } catch {
    // Fall through to the default.
  }
  if (stored === null) return config.demoActorId;
  return stored === NO_ACTOR ? null : stored;
}

export function setDemoActorId(actorId: string | null): void {
  memoryActorId = actorId;
  try {
    window.localStorage.setItem(STORAGE_KEY, actorId ?? NO_ACTOR);
  } catch {
    // Keep the in-memory value only.
  }
}

/** Test helper: forget the in-memory choice to simulate a page reload. */
export function resetDemoActorMemory(): void {
  memoryActorId = undefined;
}
