import { X } from 'lucide-react';
import {
  factCriticalityLabel,
  issueCodeLabel,
  missingReasonLabel,
  modeBadgeInfo,
  refinedIssueStatusInfo,
} from '../api/modeLabels';
import type { CaseSummary, Citation, RequestMode, ToolTrace, Verification } from '../api/types';
import { verificationLabel } from '../api/verification';

export function MobileEvidenceSheet({
  open,
  onClose,
  citations,
  toolTrace,
  verification,
  caseSummary = null,
  requestMode = null,
}: {
  open: boolean;
  onClose: () => void;
  citations: Citation[];
  toolTrace: ToolTrace[];
  verification: Verification | null;
  caseSummary?: CaseSummary | null;
  requestMode?: RequestMode | null;
}) {
  if (!open) return null;
  const modeBadge = requestMode ? modeBadgeInfo(requestMode) : null;
  return (
    <div className="xl:hidden fixed inset-0 z-50 flex items-end">
      <button
        type="button"
        className="absolute inset-0 bg-black/40"
        onClick={onClose}
        aria-label="Đóng"
      />
      <section className="relative w-full max-h-[80vh] overflow-y-auto rounded-t-xl bg-surface p-4 space-y-3">
        <button type="button" className="float-right" onClick={onClose} aria-label="Đóng chi tiết">
          <X />
        </button>
        <div className="flex items-center gap-2">
          <h2 className="font-semibold">Căn cứ và kiểm chứng</h2>
          {modeBadge && (
            <span
              className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs ${modeBadge.toneClass}`}
            >
              {modeBadge.label}
            </span>
          )}
        </div>
        {verification && (
          <p>
            <strong>{verificationLabel[verification.status]}</strong>{' '}
            {verification.warnings.join(' ')}
          </p>
        )}
        {caseSummary && (
          <div className="space-y-2 border-t pt-2 text-sm">
            <h3 className="font-semibold">Hồ sơ tình huống (chưa xác minh)</h3>
            {caseSummary.known_facts.map((fact) => (
              <div key={fact.fact_id} className="rounded border p-2">
                <strong>{fact.fact_key}</strong>: {fact.raw_value}
              </div>
            ))}
            {caseSummary.refined_issues.map((issue) => (
              <div key={`${issue.issue_code}:${issue.status}`} className="rounded border p-2">
                <strong>{issueCodeLabel(issue.issue_code)}</strong> ·{' '}
                {refinedIssueStatusInfo(issue.status).label}
              </div>
            ))}
            {caseSummary.missing_facts.map((item) => (
              <div key={`${item.issue_code}:${item.fact_key}`} className="rounded border p-2">
                <strong>{item.fact_key}</strong> ({factCriticalityLabel(item.criticality)}) —{' '}
                {missingReasonLabel(item.reason)}
              </div>
            ))}
          </div>
        )}
        {citations.length ? (
          citations.map((item) => (
            <div className="mt-3 border rounded p-2" key={item.chunk_id}>
              <strong>Điều {item.article_number}</strong>
              <p>{item.excerpt}</p>
            </div>
          ))
        ) : !caseSummary ? (
          <p>Không có căn cứ pháp lý.</p>
        ) : null}
        {toolTrace.length > 0 && (
          <p className="mt-3">{toolTrace.length} bước công cụ đã được ghi nhận.</p>
        )}
      </section>
    </div>
  );
}
