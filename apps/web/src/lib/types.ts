/**
 * Shared domain types — mirrors the FastAPI backend models (info.md).
 */

export type Platform = 'xhs' | 'douyin' | 'mock';

export type Vertical = 'animal' | 'geography' | 'custom';

/** Language of the published post; research itself is never language-restricted */
export type PostLanguage = 'zh' | 'en' | 'ja' | 'ko';

/** 10-state job state machine — mirrors core.models.schemas.JobStatus */
export type JobStatus =
  | 'pending'
  | 'researching'
  | 'drafting'
  | 'reviewing'
  | 'revise'
  | 'awaiting_human'
  | 'publishing'
  | 'published'
  | 'failed'
  | 'alert';

export type MaterialKind = 'text' | 'image';

export interface AccountConfig {
  name: string;
  platform: Platform;
  vertical: Vertical;
  keywords: string[];
  /** cron expression, e.g. "0 9 * * *" */
  cron: string;
  style_prompt: string;
  /** true → jobs stop at awaiting_human for manual review */
  human_review: boolean;
  max_posts_per_day: number;
  /** title/body/tags are written in this language whatever the sources use */
  language: PostLanguage;
}

/** Payload accepted by `POST /accounts` */
export type AccountCreateRequest = AccountConfig;

export interface JobSummary {
  job_id: string;
  account_name: string;
  status: JobStatus;
  topic: string;
  error: string | null;
  retry_count: number;
  /** ISO-8601 timestamps */
  created_at: string;
  updated_at: string;
}

export interface DraftContent {
  /** ≤ 20 chars */
  title: string;
  body: string;
  tags: string[];
  image_urls: string[];
}

export interface JudgeScore {
  /** 0-10 */
  accuracy: number;
  style: number;
  compliance: number;
  feedback: string;
  passed: boolean;
}

export interface Material {
  kind: MaterialKind;
  url: string;
  source: string;
  license: string;
  caption: string;
}

export interface PublishResult {
  success: boolean;
  platform_post_id: string | null;
  error: string | null;
  published_at: string | null;
}

/** Full state payload attached to a job detail */
export interface JobState {
  topic: string | null;
  materials: Material[];
  draft: DraftContent | null;
  judge: JudgeScore | null;
  publish_result: PublishResult | null;
}

/** One recorded transition from the backend's job_status_events log */
export interface JobStatusEvent {
  status: JobStatus;
  at: string;
  /** pipeline stage that produced the transition, e.g. "资料检索" */
  note?: string | null;
  error?: string | null;
}

export interface JobDetail extends JobSummary {
  state: JobState;
  history: JobStatusEvent[];
}

export interface JobsFilter {
  account?: string;
  status?: JobStatus | JobStatus[];
  limit?: number;
}

export interface HealthResponse {
  status: string;
}

export interface TriggerResponse {
  job_id: string;
}

/** Redacted credential metadata returned by the account credentials API. */
export interface CredentialPublic {
  account_name: string;
  platform: Platform;
  /** null until the operator saves a phone/email; QR login does not need one */
  login_identifier_masked: string | null;
  session_status: 'missing' | 'valid' | 'expired' | 'login_in_progress' | 'error';
  session_updated_at: string | null;
  last_login_error: string | null;
}

/** Public status for a human-operated XHS browser login. */
export interface InteractiveLoginPublic {
  login_id: string;
  account_name: string;
  status: 'pending' | 'waiting_for_user' | 'succeeded' | 'failed' | 'timed_out';
  error: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

/** Ordered in-progress pipeline (production → distribution) */
export const IN_PROGRESS_STATUSES: JobStatus[] = [
  'researching',
  'drafting',
  'reviewing',
  'revise',
  'publishing',
];

/** Statuses a job can still move on from by itself, so the console polls faster */
export const LIVE_STATUSES: JobStatus[] = ['pending', ...IN_PROGRESS_STATUSES];

/** Only a failed job can be republished; see POST /jobs/{id}/retry */
export function isRetryable(status: JobStatus): boolean {
  return status === 'failed';
}

export const ALL_STATUSES: JobStatus[] = [
  'pending',
  'researching',
  'drafting',
  'reviewing',
  'revise',
  'awaiting_human',
  'publishing',
  'published',
  'failed',
  'alert',
];

export const STATUS_LABELS: Record<JobStatus, string> = {
  pending: '待处理',
  researching: '检索中',
  drafting: '撰稿中',
  reviewing: 'AI评审中',
  revise: '重写中',
  awaiting_human: '待人工审核',
  publishing: '发布中',
  published: '已发布',
  failed: '失败',
  alert: '告警',
};

export const STATUS_COLORS: Record<JobStatus, string> = {
  pending: '#8B94A7',
  researching: '#38BDF8',
  drafting: '#7C5CFF',
  reviewing: '#C084FC',
  revise: '#A78BFA',
  awaiting_human: '#F59E0B',
  publishing: '#22D3EE',
  published: '#34D399',
  failed: '#F87171',
  alert: '#FB7185',
};

export const PLATFORM_LABELS: Record<Platform, string> = {
  xhs: '小红书',
  douyin: '抖音',
  mock: 'Mock',
};

export const POST_LANGUAGES: PostLanguage[] = ['zh', 'en', 'ja', 'ko'];

export const LANGUAGE_LABELS: Record<PostLanguage, string> = {
  zh: '简体中文',
  en: 'English',
  ja: '日本語',
  ko: '한국어',
};

export const VERTICAL_LABELS: Record<Vertical, string> = {
  animal: '动物科普',
  geography: '地理科普',
  custom: '自定义',
};
