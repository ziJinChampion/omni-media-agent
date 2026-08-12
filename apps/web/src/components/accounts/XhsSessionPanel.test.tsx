import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { Toaster } from 'sonner';
import { describe, expect, it } from 'vitest';
import AccountDrawer from './AccountDrawer';
import XhsSessionPanel from './XhsSessionPanel';
import { renderWithQueryClient } from '@/test/render';
import { server } from '@/test/server';
import type { AccountConfig, CredentialPublic, JobSummary } from '@/lib/types';

const credential: CredentialPublic = {
  account_name: 'xhs-facts',
  platform: 'xhs',
  login_identifier_masked: 'x***@example.com',
  session_status: 'expired',
  session_updated_at: '2026-08-04T08:30:00Z',
  last_login_error: null,
};

const account = (platform: AccountConfig['platform']): AccountConfig => ({
  name: `${platform}-facts`,
  platform,
  vertical: 'animal',
  keywords: ['狐狸'],
  cron: '0 9 * * *',
  style_prompt: 'friendly',
  human_review: false,
  max_posts_per_day: 1,
  language: 'zh',
});

const jobs: JobSummary[] = [];

function renderPanel() {
  server.use(http.get('/api/accounts/xhs-facts/credentials', () => HttpResponse.json(credential)));
  return renderWithQueryClient(<XhsSessionPanel accountName="xhs-facts" />);
}

describe('XhsSessionPanel', () => {
  it('starts relogin and displays waiting state', async () => {
    server.use(
      http.post('/api/accounts/xhs-facts/xhs/login', () => HttpResponse.json({ login_id: 'login-1' }, { status: 202 })),
      http.get('/api/accounts/xhs-facts/xhs/login/login-1', () => HttpResponse.json({
        login_id: 'login-1', account_name: 'xhs-facts', status: 'waiting_for_user', error: null,
        created_at: '2026-08-04T09:00:00Z', updated_at: '2026-08-04T09:00:01Z', finished_at: null,
      })),
    );
    renderPanel();

    await userEvent.click(await screen.findByRole('button', { name: '重新登录' }));

    expect(await screen.findByText('等待扫码或验证')).toBeInTheDocument();
  });

  it('never renders a stored password into the password input', async () => {
    renderPanel();

    const password = await screen.findByLabelText('密码');
    expect(password).toHaveValue('');
    expect(password).not.toHaveAttribute('value', 'stored-secret');
  });

  it('shows an actionable not-configured state for a missing credential', async () => {
    server.use(
      http.get(
        '/api/accounts/xhs-facts/credentials',
        () => HttpResponse.json({ detail: 'not found' }, { status: 404 }),
      ),
    );
    renderWithQueryClient(<XhsSessionPanel accountName="xhs-facts" />);

    expect(await screen.findByText('尚未配置')).toBeInTheDocument();
    expect(
      screen.getByText('直接点击「扫码登录」即可完成登录并保存登录态，下方账号密码为可选项。'),
    ).toBeInTheDocument();
    expect(screen.queryByText('正在读取')).not.toBeInTheDocument();
  });

  it('shows the server-masked identifier after saving credentials', async () => {
    server.use(
      http.post('/api/accounts/xhs-facts/credentials', () => HttpResponse.json({
        ...credential, login_identifier_masked: 'n***@example.com', session_status: 'missing',
      })),
    );
    renderPanel();

    await userEvent.type(await screen.findByLabelText('登录账号'), 'new@example.com');
    await userEvent.click(screen.getByRole('button', { name: '保存凭据' }));

    expect(await screen.findByText('n***@example.com')).toBeInTheDocument();
  });

  it('clears the password after a failed credential save', async () => {
    server.use(
      http.get('/api/accounts/xhs-facts/credentials', () => HttpResponse.json(credential)),
      http.post('/api/accounts/xhs-facts/credentials', () => HttpResponse.json({ detail: 'invalid credentials' }, { status: 422 })),
    );
    renderWithQueryClient(
      <>
        <XhsSessionPanel accountName="xhs-facts" />
        <Toaster />
      </>,
    );

    await userEvent.type(await screen.findByLabelText('登录账号'), 'new@example.com');
    await userEvent.type(screen.getByLabelText('密码'), 'new-password');
    await userEvent.click(screen.getByRole('button', { name: '保存凭据' }));

    expect(await screen.findByText('保存凭据失败')).toBeInTheDocument();
    expect(screen.getByLabelText('密码')).toHaveValue('');
  });

  it('does not render server response text from a failed credential save', async () => {
    const sentinel = 'credential-sentinel-secret';
    server.use(
      http.get('/api/accounts/xhs-facts/credentials', () => HttpResponse.json(credential)),
      http.post('/api/accounts/xhs-facts/credentials', () => HttpResponse.json({ detail: sentinel }, { status: 422 })),
    );
    renderWithQueryClient(
      <>
        <XhsSessionPanel accountName="xhs-facts" />
        <Toaster />
      </>,
    );

    await userEvent.type(await screen.findByLabelText('登录账号'), 'new@example.com');
    await userEvent.click(screen.getByRole('button', { name: '保存凭据' }));

    expect(await screen.findByText('保存凭据失败')).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(sentinel);
  });

  it('keeps the last refreshed metadata when login times out', async () => {
    server.use(
      http.post('/api/accounts/xhs-facts/xhs/login', () => HttpResponse.json({ login_id: 'login-timeout' }, { status: 202 })),
      http.get('/api/accounts/xhs-facts/xhs/login/login-timeout', () => HttpResponse.json({
        login_id: 'login-timeout', account_name: 'xhs-facts', status: 'timed_out', error: 'login timed out',
        created_at: '2026-08-04T09:00:00Z', updated_at: '2026-08-04T09:02:00Z', finished_at: '2026-08-04T09:02:00Z',
      })),
    );
    renderPanel();

    expect(await screen.findByText('上次刷新：2026-08-04 08:30')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '重新登录' }));
    expect(await screen.findByText('登录超时')).toBeInTheDocument();
    expect(screen.getByText('上次刷新：2026-08-04 08:30')).toBeInTheDocument();
  });

  it.each(['mock', 'douyin'] as const)('does not render the XHS panel for a %s drawer', async (platform) => {
    renderWithQueryClient(
      <MemoryRouter>
        <AccountDrawer account={account(platform)} jobs={jobs} onClose={() => undefined} onTrigger={() => undefined} />
      </MemoryRouter>,
    );

    expect(screen.queryByText('登录会话')).not.toBeInTheDocument();
  });
});
