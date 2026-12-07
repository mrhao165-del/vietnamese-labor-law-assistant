import { useEffect, useState } from 'react';
import type { CaseSummary, Citation, RequestMode, ToolTrace, Verification } from '../api/types';
import { verificationLabel } from '../api/verification';
import { CaseAnalysisSections } from './CaseAnalysisSections';

type TabKey = 'citations' | 'case' | 'process' | 'verify';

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
  const [tab, setTab] = useState<TabKey>(() => (caseSummary ? 'case' : 'citations'));

  useEffect(() => {
    if (caseSummary) {
      setTab('case');
    }
  }, [caseSummary]);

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
          <CaseAnalysisSections
            caseSummary={caseSummary}
            requestMode={requestMode}
            citations={citations}
          />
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
                {item.kind ? ` (${item.kind})` : ''}
                {item.status ? ` · ${item.status}` : ''}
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
