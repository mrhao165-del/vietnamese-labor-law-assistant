import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';

import type { CaseSummary, Citation } from '../src/api/types';
import { EvidencePanel } from '../src/components/EvidencePanel';
import { MessageInput } from '../src/components/MessageInput';
import { MobileEvidenceSheet } from '../src/components/MobileEvidenceSheet';

function sampleV12CaseSummary(): CaseSummary {
  return {
    status: 'EVIDENCE_SKELETON_READY',
    reason_code: 'GUARDRAIL_V2_VERIFIED',
    known_facts: [
      {
        fact_id: 'CF-1',
        fact_key: 'CONTRACT_TYPE',
        fact_type: 'TEXT',
        raw_value: 'không xác định thời hạn',
        normalized_value: 'INDEFINITE',
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
      },
    ],
    candidate_issues: ['EMPLOYEE_UNILATERAL_TERMINATION'],
    missing_facts: [],
    refined_issues: [
      {
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        status: 'ACTIVE',
        supporting_fact_ids: ['CF-1'],
        missing_fact_keys: [],
        rationale_code: 'CRITICAL_FACTS_SATISFIED',
      },
    ],
    fields_needed: [],
    clarification_questions: [],
    planned_evidence: [],
    planned_calculators: [],
    scope_caveats: ['Chỉ áp dụng trong phạm vi Bộ luật Lao động 2019 đã lập chỉ mục.'],
    calculator_results: [
      {
        call_id: 'EVI-001',
        tool_name: 'calculate_notice_period',
        status: 'ok',
        rule_id: 'NOTICE_ART35_1_A_INDEFINITE',
        values: { notice_days: 45, unit: 'CALENDAR_DAYS' },
        legal_basis_chunk_ids: ['ll_6af59ba448952c1c927978713d34d984'],
        error_code: null,
      },
    ],
    legal_applications: [
      {
        application_id: 'APP-001',
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        rule_id: 'DS_ART35_1_A_INDEFINITE_NOTICE_45D',
        rule_version: '1.0.0',
        outcome_code: 'NOTICE_REQUIRED_45_CALENDAR_DAYS',
        outcome_summary_vi:
          'Nếu hợp đồng là không xác định thời hạn, cần báo trước ít nhất 45 ngày.',
        conclusion_strength: 'CONDITIONAL_SUPPORTED',
        assumptions: ['Tình tiết chưa được xác minh.'],
        caveats: ['Cần lưu giữ bằng chứng đã gửi thông báo.'],
        facts_used: ['CF-1'],
        evidence_chunk_ids: ['ll_6af59ba448952c1c927978713d34d984'],
        calculator_call_ids: ['EVI-001'],
      },
    ],
    decision_options: [
      {
        option_id: 'OPT-001',
        application_id: 'APP-001',
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        condition_vi: 'Nếu hợp đồng đúng là hợp đồng không xác định thời hạn',
        possible_action_vi: 'Chuẩn bị văn bản thông báo nghỉ việc ít nhất 45 ngày trước ngày nghỉ.',
        expected_effect_vi: 'Đáp ứng điều kiện thời hạn báo trước theo điểm a khoản 1 Điều 35.',
        risks_vi: ['Rủi ro tranh chấp nếu thiếu biên nhận thông báo.'],
        assumptions_vi: ['Tình tiết chưa được xác minh.'],
        next_checks_vi: ['Kiểm tra lại hợp đồng lao động gốc.'],
        recommended_action_category: 'PREPARE_NOTICE',
      },
    ],
    guardrail_claims: [
      {
        claim_id: 'CLM-OPT-001',
        kind: 'OPTION',
        status: 'SUPPORTED',
        reason_codes: [],
        valid_ref_count: 2,
        total_ref_count: 2,
      },
    ],
    guardrail_summary: {
      status: 'SUPPORTED',
      provenance_integrity_rate: 1.0,
      released_provenance_integrity_rate: 1.0,
      unsupported_application_claim_released: 0,
      released_claim_count: 1,
      blocked_claim_count: 0,
      warnings: [],
      failed_closed: false,
    },
    telemetry: {
      tool_count: 2,
      retrieval_call_count: 1,
      calculator_call_count: 1,
      llm_call_count: 1,
      context_chars_used: 420,
    },
    disclaimer_vi: 'Lưu ý: Không phải tư vấn pháp lý chính thức.',
  };
}

function sampleCitations(): Citation[] {
  return [
    {
      index: 1,
      chunk_id: 'll_6af59ba448952c1c927978713d34d984',
      article_number: 35,
      clause_number: 1,
      point_label: 'a',
      excerpt: 'Người lao động có quyền đơn phương chấm dứt hợp đồng lao động nhưng phải báo trước.',
    },
  ];
}

test('1. v1.2 EvidencePanel and MobileEvidenceSheet render all 6 Spec sections and fixed disclaimer', () => {
  const summary = sampleV12CaseSummary();
  const citations = sampleCitations();

  const desktopHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={citations}
      toolTrace={[]}
      verification={{ status: 'SUPPORTED', warnings: [], checks: [] }}
      hasConversation={true}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );
  const mobileHtml = renderToStaticMarkup(
    <MobileEvidenceSheet
      open={true}
      onClose={() => undefined}
      citations={citations}
      toolTrace={[]}
      verification={{ status: 'SUPPORTED', warnings: [], checks: [] }}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );

  for (const html of [desktopHtml, mobileHtml]) {
    assert.match(html, /Sự kiện đã ghi nhận \(chưa xác minh\)/);
    assert.match(html, /Thông tin còn thiếu/);
    assert.match(html, /Vấn đề pháp lý \(đã lọc\)/);
    assert.match(html, /Căn cứ pháp luật &amp; Kết quả tính toán/);
    assert.match(html, /notice_days: 45/);
    assert.match(html, /Áp dụng quy tắc \(v1\.2\)/);
    assert.match(html, /Hỗ trợ có điều kiện/);
    assert.match(html, /Phương án cân nhắc, rủi ro &amp; bước kiểm tra/);
    assert.match(html, /OPT-001/);
    assert.match(html, /Kiểm chứng Guardrail v2 theo ClaimKind/);
    assert.match(html, /Toàn vẹn provenance: 100%/);
    assert.match(html, /role="note"/);
    assert.match(html, /Không phải tư vấn pháp lý chính thức/);
  }
});

test('2. Legacy v1.1 CaseSummary without v1.2 fields renders safely with default disclaimer', () => {
  const legacyV11 = {
    status: 'CLARIFICATION_REQUIRED',
    reason_code: 'MISSING_CRITICAL_FACTS',
    known_facts: [],
    candidate_issues: ['CONTRACT_TERM'],
    missing_facts: [],
    refined_issues: [],
    fields_needed: ['CONTRACT_TYPE'],
    clarification_questions: [],
    planned_evidence: [],
    planned_calculators: [],
    scope_caveats: [],
  } as unknown as CaseSummary;

  const html = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={null}
      hasConversation={true}
      caseSummary={legacyV11}
      requestMode="CASE_ANALYSIS"
    />,
  );
  assert.match(html, /Sự kiện đã ghi nhận/);
  assert.doesNotMatch(html, /Áp dụng quy tắc \(v1\.2\)/);
  assert.doesNotMatch(html, /Phương án cân nhắc, rủi ro/);
  assert.match(html, /role="note"/);
  assert.match(html, /không phải tư vấn pháp lý chính thức hay phán quyết/);
});

test('3. MessageInput displays conditional disclaimer and DIRECT_QA hides CaseAnalysisSections', () => {
  const inputHtml = renderToStaticMarkup(<MessageInput onSend={() => undefined} />);
  assert.match(inputHtml, /chỉ hỗ trợ tra cứu và phân tích có điều kiện, không phải tư vấn pháp lý chính thức/);

  const directHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={sampleCitations()}
      toolTrace={[]}
      verification={{ status: 'SUPPORTED', warnings: [], checks: [] }}
      hasConversation={true}
      caseSummary={null}
      requestMode="DIRECT_QA"
    />,
  );
  assert.doesNotMatch(directHtml, /Phương án cân nhắc/);
  assert.doesNotMatch(directHtml, /Kiểm chứng Guardrail v2/);
  assert.match(directHtml, /Điều 35, Khoản 1/);
});
