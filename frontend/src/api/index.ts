import { config } from '../config';
import { getDemoActorId } from '../demoActor';
import { createApiClient, createHttpTransport } from './client';
import { createFixtureTransport } from './fixtures/transport';

export * from './client';
export * from './errors';
export type * from './types';

/** The single API entry point for the UI. Mode is chosen by VITE_API_MODE. */
export const api = createApiClient(
  config.mode === 'fixtures'
    ? createFixtureTransport({ getDemoActorId, delayMs: 250 })
    : createHttpTransport({ baseUrl: config.apiBaseUrl, getDemoActorId }),
);
