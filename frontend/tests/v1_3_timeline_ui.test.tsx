import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';

import type { CaseSummary } from '../src/api/types';
import { EvidencePanel } from '../src/components/EvidencePanel';
import { MobileEvidenceSheet } from '../src/components/MobileEvidenceSheet';

function sampleTimelineCaseSummary(): CaseSummary {
  return {
    status: 'CLARIFICATION_REQUIRED',
    reason_code: 'CONFLICTING_FACTS',
    known_facts: [],
    candidate_issues: ['CONTRACT_TERM'],
    missing_facts: [],
    refined_issues: [],
    fields_needed: ['CONTRACT_START_DATE'],
    clarification_questions: [],
    planned_evidence: [],
    planned_calculators: [],
    scope_caveats: [],
    timeline_events: [
      {
        event_id: 'EVT-001',
        event_type: 'CONTRACT_START',
        date_value: '2025-01-01',
        date_precision: 'EXACT',
        raw_expression: '01/01/2025',
        assertion_mode: 'EXPLICIT',
        verification_status: 'DISPUTED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r1',
        conflict_group_id: 'TCG-CONTRACT_START-001',
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-002',
        event_type: 'CONTRACT_START',
        date_value: '2025-02-01',
        date_precision: 'EXACT',
        assertion_mode: 'EXPLICIT',
        verification_status: 'DISPUTED',
        source_type: 'USER_DOCUMENT',
        source_ref: 'user_document:contract-1',
        conflict_group_id: 'TCG-CONTRACT_START-001',
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-003',
        event_type: 'WAGE_DUE',
        date_value: 'tháng 03/2026',
        date_precision: 'MONTH',
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r1',
        conflict_group_id: null,
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-004',
        event_type: 'CONTRACT_SIGNED',
        date_value: 'năm 2024',
        date_precision: 'YEAR',
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r1',
        conflict_group_id: null,
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-005',
        event_type: 'TERMINATION_EFFECTIVE',
        date_value: 'cuối tháng sau',
        date_precision: 'RELATIVE',
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r1',
        conflict_group_id: null,
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-006',
        event_type: 'CONTRACT_END',
        date_value: 'không rõ',
        date_precision: 'UNKNOWN',
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r1',
        conflict_group_id: null,
        calculator_eligible: false,
      },
      {
        event_id: 'EVT-007',
        event_type: 'NOTICE_GIVEN',
        date_value: '2026-04-01',
        date_precision: 'EXACT',
        assertion_mode: 'EXPLICIT',
        verification_status: 'CORROBORATED',
        source_type: 'USER_MESSAGE',
        source_ref: 'user_message:r2',
        conflict_group_id: null,
        calculator_eligible: true,
      },
    ],
    temporal_conflicts: [
      {
        conflict_group_id: 'TCG-CONTRACT_START-001',
        conflict_kind: 'SAME_EVENT_DATE_CONFLICT',
        event_ids: ['EVT-001', 'EVT-002'],
        event_types: ['CONTRACT_START'],
        reason_vi: 'Có 2 mốc thời gian khác nhau cho cùng sự kiện CONTRACT_START.',
        blocks_calculator: true,
      },
    ],
  };
}

test('1. LegalTimelineSection renders all 5 DatePrecision levels, calculator eligibility, and conflict banner on desktop and mobile', () => {
  const summary = sampleTimelineCaseSummary();
  const desktopHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={null}
      hasConversation={true}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );
  const mobileHtml = renderToStaticMarkup(
    <MobileEvidenceSheet
      open={true}
      onClose={() => undefined}
      citations={[]}
      toolTrace={[]}
      verification={null}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );

  for (const html of [desktopHtml, mobileHtml]) {
    assert.match(html, /Dòng thời gian vụ việc \(Legal Timeline\)/);
    assert.match(html, /role="alert"/);
    assert.match(html, /hệ thống không tự động ghi đè/);
    assert.match(html, /TCG-CONTRACT_START-001/);
    assert.match(html, /Mâu thuẫn cùng mốc sự kiện/);
    assert.match(html, /2025-01-01/);
    assert.match(html, /2025-02-01/);
    assert.match(html, /nguyên văn: 01\/01\/2025/);
    assert.match(html, /Chính xác \(EXACT\)/);
    assert.match(html, /Theo tháng \(MONTH\)/);
    assert.match(html, /Theo năm \(YEAR\)/);
    assert.match(html, /Tương đối \/ ước lượng \(RELATIVE\)/);
    assert.match(html, /Chưa xác định \(UNKNOWN\)/);
    assert.match(html, /Đủ điều kiện tính toán/);
    assert.match(html, /Chưa đủ điều kiện tính toán/);
    assert.match(html, /Đang xung đột \(DISPUTED\)/);
    assert.match(html, /Khớp đa nguồn \(CORROBORATED\)/);
  }
});

test('2. Timeline section stays hidden when CaseSummary has no timeline events or DIRECT_QA is active', () => {
  const emptyTimeline: CaseSummary = {
    status: 'CLARIFICATION_REQUIRED',
    reason_code: 'MISSING_CRITICAL_FACTS',
    known_facts: [],
    candidate_issues: ['CONTRACT_TERM'],
    missing_facts: [],
    refined_issues: [],
    fields_needed: ['CONTRACT_START_DATE'],
    clarification_questions: [],
    planned_evidence: [],
    planned_calculators: [],
    scope_caveats: [],
  };

  const caseHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={null}
      hasConversation={true}
      caseSummary={emptyTimeline}
      requestMode="CASE_ANALYSIS"
    />,
  );
  assert.doesNotMatch(caseHtml, /Dòng thời gian vụ việc/);

  const directHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={{ status: 'SUPPORTED', warnings: [], checks: [] }}
      hasConversation={true}
      caseSummary={null}
      requestMode="DIRECT_QA"
    />,
  );
  assert.doesNotMatch(directHtml, /Dòng thời gian vụ việc/);
});
