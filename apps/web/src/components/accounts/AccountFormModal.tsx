/**
 * 新增账号表单弹窗 —— 账号写入数据库后由调度器接管。
 * 平台选择小红书时提示：创建后需在账号详情里扫码登录以保存登录态。
 */

import { useState } from 'react';
import { AnimatePresence } from 'framer-motion';
import { LoaderCircle, Plus } from 'lucide-react';
import { cn } from '@/lib/utils';
import { ModalShell } from '@/components/Modals';
import {
  LANGUAGE_LABELS,
  PLATFORM_LABELS,
  POST_LANGUAGES,
  VERTICAL_LABELS,
  type AccountCreateRequest,
  type Platform,
  type PostLanguage,
  type Vertical,
} from '@/lib/types';

interface Props {
  open: boolean;
  loading?: boolean;
  onSubmit: (account: AccountCreateRequest) => void;
  onCancel: () => void;
}

const PLATFORMS: Platform[] = ['xhs', 'douyin', 'mock'];
const VERTICALS: Vertical[] = ['animal', 'geography', 'custom'];

const FIELD_CLASS =
  'w-full rounded-[8px] border border-border-subtle bg-void/60 px-3 py-2 text-[12.5px] text-text-primary outline-none placeholder:text-text-muted focus:border-accent-violet';

/** 支持中英文逗号、顿号、空格与换行分隔 */
function parseKeywords(raw: string): string[] {
  return raw
    .split(/[,，、\s]+/)
    .map((keyword) => keyword.trim())
    .filter(Boolean);
}

function Field({
  label,
  hint,
  error,
  children,
}: {
  label: string;
  hint?: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <label className="grid gap-1.5">
      <span className="text-[11px] text-text-secondary">
        {label}
        {hint && <span className="ml-1.5 text-text-muted">{hint}</span>}
      </span>
      {children}
      {error && <span className="text-[11px] text-status-failed">{error}</span>}
    </label>
  );
}

export default function AccountFormModal({ open, loading, onSubmit, onCancel }: Props) {
  const [name, setName] = useState('');
  const [platform, setPlatform] = useState<Platform>('xhs');
  const [vertical, setVertical] = useState<Vertical>('animal');
  const [keywords, setKeywords] = useState('');
  const [cron, setCron] = useState('0 9 * * *');
  const [stylePrompt, setStylePrompt] = useState('');
  const [humanReview, setHumanReview] = useState(true);
  const [maxPostsPerDay, setMaxPostsPerDay] = useState(1);
  const [language, setLanguage] = useState<PostLanguage>('zh');
  const [errors, setErrors] = useState<Record<string, string>>({});

  const reset = () => {
    setName('');
    setPlatform('xhs');
    setVertical('animal');
    setKeywords('');
    setCron('0 9 * * *');
    setStylePrompt('');
    setHumanReview(true);
    setMaxPostsPerDay(1);
    setLanguage('zh');
    setErrors({});
  };

  const close = () => {
    reset();
    onCancel();
  };

  const submit = () => {
    const trimmedName = name.trim();
    const parsedKeywords = parseKeywords(keywords);
    const nextErrors: Record<string, string> = {};
    if (!trimmedName) nextErrors.name = '请填写账号名称';
    else if (/[\s/\\]/.test(trimmedName)) nextErrors.name = '名称不能包含空格或斜杠';
    if (parsedKeywords.length === 0) nextErrors.keywords = '请至少填写一个关键词';
    if (cron.trim().split(/\s+/).length !== 5) nextErrors.cron = '请填写标准 5 段 cron 表达式';
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;

    onSubmit({
      name: trimmedName,
      platform,
      vertical,
      keywords: parsedKeywords,
      cron: cron.trim(),
      style_prompt: stylePrompt.trim(),
      human_review: humanReview,
      max_posts_per_day: maxPostsPerDay,
      language,
    });
  };

  return (
    <AnimatePresence>
      {open && (
        <ModalShell onClose={close} className="max-w-[520px] p-0">
          <div className="border-b border-border-subtle px-5 py-4">
            <h3 className="font-grotesk text-[15px] font-semibold text-text-primary">添加账号</h3>
            <p className="mt-1 text-[12px] text-text-muted">
              账号创建后即进入调度矩阵，可随时手动触发或删除。
            </p>
          </div>

          <div className="grid max-h-[62vh] gap-3.5 overflow-y-auto px-5 py-4">
            <Field label="账号名称" hint="用于工单归属，不可重复" error={errors.name}>
              <input
                aria-label="账号名称"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如 animal-facts"
                className={FIELD_CLASS}
              />
            </Field>

            <div className="grid grid-cols-2 gap-3.5">
              <Field label="平台">
                <select
                  aria-label="平台"
                  value={platform}
                  onChange={(event) => setPlatform(event.target.value as Platform)}
                  className={FIELD_CLASS}
                >
                  {PLATFORMS.map((value) => (
                    <option key={value} value={value}>
                      {PLATFORM_LABELS[value]}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="内容垂类">
                <select
                  aria-label="内容垂类"
                  value={vertical}
                  onChange={(event) => setVertical(event.target.value as Vertical)}
                  className={FIELD_CLASS}
                >
                  {VERTICALS.map((value) => (
                    <option key={value} value={value}>
                      {VERTICAL_LABELS[value]}
                    </option>
                  ))}
                </select>
              </Field>
            </div>

            <Field label="关键词" hint="逗号或空格分隔" error={errors.keywords}>
              <input
                aria-label="关键词"
                value={keywords}
                onChange={(event) => setKeywords(event.target.value)}
                placeholder="奇特动物, 深海生物, 动物冷知识"
                className={FIELD_CLASS}
              />
            </Field>

            <div className="grid grid-cols-2 gap-3.5">
              <Field label="调度 cron" hint="5 段" error={errors.cron}>
                <input
                  aria-label="调度 cron"
                  value={cron}
                  onChange={(event) => setCron(event.target.value)}
                  placeholder="0 9 * * *"
                  className={cn(FIELD_CLASS, 'font-mono')}
                />
              </Field>
              <Field label="每日发布上限">
                <input
                  aria-label="每日发布上限"
                  type="number"
                  min={1}
                  max={50}
                  value={maxPostsPerDay}
                  onChange={(event) => setMaxPostsPerDay(Math.max(1, Number(event.target.value) || 1))}
                  className={cn(FIELD_CLASS, 'font-mono tabular-nums')}
                />
              </Field>
            </div>

            <Field label="推文语言" hint="检索不限语言，成稿统一用该语言">
              <select
                aria-label="推文语言"
                value={language}
                onChange={(event) => setLanguage(event.target.value as PostLanguage)}
                className={FIELD_CLASS}
              >
                {POST_LANGUAGES.map((value) => (
                  <option key={value} value={value}>
                    {LANGUAGE_LABELS[value]}
                  </option>
                ))}
              </select>
            </Field>

            <Field label="风格提示词" hint="可选">
              <textarea
                aria-label="风格提示词"
                value={stylePrompt}
                onChange={(event) => setStylePrompt(event.target.value)}
                rows={3}
                placeholder="小红书种草体：emoji 适度、分段短句、结尾互动提问"
                className={cn(FIELD_CLASS, 'resize-none leading-relaxed')}
              />
            </Field>

            <label className="flex items-center gap-2.5 rounded-[10px] border border-border-subtle bg-glass px-3 py-2.5">
              <input
                aria-label="发布前人工审核"
                type="checkbox"
                checked={humanReview}
                onChange={(event) => setHumanReview(event.target.checked)}
                className="h-3.5 w-3.5 accent-[#7C5CFF]"
              />
              <span className="text-[12px] text-text-secondary">
                发布前人工审核
                <span className="ml-1.5 text-text-muted">草稿会停在待人工审核状态</span>
              </span>
            </label>

            {platform === 'xhs' && (
              <p className="rounded-[10px] border border-xhs/30 bg-xhs/10 px-3 py-2.5 text-[11.5px] leading-relaxed text-text-secondary">
                创建后请打开账号详情，点击「扫码登录」完成小红书登录，系统会加密保存登录态
                （cookie / token）用于后续自动发布。
              </p>
            )}
          </div>

          <div className="flex justify-end gap-2.5 border-t border-border-subtle px-5 py-4">
            <button
              type="button"
              onClick={close}
              className="rounded-[10px] border border-border-subtle px-3.5 py-1.5 text-[13px] text-text-secondary transition-colors hover:bg-glass"
            >
              取消
            </button>
            <button
              type="button"
              onClick={submit}
              disabled={loading}
              className="btn-primary-gradient flex items-center gap-1.5 rounded-[10px] px-3.5 py-1.5 text-[13px] font-medium text-white transition-transform hover:scale-[1.02] active:scale-[0.97] disabled:opacity-50"
            >
              {loading ? <LoaderCircle size={13} className="animate-spin" /> : <Plus size={13} />}
              创建账号
            </button>
          </div>
        </ModalShell>
      )}
    </AnimatePresence>
  );
}
