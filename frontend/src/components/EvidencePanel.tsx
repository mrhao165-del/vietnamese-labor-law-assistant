import { useEffect, useState } from 'react';
import {
  assertionModeLabel,
  factCriticalityLabel,
  issueCodeLabel,
  missingReasonLabel,
  modeBadgeInfo,
  refinedIssueStatusInfo,
} from '../api/modeLabels';
import type { CaseSummary, Citation, RequestMode, ToolTrace, Verification } from '../api/types';
import { verificationLabel } from '../api/verification';

type TabKey = 'citations' | 'case' | 'process' | 'verify';

function CaseSummarySection({
  caseSummary,
  requestMode,
}: {
  caseSummary: CaseSummary;
  requestMode?: RequestMode | null;
}) {
  const modeBadge = requestMode ? modeBadgeInfo(requestMode) : null;
  return (
    <div className="space-y-4 text-sm">
      {modeBadge && (
        <div className="flex items-center justify-between gap-2">
          <span
            className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${modeBadge.toneClass}`}
          >
            {modeBadge.label}
          </span>
          <small className="text-on-surface-variant">{caseSummary.status}</small>
        </div>
      )}

      <section>
        <h3 className="font-semibold mb-1.5">Sự kiện đã ghi nhận (chưa xác minh)</h3>
        {caseSummary.known_facts.length ? (
          <ul className="space-y-1.5">
            {caseSummary.known_facts.map((fact) => (
              <li key={fact.fact_id} className="rounded border border-outline-variant p-2">
                <div className="font-medium">{fact.fact_key}</div>
                <div>{fact.raw_value}</div>
                <small className="text-on-surface-variant">
                  {assertionModeLabel(fact.assertion_mode)} · Chưa xác minh ({fact.verification_status})
                </small>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-on-surface-variant">Chưa ghi nhận sự kiện cụ thể nào.</p>
        )}
      </section>

      <section>
        <h3 className="font-semibold mb-1.5">Vấn đề sơ bộ / đã lọc</h3>
        {caseSummary.refined_issues.length ? (
          <ul className="space-y-1.5">
            {caseSummary.refined_issues.map((issue) => {
              const info = refinedIssueStatusInfo(issue.status);
              return (
                <li
                  key={`${issue.issue_code}:${issue.status}`}
                  className="rounded border border-outline-variant p-2"
                >
                  <div className="font-medium">{issueCodeLabel(issue.issue_code)}</div>
                  <span
                    className={`mt-1 inline-block rounded border px-2 py-0.5 text-xs font-medium ${info.toneClass}`}
                  >
                    {info.label}
                  </span>
                </li>
              );
            })}
          </ul>
        ) : caseSummary.candidate_issues.length ? (
          <ul className="space-y-1">
            {caseSummary.candidate_issues.map((code) => (
              <li key={code} className="rounded border border-outline-variant p-2">
                {issueCodeLabel(code)}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-on-surface-variant">Chưa có vấn đề thuộc phạm vi hỗ trợ.</p>
        )}
      </section>

      <section>
        <h3 className="font-semibold mb-1.5">Thông tin còn thiếu</h3>
        {caseSummary.missing_facts.length ? (
          <ul className="space-y-1.5">
            {caseSummary.missing_facts.map((item) => (
              <li
                key={`${item.issue_code}:${item.fact_key}`}
                className="rounded border border-outline-variant p-2"
              >
                <div className="font-medium">
                  {item.fact_key} · {factCriticalityLabel(item.criticality)}
                </div>
                <small className="text-on-surface-variant">
                  {missingReasonLabel(item.reason)}
                </small>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-on-surface-variant">Không có thông tin thiếu cần bổ sung.</p>
        )}
      </section>

      {(caseSummary.planned_evidence.length > 0 || caseSummary.planned_calculators.length > 0) && (
        <section>
          <h3 className="font-semibold mb-1.5">Căn cứ dự kiến cần tra cứu (v1.2)</h3>
          {caseSummary.planned_evidence.length > 0 && (
            <ul className="space-y-1.5">
              {caseSummary.planned_evidence.map((ev) => (
                <li key={ev.evidence_id} className="rounded border border-outline-variant p-2">
                  <div className="font-medium">
                    Điều {ev.article_number}
                    {ev.clause_number ? ` Khoản ${ev.clause_number}` : ''}
                  </div>
                  <small className="text-on-surface-variant">{ev.description_vi}</small>
                </li>
              ))}
            </ul>
          )}
          {caseSummary.planned_calculators.length > 0 && (
            <p className="mt-1.5 text-xs text-on-surface-variant">
              Công cụ tính dự kiến: {caseSummary.planned_calculators.join(', ')}
            </p>
          )}
        </section>
      )}

      {caseSummary.scope_caveats.length > 0 && (
        <section>
          <h3 className="font-semibold mb-1.5">Lưu ý phạm vi</h3>
          <ul className="space-y-1 text-on-surface-variant">
            {caseSummary.scope_caveats.map((caveat, idx) => (
              <li key={idx} className="rounded border border-outline-variant p-2">
                {caveat}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export function EvidencePanel({
  citations,
  toolTrace,
  verification,
  hasConversation,
  caseSummary = null,
  requestMode = null,
}: {
  citations: Citation[];
  toolTrace: ToolTrace[];
  verification: Verification | null;
  hasConversation: boolean;
  caseSummary?: CaseSummary | null;
  requestMode?: RequestMode | null;
}) {
  const [tab, setTab] = useState<TabKey>(() =>
    caseSummary && citations.length === 0 ? 'case' : 'citations',
  );

  useEffect(() => {
    if (caseSummary && citations.length === 0) {
      setTab('case');
    }
  }, [caseSummary, citations.length]);

  const activeTab: TabKey = !caseSummary && tab === 'case' ? 'citations' : tab;

  const tabs: readonly TabKey[] = caseSummary
    ? (['case', 'citations', 'process', 'verify'] as const)
    : (['citations', 'process', 'verify'] as const);

  const tabLabel = (key: TabKey): string => {
    if (key === 'case') return 'Tình huống';
    if (key === 'citations') return 'Căn cứ';
    if (key === 'process') return 'Quy trình xử lý';
    return 'Kiểm chứng';
  };

  return (
    <aside className="w-[350px] border-l border-outline-variant overflow-y-auto">
      <div className="flex border-b">
        {tabs.map((item) => (
          <button
            type="button"
            className={`p-3 text-sm ${activeTab === item ? 'text-primary border-b-2 border-primary font-medium' : ''}`}
            key={item}
            onClick={() => setTab(item)}
          >
            {tabLabel(item)}
          </button>
        ))}
      </div>
      <div className="p-md">
        {!hasConversation ? (
          <p>Thông tin sẽ hiển thị sau câu hỏi đầu tiên.</p>
        ) : activeTab === 'case' && caseSummary ? (
          <CaseSummarySection caseSummary={caseSummary} requestMode={requestMode} />
        ) : activeTab === 'citations' ? (
          citations.length ? (
            citations.map((item) => (
              <div key={item.chunk_id} className="mb-3 rounded border p-3">
                <strong>
                  [{item.index}] Điều {item.article_number}
                  {item.clause_number ? `, Khoản ${item.clause_number}` : ''}
                  {item.point_label ? `, Điểm ${item.point_label}` : ''}
                </strong>
                <p>{item.excerpt}</p>
                <small>{item.document_name ?? item.source_file ?? 'Nguồn canonical'}</small>
                <details>
                  <summary>Chi tiết</summary>
                  <small>chunk_id: {item.chunk_id}</small>
                </details>
              </div>
            ))
          ) : (
            <p>Không có căn cứ pháp lý cho tin nhắn này.</p>
          )
        ) : activeTab === 'process' ? (
          toolTrace.length ? (
            toolTrace.map((item) => (
              <div key={item.sequence} className="mb-2 rounded border p-2">
                <strong>
                  {item.sequence}. {item.tool_name}
                </strong>
                <p>
                  {item.status} · {Math.round(item.duration_ms)} ms
                </p>
                {item.error_code && <p>{item.error_code}</p>}
              </div>
            ))
          ) : (
            <p>Không có công cụ nào được gọi.</p>
          )
        ) : verification ? (
          <div>
            <strong>{verificationLabel[verification.status]}</strong>
            <p>{verification.warnings.join(' ')}</p>
            {verification.checks.map((item) => (
              <p key={item.label}>
                {item.passed ? '✓' : '✕'} {item.label}
              </p>
            ))}
          </div>
        ) : (
          <p>Chưa có kết quả kiểm chứng.</p>
        )}
      </div>
    </aside>
  );
}
