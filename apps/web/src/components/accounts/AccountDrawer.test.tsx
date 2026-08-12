import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import AccountDrawer from './AccountDrawer';
import { renderWithQueryClient } from '@/test/render';
import type { AccountConfig, JobSummary } from '@/lib/types';

const account: AccountConfig = {
  name: 'mock-facts',
  platform: 'mock',
  vertical: 'animal',
  keywords: ['深海生物'],
  cron: '0 9 * * *',
  style_prompt: 'friendly',
  human_review: false,
  max_posts_per_day: 1,
  language: 'zh',
};

const jobs: JobSummary[] = [];

function renderDrawer(onLanguageChange?: (a: AccountConfig, language: 'zh' | 'en' | 'ja' | 'ko') => void) {
  return renderWithQueryClient(
    <MemoryRouter>
      <AccountDrawer
        account={account}
        jobs={jobs}
        onClose={() => undefined}
        onTrigger={() => undefined}
        onLanguageChange={onLanguageChange}
      />
    </MemoryRouter>,
  );
}

describe('AccountDrawer post language', () => {
  it('lets the operator switch an existing account to another language', async () => {
    const onLanguageChange = vi.fn();
    renderDrawer(onLanguageChange);

    await userEvent.selectOptions(await screen.findByLabelText('推文语言'), 'en');

    expect(onLanguageChange).toHaveBeenCalledWith(account, 'en');
  });

  it('shows the language read-only when editing is not wired up', async () => {
    renderDrawer();

    expect(await screen.findByText('简体中文')).toBeInTheDocument();
    expect(screen.queryByLabelText('推文语言')).not.toBeInTheDocument();
  });
});
