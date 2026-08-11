import { useEffect, useState } from 'react';
import { LoaderCircle, RefreshCw, Save } from 'lucide-react';
import { toast } from 'sonner';
import { useQueryClient } from '@tanstack/react-query';
import {
  isTerminalLoginStatus,
  queryKeys,
  useCredentials,
  useSaveCredentials,
  useStartXhsLogin,
  useXhsLoginStatus,
} from '@/lib/hooks';
import { cn } from '@/lib/utils';

const SESSION_LABELS = {
  missing: '未配置',
  valid: '会话有效',
  expired: '会话已过期',
  login_in_progress: '登录进行中',
  error: '会话异常',
} as const;

const LOGIN_LABELS = {
  pending: '正在打开登录浏览器',
  waiting_for_user: '等待扫码或验证',
  succeeded: '登录成功',
  failed: '登录失败',
  timed_out: '登录超时',
} as const;

function formatTimestamp(value: string | null | undefined): string {
  if (!value) return '暂无';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '暂无';
  return date.toISOString().slice(0, 16).replace('T', ' ');
}

function isNotFound(error: unknown): boolean {
  return (error as { status?: number } | null)?.status === 404;
}

export default function XhsSessionPanel({ accountName }: { accountName: string }) {
  const queryClient = useQueryClient();
  const credentials = useCredentials(accountName);
  const saveCredentials = useSaveCredentials(accountName);
  const startLogin = useStartXhsLogin(accountName);
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [loginId, setLoginId] = useState<string | null>(null);
  const login = useXhsLoginStatus(accountName, loginId);
  const loginStatus = login.data?.status;
  const loginIsActive = !!loginId && (!loginStatus || !isTerminalLoginStatus(loginStatus));

  useEffect(() => {
    if (loginStatus === 'succeeded') {
      void queryClient.invalidateQueries({ queryKey: queryKeys.credentials(accountName) });
    }
  }, [accountName, loginStatus, queryClient]);

  const save = () => {
    if (!identifier.trim()) {
      toast.error('请输入登录账号');
      return;
    }
    saveCredentials.mutate(
      { login_identifier: identifier.trim(), ...(password ? { password } : {}) },
      {
        onSuccess: () => {
          toast.success('凭据已保存');
        },
        onError: () => toast.error('保存凭据失败'),
        onSettled: () => setPassword(''),
      },
    );
  };

  const relogin = () => {
    startLogin.mutate(undefined, {
      onSuccess: ({ login_id }) => setLoginId(login_id),
      onError: () => toast.error('重新登录失败，请稍后重试'),
    });
  };

  const credential = credentials.data;
  const credentialMissing = credentials.isError && isNotFound(credentials.error);
  const credentialStatus = credential
    ? SESSION_LABELS[credential.session_status]
    : credentialMissing
      ? '尚未配置'
      : credentials.isError
        ? '读取失败'
        : '正在读取';

  return (
    <section aria-labelledby="xhs-session-title" className="rounded-[12px] border border-border-subtle bg-glass p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4 id="xhs-session-title" className="text-[11px] font-semibold uppercase tracking-wider text-text-muted">登录会话</h4>
          <p className="mt-1 text-[12px] text-text-secondary">
            已保存账号：<span className="font-mono text-text-primary">{credential?.login_identifier_masked ?? '尚未保存'}</span>
          </p>
        </div>
        <span
          className={cn(
            'rounded-full border px-2.5 py-0.5 text-[11px] font-medium',
            credential?.session_status === 'valid'
              ? 'border-status-published/30 bg-status-published/10 text-status-published'
              : 'border-status-awaiting/30 bg-status-awaiting/10 text-status-awaiting',
          )}
        >
          {credentialStatus}
        </span>
      </div>

      <p className="mt-2 text-[11px] text-text-muted">上次刷新：{formatTimestamp(credential?.session_updated_at)}</p>
      {credentialMissing && (
        <p className="mt-1 text-[11px] text-text-secondary">
          直接点击「扫码登录」即可完成登录并保存登录态，下方账号密码为可选项。
        </p>
      )}
      {credential?.last_login_error && <p className="mt-1 text-[11px] text-status-failed">{credential.last_login_error}</p>}

      <div className="mt-4 grid gap-3">
        <label className="grid gap-1 text-[11px] text-text-secondary">
          登录账号<span className="ml-1 text-text-muted">可选</span>
          <input
            aria-label="登录账号"
            value={identifier}
            onChange={(event) => setIdentifier(event.target.value)}
            placeholder="输入新的账号或手机号"
            autoComplete="username"
            className="rounded-[8px] border border-border-subtle bg-void/60 px-3 py-2 text-[12px] text-text-primary outline-none placeholder:text-text-muted focus:border-accent-violet"
          />
        </label>
        <label className="grid gap-1 text-[11px] text-text-secondary">
          密码
          <input
            aria-label="密码"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="留空以保留现有密码"
            autoComplete="current-password"
            className="rounded-[8px] border border-border-subtle bg-void/60 px-3 py-2 text-[12px] text-text-primary outline-none placeholder:text-text-muted focus:border-accent-violet"
          />
        </label>
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={save}
          disabled={saveCredentials.isPending}
          className="flex items-center gap-1.5 rounded-[8px] border border-border-subtle px-3 py-2 text-[12px] text-text-secondary transition-colors hover:bg-elevated hover:text-text-primary disabled:cursor-not-allowed disabled:opacity-60"
        >
          {saveCredentials.isPending ? <LoaderCircle size={13} className="animate-spin" /> : <Save size={13} />}
          保存凭据
        </button>
        <button
          type="button"
          onClick={relogin}
          disabled={startLogin.isPending || loginIsActive}
          className="flex items-center gap-1.5 rounded-[8px] bg-xhs px-3 py-2 text-[12px] font-medium text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {startLogin.isPending || loginIsActive ? <LoaderCircle size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          {credential ? '重新登录' : '扫码登录'}
        </button>
      </div>

      <p className="mt-3 text-[11px] leading-relaxed text-text-muted">
        登录窗口将打开，请在浏览器内完成二维码、短信或验证码验证。登录成功后 cookie / token 会加密保存，用于后续自动发布。
      </p>
      {loginStatus && <p className="mt-2 text-[12px] text-text-primary">{LOGIN_LABELS[loginStatus]}</p>}
      {login.isError && <p className="mt-1 text-[11px] text-status-failed">登录状态获取失败，请稍后重试。</p>}
    </section>
  );
}
