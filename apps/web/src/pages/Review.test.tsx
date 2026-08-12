import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Review from './Review';

vi.mock('@/lib/hooks', () => {
  const account = {
    name: 'review-account',
    platform: 'mock',
    vertical: 'animal',
    keywords: ['狐狸'],
    cron: '0 9 * * *',
    style_prompt: 'friendly',
    human_review: true,
    max_posts_per_day: 1,
    language: 'zh',
  };
  const summaries = [
    {
      job_id: 'job-one',
      account_name: account.name,
      status: 'awaiting_human',
      topic: 'first review job',
      error: null,
      retry_count: 0,
      created_at: '2026-08-04T09:00:00Z',
      updated_at: '2026-08-04T09:00:00Z',
    },
    {
      job_id: 'job-two',
      account_name: account.name,
      status: 'awaiting_human',
      topic: 'second review job',
      error: null,
      retry_count: 0,
      created_at: '2026-08-04T09:01:00Z',
      updated_at: '2026-08-04T09:01:00Z',
    },
  ];
  const detail = (jobId: string) => ({
    ...summaries.find((job) => job.job_id === jobId),
    state: {
      topic: null,
      materials: [],
      draft: { title: 'Review draft', body: 'Body', tags: [], image_urls: [] },
      judge: null,
      publish_result: null,
    },
    history: [],
  });
  return {
    useAccounts: () => ({ data: [account] }),
    useJobs: () => ({ data: summaries }),
    useJobDetail: (jobId: string | null) => ({
      data: jobId ? detail(jobId) : null,
      isError: false,
      isLoading: false,
    }),
    useApproveJob: () => ({ isPending: false, mutate: vi.fn() }),
    useRejectJob: () => ({ isPending: false, mutate: vi.fn() }),
  };
});

function LocationProbe() {
  return <output data-testid="location">{useLocation().search}</output>;
}

function renderReview() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/review?focus=job-one']}>
        <Review />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('Review keyboard navigation', () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('moves focus to the next queued job on ArrowRight', async () => {
    renderReview();

    expect(await screen.findByText('first review job')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'ArrowRight' });

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('?focus=job-two');
    });
  });
});
