import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import Jobs from './Jobs';
import { renderWithQueryClient } from '@/test/render';
import { server } from '@/test/server';
import type { AccountConfig, JobSummary } from '@/lib/types';

/** Exactly what the backend returns for a job that failed before drafting. */
const failedJob: JobSummary = {
  job_id: '84452716-115a-4a51-9ea2-bf0f45444410',
  account_name: '动物',
  status: 'failed',
  topic: '',
  error: 'pipeline failed',
  retry_count: 0,
  created_at: '2026-08-11T08:43:55.527771',
  updated_at: '2026-08-11T08:44:00.052901',
};

const account: AccountConfig = {
  name: '动物',
  platform: 'xhs',
  vertical: 'animal',
  keywords: ['深海生物'],
  cron: '0 9 * * *',
  style_prompt: '',
  human_review: true,
  max_posts_per_day: 1,
  language: 'zh',
};

function renderJobs(entry = '/jobs') {
  server.use(
    http.get('/api/jobs', () => HttpResponse.json([failedJob])),
    http.get('/api/accounts', () => HttpResponse.json([account])),
  );
  return renderWithQueryClient(
    <MemoryRouter initialEntries={[entry]}>
      <Jobs />
    </MemoryRouter>,
  );
}

describe('Jobs page', () => {
  it('lists a failed job that never got a topic', async () => {
    renderJobs();

    expect(await screen.findByText('pipeline failed')).toBeInTheDocument();
  });

  it('keeps the job visible when filtered by a non-ASCII account name', async () => {
    renderJobs(`/jobs?account=${encodeURIComponent('动物')}`);

    expect(await screen.findByText('pipeline failed')).toBeInTheDocument();
  });

  it('applies the q parameter the topbar search navigates with', async () => {
    renderJobs(`/jobs?status=failed&q=${failedJob.job_id}`);

    expect(await screen.findByText('pipeline failed')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('搜索 job_id / topic…')).toHaveValue(failedJob.job_id);
  });

  it('drops a job that matches no filter so the empty state can explain why', async () => {
    renderJobs('/jobs?q=no-such-job');

    expect(await screen.findByText('没有符合条件的工单')).toBeInTheDocument();
  });

  /* a job that failed before drafting has no history and an almost empty state */
  it('opens the detail drawer for a job with no history or draft', async () => {
    const user = userEvent.setup();
    server.use(
      http.get(`/api/jobs/${failedJob.job_id}`, () =>
        HttpResponse.json({
          ...failedJob,
          judge: null,
          state: {
            topic: null,
            materials: [],
            draft: null,
            judge: null,
            publish_result: null,
          },
          history: [],
        }),
      ),
    );
    renderJobs();

    await user.click(await screen.findByRole('button', { name: '详情' }));

    expect(await screen.findByText('工单详情')).toBeInTheDocument();
    expect(screen.getByText(failedJob.job_id)).toBeInTheDocument();
  });
});
