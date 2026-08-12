/**
 * API client for the omni-media-agent admin console.
 *
 * Every request tries the real backend (`API_BASE`, 5s timeout). A transport
 * failure falls back to the built-in mock dataset and flips the global
 * `mockMode` flag (drives the Sidebar status card and the ErrorBanner).
 * The fallback is never permanent: each call retries the backend and clears
 * the flag as soon as one succeeds, so a single blip cannot leave the console
 * showing demo data for the rest of the session.
 */

import type {
  AccountConfig,
  AccountCreateRequest,
  CredentialPublic,
  HealthResponse,
  InteractiveLoginPublic,
  JobDetail,
  JobsFilter,
  JobSummary,
  PostLanguage,
  TriggerResponse,
} from './types';
import {
  mockApproveJob,
  mockCreateAccount,
  mockDeleteAccount,
  mockGetAccounts,
  mockGetHealth,
  mockGetJob,
  mockGetJobs,
  mockRejectJob,
  mockRetryJob,
  mockTriggerAccount,
  mockUpdateAccountLanguage,
} from './mock-data';

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? '/api';

const TIMEOUT_MS = 5_000;

/* ------------------------------------------------------------------ */
/* mock-mode flag (module store + subscribers)                         */
/* ------------------------------------------------------------------ */

let mockMode = false;
const listeners = new Set<(v: boolean) => void>();

export function isMockMode(): boolean {
  return mockMode;
}

export function setMockMode(v: boolean) {
  if (mockMode === v) return;
  mockMode = v;
  listeners.forEach((fn) => fn(v));
}

export function subscribeMockMode(fn: (v: boolean) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/* ------------------------------------------------------------------ */
/* low-level fetch                                                     */
/* ------------------------------------------------------------------ */

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      signal: ctrl.signal,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    });
    if (!res.ok) {
      const text = await res.text().catch(() => '');
      throw new ApiError(res.status, text || `HTTP ${res.status}`);
    }
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Run the real request; on a transport failure mark mock mode and run the mock
 * implementation instead. ApiError with 4xx status (e.g. 409 conflicts from
 * approve/reject) is re-thrown — that's a business error, not a fallback case.
 *
 * Any answer from the backend (including a 4xx) proves it is reachable and
 * clears mock mode, so the console recovers on its own once the API is back.
 */
async function withFallback<T>(real: () => Promise<T>, mock: () => Promise<T>): Promise<T> {
  if (!API_BASE) {
    setMockMode(true);
    return mock();
  }
  try {
    const out = await real();
    setMockMode(false);
    return out;
  } catch (err) {
    if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
      setMockMode(false);
      throw err;
    }
    setMockMode(true);
    return mock();
  }
}

/* ------------------------------------------------------------------ */
/* public API                                                          */
/* ------------------------------------------------------------------ */

export function getHealth(): Promise<HealthResponse> {
  return withFallback(() => request('/health'), mockGetHealth);
}

export function getAccounts(): Promise<AccountConfig[]> {
  return withFallback(() => request('/accounts'), mockGetAccounts);
}

export function createAccount(account: AccountCreateRequest): Promise<AccountConfig> {
  return withFallback(
    () => request('/accounts', { method: 'POST', body: JSON.stringify(account) }),
    () => mockCreateAccount(account),
  );
}

export function updateAccountLanguage(
  name: string,
  language: PostLanguage,
): Promise<AccountConfig> {
  return withFallback(
    () =>
      request(`/accounts/${encodeURIComponent(name)}`, {
        method: 'PATCH',
        body: JSON.stringify({ language }),
      }),
    () => mockUpdateAccountLanguage(name, language),
  );
}

export function deleteAccount(name: string): Promise<void> {
  return withFallback(
    () => request(`/accounts/${encodeURIComponent(name)}`, { method: 'DELETE' }),
    () => mockDeleteAccount(name),
  );
}

export function triggerAccount(name: string): Promise<TriggerResponse> {
  return withFallback(
    () => request(`/accounts/${encodeURIComponent(name)}/trigger`, { method: 'POST' }),
    () => mockTriggerAccount(name),
  );
}

export function getJobs(filters: JobsFilter = {}): Promise<JobSummary[]> {
  const params = new URLSearchParams();
  if (filters.account) params.set('account', filters.account);
  if (filters.status) {
    const s = Array.isArray(filters.status) ? filters.status.join(',') : filters.status;
    params.set('status', s);
  }
  if (filters.limit) params.set('limit', String(filters.limit));
  const qs = params.toString();
  return withFallback(() => request(`/jobs${qs ? `?${qs}` : ''}`), () => mockGetJobs(filters));
}

export function getJob(jobId: string): Promise<JobDetail> {
  return withFallback(() => request(`/jobs/${encodeURIComponent(jobId)}`), () => mockGetJob(jobId));
}

export function approveJob(jobId: string): Promise<JobSummary> {
  return withFallback(
    () => request(`/jobs/${encodeURIComponent(jobId)}/approve`, { method: 'POST' }),
    () => mockApproveJob(jobId),
  );
}

export function rejectJob(jobId: string, reason?: string): Promise<JobSummary> {
  return withFallback(
    () =>
      request(`/jobs/${encodeURIComponent(jobId)}/reject`, {
        method: 'POST',
        body: JSON.stringify(reason ? { reason } : {}),
      }),
    () => mockRejectJob(jobId, reason),
  );
}

/** Republish a failed job from the draft it already produced. */
export function retryJob(jobId: string): Promise<JobSummary> {
  return withFallback(
    () => request(`/jobs/${encodeURIComponent(jobId)}/retry`, { method: 'POST' }),
    () => mockRetryJob(jobId),
  );
}

/* ------------------------------------------------------------------ */
/* XHS credentials and interactive login (never use browser mock data) */
/* ------------------------------------------------------------------ */

export function getCredentials(name: string): Promise<CredentialPublic> {
  return request(`/accounts/${encodeURIComponent(name)}/credentials`);
}

export function saveCredentials(
  name: string,
  credentials: { login_identifier: string; password?: string },
): Promise<CredentialPublic> {
  return request(`/accounts/${encodeURIComponent(name)}/credentials`, {
    method: 'POST',
    body: JSON.stringify(credentials),
  });
}

export function startXhsLogin(name: string): Promise<{ login_id: string }> {
  return request(`/accounts/${encodeURIComponent(name)}/xhs/login`, { method: 'POST' });
}

export function getXhsLogin(name: string, loginId: string): Promise<InteractiveLoginPublic> {
  return request(`/accounts/${encodeURIComponent(name)}/xhs/login/${encodeURIComponent(loginId)}`);
}
