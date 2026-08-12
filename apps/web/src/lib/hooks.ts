/**
 * React Query hooks — the single data entry point for all pages.
 *
 * Job queries poll every 2s while anything is still moving and fall back to 10s
 * once everything has settled, so a running pipeline reads as live without
 * hammering the API for a board full of finished jobs.
 */

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';
import {
  ApiError,
  approveJob,
  createAccount,
  deleteAccount,
  getCredentials,
  getAccounts,
  getHealth,
  getJob,
  getJobs,
  getXhsLogin,
  isMockMode,
  rejectJob,
  retryJob,
  saveCredentials,
  startXhsLogin,
  subscribeMockMode,
  triggerAccount,
  updateAccountLanguage,
} from './api';
import { LIVE_STATUSES } from './types';
import type {
  AccountConfig,
  AccountCreateRequest,
  InteractiveLoginPublic,
  JobsFilter,
  JobStatus,
  PostLanguage,
} from './types';

export const REFETCH_INTERVAL = 10_000;
/** cadence while at least one job can still advance on its own */
export const LIVE_REFETCH_INTERVAL = 2_000;

function intervalFor(statuses: JobStatus[]): number {
  return statuses.some((s) => LIVE_STATUSES.includes(s))
    ? LIVE_REFETCH_INTERVAL
    : REFETCH_INTERVAL;
}

export const queryKeys = {
  health: ['health'] as const,
  accounts: ['accounts'] as const,
  jobs: (filters?: JobsFilter) => ['jobs', filters ?? {}] as const,
  job: (id: string) => ['job', id] as const,
  credentials: (name: string) => ['credentials', name] as const,
  xhsLogin: (name: string, loginId: string) => ['xhs-login', name, loginId] as const,
};

/** global mock-mode flag, reactive */
export function useMockMode(): boolean {
  return useSyncExternalStore(subscribeMockMode, isMockMode, () => true);
}

export function useHealth() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: getHealth,
    refetchInterval: REFETCH_INTERVAL,
    retry: 1,
  });
}

export function useAccounts() {
  return useQuery({
    queryKey: queryKeys.accounts,
    queryFn: getAccounts,
    refetchInterval: REFETCH_INTERVAL,
    retry: 1,
  });
}

export function useCreateAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (account: AccountCreateRequest) => createAccount(account),
    onSuccess: (account) => {
      // 立即写入缓存，调用方可以马上打开新账号的详情抽屉去登录
      qc.setQueryData<AccountConfig[]>(queryKeys.accounts, (current) =>
        current ? [...current, account] : [account],
      );
      void qc.invalidateQueries({ queryKey: queryKeys.accounts });
    },
  });
}

export function useUpdateAccountLanguage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ name, language }: { name: string; language: PostLanguage }) =>
      updateAccountLanguage(name, language),
    onSuccess: (account) => {
      qc.setQueryData<AccountConfig[]>(queryKeys.accounts, (current) =>
        current?.map((a) => (a.name === account.name ? account : a)),
      );
      void qc.invalidateQueries({ queryKey: queryKeys.accounts });
    },
  });
}

export function useDeleteAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => deleteAccount(name),
    onSuccess: (_data, name) => {
      qc.removeQueries({ queryKey: queryKeys.credentials(name) });
      qc.setQueryData<AccountConfig[]>(queryKeys.accounts, (current) =>
        current?.filter((account) => account.name !== name),
      );
      void qc.invalidateQueries({ queryKey: queryKeys.accounts });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
  });
}

export function useJobs(filters?: JobsFilter) {
  return useQuery({
    queryKey: queryKeys.jobs(filters),
    queryFn: () => getJobs(filters),
    refetchInterval: (query) =>
      intervalFor((query.state.data ?? []).map((job) => job.status)),
    retry: 1,
  });
}

export function useJobDetail(jobId: string | null | undefined) {
  return useQuery({
    queryKey: queryKeys.job(jobId ?? ''),
    queryFn: () => getJob(jobId as string),
    enabled: !!jobId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return intervalFor(status ? [status] : []);
    },
    retry: 1,
  });
}

export function useCredentials(accountName: string) {
  return useQuery({
    queryKey: queryKeys.credentials(accountName),
    queryFn: () => getCredentials(accountName),
    enabled: !!accountName,
    retry: (failureCount, error) =>
      !(error instanceof ApiError && error.status === 404) && failureCount < 1,
  });
}

export function useSaveCredentials(accountName: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (credentials: { login_identifier: string; password?: string }) => saveCredentials(accountName, credentials),
    onSuccess: (credential) => {
      qc.setQueryData(queryKeys.credentials(accountName), credential);
    },
  });
}

export function useStartXhsLogin(accountName: string) {
  return useMutation({ mutationFn: () => startXhsLogin(accountName) });
}

const TERMINAL_LOGIN_STATUSES: InteractiveLoginPublic['status'][] = ['succeeded', 'failed', 'timed_out'];

export function isTerminalLoginStatus(status: InteractiveLoginPublic['status']): boolean {
  return TERMINAL_LOGIN_STATUSES.includes(status);
}

export function useXhsLoginStatus(accountName: string, loginId: string | null) {
  return useQuery({
    queryKey: queryKeys.xhsLogin(accountName, loginId ?? ''),
    queryFn: () => getXhsLogin(accountName, loginId as string),
    enabled: !!accountName && !!loginId,
    refetchInterval: (query) => {
      const status = query.state.data?.status as InteractiveLoginPublic['status'] | undefined;
      return status && isTerminalLoginStatus(status) ? false : 2_000;
    },
    retry: 1,
  });
}

function useInvalidateJobs() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: ['jobs'] });
    void qc.invalidateQueries({ queryKey: ['job'] });
  };
}

export function useTriggerAccount() {
  const invalidate = useInvalidateJobs();
  return useMutation({
    mutationFn: (name: string) => triggerAccount(name),
    onSuccess: invalidate,
  });
}

export function useApproveJob() {
  const invalidate = useInvalidateJobs();
  return useMutation({
    mutationFn: (jobId: string) => approveJob(jobId),
    onSuccess: invalidate,
  });
}

export function useRejectJob() {
  const invalidate = useInvalidateJobs();
  return useMutation({
    mutationFn: ({ jobId, reason }: { jobId: string; reason?: string }) => rejectJob(jobId, reason),
    onSuccess: invalidate,
  });
}

export function useRetryJob() {
  const invalidate = useInvalidateJobs();
  return useMutation({
    mutationFn: (jobId: string) => retryJob(jobId),
    onSuccess: invalidate,
  });
}

/** convenience: count jobs in a given status from a summary list */
export function countByStatus(jobs: { status: JobStatus }[] | undefined, statuses: JobStatus[]): number {
  if (!jobs) return 0;
  return jobs.filter((j) => statuses.includes(j.status)).length;
}
