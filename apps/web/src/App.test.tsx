import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import App from './App';
import { server } from '@/test/server';
import type { AccountConfig, JobSummary } from '@/lib/types';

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

function renderApp(entry: string) {
  server.use(
    http.get('/api/health', () => HttpResponse.json({ status: 'ok' })),
    http.get('/api/accounts', () => HttpResponse.json([account])),
    http.get('/api/accounts/:name/credentials', () =>
      HttpResponse.json({ detail: 'not found' }, { status: 404 }),
    ),
    http.get('/api/jobs', ({ request }) => {
      const status = new URL(request.url).searchParams.get('status');
      if (status && status !== failedJob.status) return HttpResponse.json([]);
      return HttpResponse.json([failedJob]);
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('page navigation', () => {
  it('shows the jobs table when navigating in from another page', async () => {
    const user = userEvent.setup();
    renderApp('/dashboard');

    await user.click(await screen.findByRole('link', { name: /内容工单/ }));

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: '内容工单', level: 2 })).toBeInTheDocument();
    });
    expect(await screen.findByText('pipeline failed')).toBeInTheDocument();
  });
});
