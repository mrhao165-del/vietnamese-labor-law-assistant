import { useState } from 'react';
import {
  AlertTriangle,
  Bot,
  Check,
  ClipboardList,
  Copy,
  FileText,
  Info,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
} from 'lucide-react';
import { modeBadgeInfo, resolveRequestMode } from '../api/modeLabels';
import type { Message, VerificationStatus } from '../api/types';

const statusInfo: Record<
  VerificationStatus,
  { label: string; detail: string; icon: typeof ShieldCheck; tone: string }
> = {
  SUPPORTED: {
    label: 'Được nguồn hỗ trợ',
    detail: 'Các claim đã qua kiểm chứng nguồn.',
    icon: ShieldCheck,
    tone: 'text-emerald-700 bg-emerald-50',
  },
  PARTIALLY_SUPPORTED: {
    label: 'Được hỗ trợ một phần',
    detail: 'Chỉ phần nội dung an toàn được hiển thị.',
    icon: AlertTriangle,
    tone: 'text-amber-700 bg-amber-50',
  },
  UNSUPPORTED: {
    label: 'Không được nguồn hỗ trợ',
    detail: 'Hệ thống không đưa ra kết luận chắc chắn.',
    icon: AlertTriangle,
    tone: 'text-red-700 bg-red-50',
  },
  INSUFFICIENT_CONTEXT: {
    label: 'Chưa đủ căn cứ',
    detail: 'Không có đủ bằng chứng hoặc đang ở bước lập khung v1.1.',
    icon: Info,
    tone: 'text-amber-700 bg-amber-50',
  },
  CLARIFICATION_REQUIRED: {
    label: 'Cần làm rõ yêu cầu',
    detail: 'Vui lòng trả lời câu hỏi làm rõ trước khi hệ thống tiếp tục.',
    icon: Info,
    tone: 'text-sky-700 bg-sky-50',
  },
  ARTICLE_NOT_FOUND: {
    label: 'Không tìm thấy điều luật',
    detail: 'Điều luật yêu cầu không có trong nguồn hiện tại.',
    icon: AlertTriangle,
    tone: 'text-amber-700 bg-amber-50',
  },
  OUT_OF_SCOPE: {
    label: 'Ngoài phạm vi',
    detail: 'Câu hỏi không thuộc dữ liệu hệ thống.',
    icon: Info,
    tone: 'text-slate-700 bg-slate-100',
  },
  OUTPUT_INVALID: {
    label: 'Đầu ra không hợp lệ',
    detail: 'Hệ thống đã chặn một đầu ra không đạt hợp đồng an toàn.',
    icon: AlertTriangle,
    tone: 'text-red-700 bg-red-50',
  },
};

export function MessageBubble({
  message,
  onFeedback,
  onViewCitation,
}: {
  message: Message;
  onFeedback: (id: string, value: 'up' | 'down') => void;
  onViewCitation: (message: Message) => void;
}) {
  const [copied, setCopied] = useState(false);
  const verification = message.metadata.verification;
  const status = verification
    ? statusInfo[verification.status]
    : message.metadata.route === 'OUT_OF_SCOPE'
      ? statusInfo.OUT_OF_SCOPE
      : null;
  const Icon = status?.icon;
  const mode = resolveRequestMode(message.metadata);
  const modeBadge = mode ? modeBadgeInfo(mode) : null;
  const caseSummary = message.metadata.case_summary ?? null;
  const citationCount = message.metadata.citations?.length ?? 0;

  const copy = async () => {
    await navigator.clipboard.writeText(message.content);
    setCopied(true);
    globalThis.setTimeout(() => setCopied(false), 1600);
  };

  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <p className="max-w-[85%] rounded-2xl bg-surface-container-lowest border border-outline-variant px-lg py-md">
          {message.content}
        </p>
      </div>
    );
  }

  return (
    <article className="flex gap-md">
      <div className="w-8 h-8 rounded-full bg-primary text-on-primary grid place-content-center shrink-0">
        <Bot className="w-4 h-4" />
      </div>
      <div className="min-w-0 max-w-[90%] flex flex-col gap-2">
        <div className="rounded-2xl rounded-tl-sm bg-surface-container-low border border-outline-variant p-lg">
          {modeBadge && (
            <div className="mb-2 flex items-center gap-2">
              <span
                data-testid="mode-badge"
                data-mode={modeBadge.mode}
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${modeBadge.toneClass}`}
              >
                {modeBadge.label}
              </span>
            </div>
          )}
          <p className="whitespace-pre-wrap leading-relaxed">{message.content}</p>
          {status && Icon && (
            <div className={`mt-3 rounded-lg p-2 flex gap-2 text-sm ${status.tone}`}>
              <Icon className="w-5 h-5 shrink-0" />
              <span>
                <strong>{status.label}</strong>
                <br />
                {status.detail}
              </span>
            </div>
          )}
          {caseSummary && (
            <button
              type="button"
              onClick={() => onViewCitation(message)}
              className="mt-3 mr-3 inline-flex items-center gap-1 text-primary text-sm"
            >
              <ClipboardList className="w-4 h-4" />
              Xem hồ sơ tình huống ({caseSummary.known_facts.length} dữ kiện)
            </button>
          )}
          {citationCount > 0 && (
            <button
              type="button"
              onClick={() => onViewCitation(message)}
              className="mt-3 inline-flex items-center gap-1 text-primary text-sm"
            >
              <FileText className="w-4 h-4" />
              Xem căn cứ pháp lý
            </button>
          )}
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => onFeedback(message.id, 'up')}
            aria-label="Hữu ích"
            className={message.feedback === 'up' ? 'text-secondary' : ''}
          >
            <ThumbsUp className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => onFeedback(message.id, 'down')}
            aria-label="Chưa đúng"
            className={message.feedback === 'down' ? 'text-error' : ''}
          >
            <ThumbsDown className="w-4 h-4" />
          </button>
          <button type="button" onClick={() => void copy()} aria-label="Sao chép">
            {copied ? <Check className="w-4 h-4" /> : <Copy className="w-4 h-4" />}
          </button>
        </div>
      </div>
    </article>
  );
}
