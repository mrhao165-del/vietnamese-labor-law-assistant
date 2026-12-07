import {
  actionCategoryLabel,
  assertionModeLabel,
  claimKindLabel,
  conclusionStrengthInfo,
  factCriticalityLabel,
  issueCodeLabel,
  missingReasonLabel,
  modeBadgeInfo,
  refinedIssueStatusInfo,
} from '../api/modeLabels';
import type { CaseSummary, Citation, RequestMode } from '../api/types';
import { verificationLabel } from '../api/verification';
import { ContractComparisonList } from './CaseDocumentsSection';
import { LegalTimelineSection } from './LegalTimelineSection';

const DEFAULT_FIXED_DISCLAIMER_VI =
  'Lưu ý: Nội dung trên chỉ hỗ trợ tra cứu và phân tích có điều kiện dựa trên tình tiết bạn tự trình bày (chưa được xác minh), không phải tư vấn pháp lý chính thức hay phán quyết có hiệu lực pháp luật.';

export function CaseAnalysisSections({
  caseSummary,
  requestMode = null,
  citations = [],
  compactHeading = false,
}: {
  caseSummary: CaseSummary;
  requestMode?: RequestMode | null;
  citations?: Citation[];
  compactHeading?: boolean;
}) {
  const modeBadge = requestMode ? modeBadgeInfo(requestMode) : null;
  const calculatorResults = caseSummary.calculator_results ?? [];
  const legalApplications = caseSummary.legal_applications ?? [];
  const decisionOptions = caseSummary.decision_options ?? [];
  const guardrailClaims = caseSummary.guardrail_claims ?? [];
  const guardrailSummary = caseSummary.guardrail_summary ?? null;
  const timelineEvents = caseSummary.timeline_events ?? [];
  const temporalConflicts = caseSummary.temporal_conflicts ?? [];
  const attachedDocuments = caseSummary.attached_documents ?? [];
  const contractComparisons = caseSummary.contract_comparisons ?? [];
  const telemetry = caseSummary.telemetry ?? null;
  const disclaimerText = caseSummary.disclaimer_vi ?? DEFAULT_FIXED_DISCLAIMER_VI;

  const verificationLabelText = (status: string): string =>
    verificationLabel[status as keyof typeof verificationLabel] ?? status;

  return (
    <div className="space-y-4 text-sm">
      {compactHeading && <h3 className="font-semibold">Hồ sơ tình huống (chưa xác minh)</h3>}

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

      {/* 1. Known facts (unverified) & missing facts */}
      <section>
        <h3 className="font-semibold mb-1.5">Sự kiện đã ghi nhận (chưa xác minh)</h3>
        {caseSummary.known_facts.length ? (
          <ul className="space-y-1.5">
            {caseSummary.known_facts.map((fact) => (
              <li key={fact.fact_id} className="rounded border border-outline-variant p-2">
                <div className="font-medium">{fact.fact_key}</div>
                <div>{fact.raw_value}</div>
                <small className="text-on-surface-variant">
                  {assertionModeLabel(fact.assertion_mode)} · Chưa xác minh (
                  {fact.verification_status})
                </small>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-on-surface-variant">Chưa ghi nhận sự kiện cụ thể nào.</p>
        )}
      </section>

      <LegalTimelineSection
        timelineEvents={timelineEvents}
        temporalConflicts={temporalConflicts}
      />

      {attachedDocuments.length > 0 && (
        <section>
          <h3 className="font-semibold mb-1.5">Tài liệu đính kèm trong hồ sơ</h3>
          <ul className="space-y-1">
            {attachedDocuments.map((doc) => (
              <li
                key={doc.document_id}
                className="rounded border border-outline-variant p-2 text-xs flex items-center justify-between gap-2"
              >
                <span className="truncate font-medium">{doc.display_name_sanitized}</span>
                <span className="text-on-surface-variant shrink-0">
                  {doc.extraction_quality} · {doc.clause_count} điều khoản
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <ContractComparisonList findings={contractComparisons} />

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

      {/* 2. Legal issues (RefinedIssueStatus) */}
      <section>
        <h3 className="font-semibold mb-1.5">Vấn đề pháp lý (đã lọc)</h3>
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

      {/* 3. Canonical legal basis & calculator outputs (and v1.1 planned skeleton compatibility) */}
      {(citations.length > 0 ||
        calculatorResults.length > 0 ||
        caseSummary.planned_evidence.length > 0 ||
        caseSummary.planned_calculators.length > 0) && (
        <section>
          <h3 className="font-semibold mb-1.5">Căn cứ pháp luật &amp; Kết quả tính toán</h3>
          {citations.length > 0 && (
            <ul className="space-y-1.5 mb-2">
              {citations.map((cit) => (
                <li key={cit.chunk_id} className="rounded border border-outline-variant p-2">
                  <div className="font-medium">
                    Điều {cit.article_number}
                    {cit.clause_number ? `, Khoản ${cit.clause_number}` : ''}
                    {cit.point_label ? `, Điểm ${cit.point_label}` : ''}
                  </div>
                  <small className="text-on-surface-variant block">chunk_id: {cit.chunk_id}</small>
                </li>
              ))}
            </ul>
          )}
          {calculatorResults.length > 0 && (
            <ul className="space-y-1.5 mb-2">
              {calculatorResults.map((calc) => (
                <li key={calc.call_id} className="rounded border border-outline-variant p-2">
                  <div className="font-medium">
                    {calc.tool_name} · {calc.status}
                  </div>
                  {calc.rule_id && (
                    <div className="text-xs text-on-surface-variant">rule_id: {calc.rule_id}</div>
                  )}
                  <div className="text-xs text-on-surface-variant">
                    {Object.entries(calc.values)
                      .map(([k, v]) => `${k}: ${String(v)}`)
                      .join(' · ')}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {caseSummary.planned_evidence.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-xs font-medium text-on-surface-variant">
                Căn cứ dự kiến cần tra cứu (v1.2)
              </div>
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
            </div>
          )}
          {caseSummary.planned_calculators.length > 0 && (
            <p className="mt-1.5 text-xs text-on-surface-variant">
              Công cụ tính dự kiến: {caseSummary.planned_calculators.join(', ')}
            </p>
          )}
        </section>
      )}

      {/* 4. LegalApplication + assumptions & caveats */}
      {legalApplications.length > 0 && (
        <section>
          <h3 className="font-semibold mb-1.5">Áp dụng quy tắc (v1.2)</h3>
          <ul className="space-y-2">
            {legalApplications.map((app) => {
              const strengthInfo = conclusionStrengthInfo(app.conclusion_strength);
              return (
                <li key={app.application_id} className="rounded border border-outline-variant p-2">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <span className="font-medium">{issueCodeLabel(app.issue_code)}</span>
                    <span
                      className={`inline-block rounded border px-2 py-0.5 text-xs font-medium ${strengthInfo.toneClass}`}
                    >
                      {strengthInfo.label}
                    </span>
                  </div>
                  <p className="mt-1">{app.outcome_summary_vi}</p>
                  {app.assumptions.length > 0 && (
                    <div className="mt-1.5 text-xs text-on-surface-variant">
                      <strong>Giả định:</strong> {app.assumptions.join(' · ')}
                    </div>
                  )}
                  {app.caveats.length > 0 && (
                    <div className="mt-1 text-xs text-on-surface-variant">
                      <strong>Lưu ý / ngoại lệ:</strong> {app.caveats.join(' · ')}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {/* 5. DecisionOptions + risks + assumptions + next_checks */}
      {decisionOptions.length > 0 && (
        <section>
          <h3 className="font-semibold mb-1.5">Phương án cân nhắc, rủi ro &amp; bước kiểm tra</h3>
          <ul className="space-y-2">
            {decisionOptions.map((opt) => (
              <li key={opt.option_id} className="rounded border border-outline-variant p-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="font-medium">
                    {opt.option_id} · {issueCodeLabel(opt.issue_code)}
                  </span>
                  <span className="text-xs rounded border border-outline-variant px-2 py-0.5">
                    {actionCategoryLabel(opt.recommended_action_category)}
                  </span>
                </div>
                <p className="mt-1">
                  <strong>Điều kiện:</strong> {opt.condition_vi}
                </p>
                <p className="mt-1">
                  <strong>Hành động có thể cân nhắc:</strong> {opt.possible_action_vi}
                </p>
                <p className="mt-1">
                  <strong>Hệ quả dự kiến:</strong> {opt.expected_effect_vi}
                </p>
                {opt.risks_vi.length > 0 && (
                  <p className="mt-1 text-xs text-on-surface-variant">
                    <strong>Rủi ro / lưu ý:</strong> {opt.risks_vi.join(' · ')}
                  </p>
                )}
                {opt.assumptions_vi.length > 0 && (
                  <p className="mt-1 text-xs text-on-surface-variant">
                    <strong>Giả định:</strong> {opt.assumptions_vi.join(' · ')}
                  </p>
                )}
                {opt.next_checks_vi.length > 0 && (
                  <p className="mt-1 text-xs text-on-surface-variant">
                    <strong>Bước kiểm tra tiếp theo:</strong> {opt.next_checks_vi.join(' · ')}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* 6. Guardrail v2 verification by ClaimKind */}
      {(guardrailSummary || guardrailClaims.length > 0) && (
        <section>
          <h3 className="font-semibold mb-1.5">Kiểm chứng Guardrail v2 theo ClaimKind</h3>
          {guardrailSummary && (
            <div className="rounded border border-outline-variant p-2 mb-1.5 text-xs space-y-1">
              <div>
                <strong>Trạng thái:</strong> {verificationLabelText(guardrailSummary.status)} · Phát
                hành: {guardrailSummary.released_claim_count} · Bị chặn:{' '}
                {guardrailSummary.blocked_claim_count}
              </div>
              <div>
                Toàn vẹn provenance:{' '}
                {guardrailSummary.provenance_integrity_rate === null
                  ? 'N/A'
                  : `${Math.round(guardrailSummary.provenance_integrity_rate * 100)}%`}
                {telemetry
                  ? ` · Công cụ: ${telemetry.tool_count} · LLM calls (tích lũy graph): ${telemetry.llm_call_count}`
                  : ''}
              </div>
            </div>
          )}
          {guardrailClaims.length > 0 && (
            <ul className="space-y-1">
              {guardrailClaims.map((clm) => (
                <li
                  key={clm.claim_id}
                  className="rounded border border-outline-variant p-1.5 text-xs flex items-center justify-between gap-2"
                >
                  <span>
                    <strong>{clm.claim_id}</strong> · {claimKindLabel(clm.kind)}
                  </span>
                  <span className="text-on-surface-variant">
                    {verificationLabelText(clm.status)} ({clm.valid_ref_count}/{clm.total_ref_count}{' '}
                    nguồn)
                  </span>
                </li>
              ))}
            </ul>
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

      <p
        role="note"
        className="rounded border border-outline-variant bg-surface-container-low p-2 text-xs text-on-surface-variant"
      >
        {disclaimerText}
      </p>
    </div>
  );
}
