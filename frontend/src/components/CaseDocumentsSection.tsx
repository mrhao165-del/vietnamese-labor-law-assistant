import { useRef } from 'react';
import { FileText, FileUp, ShieldAlert, Trash2 } from 'lucide-react';
import { comparisonStatusInfo, extractionQualityInfo } from '../api/modeLabels';
import type {
  CaseDocumentRecord,
  ContractComparisonFinding,
  DocumentAnalysisDetailResponse,
} from '../api/types';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function ContractComparisonList({
  findings,
  heading = 'Đối chiếu Hợp đồng (USER_DOCUMENT) vs Luật (CANONICAL_LAW)',
}: {
  findings: ContractComparisonFinding[];
  heading?: string;
}) {
  if (!findings.length) return null;
  return (
    <section className="space-y-2">
      <h3 className="font-semibold text-sm">{heading}</h3>
      <ul className="space-y-2">
        {findings.map((item) => {
          const badge = comparisonStatusInfo(item.status);
          return (
            <li key={item.finding_id} className="rounded border border-outline-variant p-2 text-xs">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <strong>
                  {item.finding_id} · {item.topic}
                </strong>
                <span className={`inline-block rounded border px-2 py-0.5 font-medium ${badge.toneClass}`}>
                  {badge.label}
                </span>
              </div>
              <div className="mt-1.5 rounded bg-surface-container-low p-1.5">
                <div className="font-medium">Điều khoản hợp đồng (USER_DOCUMENT · chưa xác minh):</div>
                <p>{item.contract_clause_summary_vi}</p>
                {item.contract_refs.length > 0 && (
                  <small className="block text-on-surface-variant">
                    Vị trí: {item.contract_refs.map((r) => r.page_or_block).join(', ')}
                  </small>
                )}
              </div>
              <div className="mt-1.5 rounded bg-surface-container-low p-1.5">
                <div className="font-medium">Quy định đối chiếu (CANONICAL_LAW):</div>
                <p>{item.statutory_rule_summary_vi}</p>
                {item.law_refs.length > 0 && (
                  <small className="block text-on-surface-variant">
                    chunk_id: {item.law_refs.map((r) => r.chunk_id).join(', ')}
                  </small>
                )}
              </div>
              <p className="mt-1.5">{item.comparison_summary_vi}</p>
              {item.caveats_vi && item.caveats_vi.length > 0 && (
                <p className="mt-1 text-on-surface-variant">Lưu ý: {item.caveats_vi.join(' · ')}</p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function CaseDocumentsSection({
  caseId,
  documents,
  selectedAnalysis = null,
  uploading = false,
  deletingCase = false,
  onUploadFile,
  onSelectDocumentAnalysis,
  onDeleteDocument,
  onDeleteCase,
}: {
  caseId: string | null;
  documents: CaseDocumentRecord[];
  selectedAnalysis?: DocumentAnalysisDetailResponse | null;
  uploading?: boolean;
  deletingCase?: boolean;
  onUploadFile?: (file: File) => void;
  onSelectDocumentAnalysis?: (documentId: string) => void;
  onDeleteDocument?: (documentId: string) => void;
  onDeleteCase?: () => void;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);

  return (
    <div className="space-y-3 text-sm">
      <div className="rounded border border-outline-variant p-2.5 space-y-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="font-semibold flex items-center gap-1.5">
            <FileText className="w-4 h-4" />
            <span>Tài liệu đính kèm hồ sơ</span>
          </div>
          {onUploadFile && (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept=".docx,.pdf"
                className="hidden"
                aria-label="Chọn tệp hợp đồng .docx hoặc .pdf"
                onChange={(e) => {
                  const chosen = e.target.files?.[0];
                  if (chosen) {
                    onUploadFile(chosen);
                    e.target.value = '';
                  }
                }}
              />
              <button
                type="button"
                disabled={uploading}
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center gap-1.5 rounded bg-primary text-on-primary px-2.5 py-1 text-xs font-medium disabled:opacity-60"
              >
                <FileUp className="w-3.5 h-3.5" />
                {uploading ? 'Đang tải...' : 'Tải lên .docx / .pdf'}
              </button>
            </>
          )}
        </div>
        <p className="text-xs text-on-surface-variant">
          Hỗ trợ .docx, .pdf ≤ 10 MB. Văn bản tải lên là nguồn USER_DOCUMENT chưa xác minh; hệ
          thống không tự chạy OCR ngầm trên PDF scan.
        </p>
        {caseId && (
          <div className="flex items-center justify-between gap-2 text-xs text-on-surface-variant">
            <span>Mã hồ sơ: {caseId}</span>
            {onDeleteCase && (
              <button
                type="button"
                disabled={deletingCase}
                onClick={onDeleteCase}
                className="inline-flex items-center gap-1 text-error hover:underline disabled:opacity-60"
              >
                <Trash2 className="w-3.5 h-3.5" />
                {deletingCase ? 'Đang xóa hồ sơ...' : 'Xóa hồ sơ vụ việc'}
              </button>
            )}
          </div>
        )}
      </div>

      {documents.length ? (
        <ul className="space-y-2">
          {documents.map((doc) => {
            const qBadge = extractionQualityInfo(doc.extraction_quality);
            const isSelected = selectedAnalysis?.document.id === doc.id;
            return (
              <li key={doc.id} className="rounded border border-outline-variant p-2 text-xs space-y-1.5">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <strong className="break-all">{doc.display_name_sanitized}</strong>
                  <span className={`inline-block rounded border px-2 py-0.5 font-medium ${qBadge.toneClass}`}>
                    {qBadge.label}
                  </span>
                </div>
                <div className="text-on-surface-variant">
                  {formatBytes(doc.compressed_size_bytes)} · ID: {doc.id}
                </div>
                <div className="flex items-center gap-3 pt-0.5">
                  {onSelectDocumentAnalysis && (
                    <button
                      type="button"
                      onClick={() => onSelectDocumentAnalysis(doc.id)}
                      className="text-primary hover:underline font-medium"
                    >
                      {isSelected ? 'Đang xem nguồn & đối chiếu' : 'Xem nguồn & đối chiếu'}
                    </button>
                  )}
                  {onDeleteDocument && (
                    <button
                      type="button"
                      onClick={() => onDeleteDocument(doc.id)}
                      className="inline-flex items-center gap-1 text-error hover:underline"
                    >
                      <Trash2 className="w-3 h-3" />
                      Xóa tài liệu
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-xs text-on-surface-variant">Chưa có tệp nào được đính kèm vào hồ sơ.</p>
      )}

      {selectedAnalysis && (
        <div className="space-y-3 border-t border-outline-variant pt-2">
          {selectedAnalysis.warnings_vi.length > 0 && (
            <div
              role="note"
              className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900 flex gap-1.5"
            >
              <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
              <div>{selectedAnalysis.warnings_vi.join(' ')}</div>
            </div>
          )}

          {selectedAnalysis.user_document_refs.length > 0 && (
            <section className="space-y-1.5">
              <h4 className="font-semibold text-xs">
                Trích xuất provenance (trang/đoạn · USER_DOCUMENT)
              </h4>
              <ul className="space-y-1.5">
                {selectedAnalysis.user_document_refs.map((ref) => (
                  <li
                    key={`${ref.document_id}:${ref.evidence_id}`}
                    className="rounded border border-outline-variant p-2 text-xs"
                  >
                    <div className="font-medium">
                      {ref.evidence_id} · {ref.page_or_block}
                    </div>
                    <p className="mt-0.5 text-on-surface-variant">“{ref.quote}”</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <ContractComparisonList findings={selectedAnalysis.contract_comparisons} />
        </div>
      )}
    </div>
  );
}
