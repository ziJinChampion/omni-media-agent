import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it } from 'vitest';
import { getJobs, isMockMode, setMockMode } from './api';
import { server } from '@/test/server';
import type { JobSummary } from './types';

const realJob: JobSummary = {
  job_id: '84452716-115a-4a51-9ea2-bf0f45444410',
  account_name: '动物',
  status: 'failed',
  topic: '',
  error: 'pipeline failed',
  retry_count: 0,
  created_at: '2026-08-11T08:43:55.527771+00:00',
  updated_at: '2026-08-11T08:44:00.052901+00:00',
};

afterEach(() => setMockMode(false));

describe('mock-data fallback', () => {
  it('serves mock data when the backend is unreachable', async () => {
    server.use(http.get('/api/jobs', () => HttpResponse.error()));

    const jobs = await getJobs();

    expect(isMockMode()).toBe(true);
    expect(jobs.some((job) => job.job_id === realJob.job_id)).toBe(false);
  });

  it('switches back to real data once the backend answers again', async () => {
    server.use(http.get('/api/jobs', () => HttpResponse.error()));
    await getJobs();
    expect(isMockMode()).toBe(true);

    server.use(http.get('/api/jobs', () => HttpResponse.json([realJob])));
    const jobs = await getJobs();

    expect(isMockMode()).toBe(false);
    expect(jobs).toEqual([realJob]);
  });

  it('treats a 4xx as a reachable backend and reports it to the caller', async () => {
    setMockMode(true);
    server.use(http.get('/api/jobs', () => HttpResponse.json({ detail: 'nope' }, { status: 422 })));

    await expect(getJobs()).rejects.toThrow();
    expect(isMockMode()).toBe(false);
  });
});
