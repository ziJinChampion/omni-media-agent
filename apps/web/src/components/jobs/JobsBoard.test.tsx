import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import JobsBoard from './JobsBoard';
import { ALL_STATUSES, type JobSummary } from '@/lib/types';

/** one job per backend status, so a status without a column cannot hide */
const jobs: JobSummary[] = ALL_STATUSES.map((status, i) => ({
  job_id: `job-${status}`,
  account_name: 'board-account',
  status,
  topic: `topic ${status}`,
  error: null,
  retry_count: 0,
  created_at: `2026-08-11T0${i}:00:00+00:00`,
  updated_at: `2026-08-11T0${i}:00:00+00:00`,
}));

function renderBoard() {
  return render(
    <MemoryRouter>
      <JobsBoard
        jobs={jobs}
        loading={false}
        platformOf={() => 'mock'}
        isFiltered={false}
        onReset={() => {}}
        onOpen={() => {}}
      />
    </MemoryRouter>,
  );
}

describe('JobsBoard', () => {
  it('gives every backend status a column in both column modes', async () => {
    const user = userEvent.setup();
    renderBoard();

    for (const job of jobs) {
      expect(screen.getByText(job.topic)).toBeInTheDocument();
    }

    await user.click(screen.getByRole('button', { name: /仅活跃列/ }));

    for (const job of jobs) {
      expect(screen.getByText(job.topic)).toBeInTheDocument();
    }
  });
});
