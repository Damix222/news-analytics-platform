import { getDemoActorId } from './demoActor';

/**
 * Last analysis_id per (demo actor, company, article) for this browser tab, so a reload
 * reopens the accepted analysis instead of starting a new one. Storage may be blocked.
 */
const PREFIX = 'alfa-hack.analysis';

function key(companyId: string, newsId: string): string | null {
  const actorId = getDemoActorId();
  return actorId ? `${PREFIX}:${actorId}:${companyId}:${newsId}` : null;
}

export function recallAnalysisId(companyId: string, newsId: string): string | null {
  const k = key(companyId, newsId);
  if (!k) return null;
  try {
    return window.sessionStorage.getItem(k);
  } catch {
    return null;
  }
}

export function rememberAnalysisId(companyId: string, newsId: string, analysisId: string): void {
  const k = key(companyId, newsId);
  if (!k) return;
  try {
    window.sessionStorage.setItem(k, analysisId);
  } catch {
    // Without storage a reload simply offers a new run.
  }
}

export function forgetAnalysisId(companyId: string, newsId: string, analysisId: string): void {
  const k = key(companyId, newsId);
  if (!k) return;
  try {
    // Only the id that turned out to be gone, not a newer one from another run.
    if (window.sessionStorage.getItem(k) === analysisId) window.sessionStorage.removeItem(k);
  } catch {
    // Nothing stored.
  }
}
