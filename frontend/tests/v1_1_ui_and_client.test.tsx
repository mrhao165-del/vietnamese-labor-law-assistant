import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';

import {
  createApiClient,
  DEFAULT_TIMEOUT_MS,
  MAX_TIMEOUT_MS,
  MIN_TIMEOUT_MS,
  resolveTimeoutMs,
} from '../src/api/client';
import { ApiClientError } from '../src/api/errors';
import { resolveRequestMode } from '../src/api/modeLabels';
import type { CaseSummary, Message } from '../src/api/types';
import { EvidencePanel } from '../src/components/EvidencePanel';
import { MessageBubble } from '../src/components/MessageBubble';
import { MobileEvidenceSheet } from '../src/components/MobileEvidenceSheet';
import { TopBar } from '../src/components/TopBar';

function sampleCaseSummary(overrides: Partial<CaseSummary> = {}): CaseSummary {
  return {
    status: 'CLARIFICATION_REQUIRED',
    reason_code: 'MISSING_CRITICAL_FACTS',
    known_facts: [
      {
        fact_id: 'CF-1',
        fact_key: 'UNPAID_WAGES_DURATION',
        fact_type: 'DURATION',
        raw_value: '2 tháng',
        normalized_value: 2,
        assertion_mode: 'EXPLICIT',
        verification_status: 'UNVERIFIED',
      },
    ],
    candidate_issues: ['EMPLOYEE_UNILATERAL_TERMINATION', 'CONTRACT_TERM'],
    missing_facts: [
      {
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        fact_key: 'FORCE_MAJEURE_WAGE_DELAY',
        criticality: 'CRITICAL',
        reason: 'CONDITIONAL_TRIGGERED',
      },
    ],
    refined_issues: [
      {
        issue_code: 'CONTRACT_TERM',
        status: 'ACTIVE',
        supporting_fact_ids: ['CF-1'],
        missing_fact_keys: [],
        rationale_code: 'CRITICAL_FACTS_SATISFIED',
      },
      {
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        status: 'POSSIBLE',
        supporting_fact_ids: [],
        missing_fact_keys: ['FORCE_MAJEURE_WAGE_DELAY'],
        rationale_code: 'CONDITIONAL_FACT_REQUIRED',
      },
    ],
    fields_needed: ['FORCE_MAJEURE_WAGE_DELAY'],
    clarification_questions: [
      'Việc chậm trả lương có xuất phát từ lý do bất khả kháng hay không?',
    ],
    planned_evidence: [
      {
        evidence_id: 'EVR-ART20-1',
        issue_code: 'CONTRACT_TERM',
        article_number: 20,
        clause_number: 1,
        required: true,
        description_vi: 'Điều 20 Khoản 1 Bộ luật Lao động 2019.',
      },
    ],
    planned_calculators: ['calculate_contract_duration'],
    scope_caveats: ['Cần đối chiếu quy định riêng cho ngành nghề đặc thù.'],
    ...overrides,
  };
}

function assistantMessage(metadata: Message['metadata'], content = 'Nội dung phản hồi.'): Message {
  return {
    id: 'msg-1',
    conversation_id: 'conv-1',
    role: 'assistant',
    content,
    created_at: '2026-12-06T00:00:00Z',
    metadata,
    feedback: null,
  };
}

test('1. Mode badge automatically reflects DIRECT_QA, CASE_ANALYSIS, OUT_OF_SCOPE and legacy metadata', () => {
  const directHtml = renderToStaticMarkup(
    <MessageBubble
      message={assistantMessage({
        request_mode: 'DIRECT_QA',
        route: 'RETRIEVAL_ONLY',
        verification: { status: 'SUPPORTED', warnings: [], checks: [] },
      })}
      onFeedback={() => {}}
      onViewCitation={() => {}}
    />,
  );
  assert.match(directHtml, /data-mode="DIRECT_QA"/);
  assert.match(directHtml, /Tra cứu điều luật/);

  const caseHtml = renderToStaticMarkup(
    <MessageBubble
      message={assistantMessage({
        request_mode: 'CASE_ANALYSIS',
        route: 'CASE_ANALYSIS',
        case_summary: sampleCaseSummary(),
        verification: { status: 'CLARIFICATION_REQUIRED', warnings: [], checks: [] },
      })}
      onFeedback={() => {}}
      onViewCitation={() => {}}
    />,
  );
  assert.match(caseHtml, /data-mode="CASE_ANALYSIS"/);
  assert.match(caseHtml, /Phân tích tình huống/);
  assert.match(caseHtml, /Xem hồ sơ tình huống \(1 dữ kiện\)/);

  const outHtml = renderToStaticMarkup(
    <MessageBubble
      message={assistantMessage({
        route: 'OUT_OF_SCOPE',
        verification: { status: 'OUT_OF_SCOPE', warnings: [], checks: [] },
      })}
      onFeedback={() => {}}
      onViewCitation={() => {}}
    />,
  );
  assert.match(outHtml, /data-mode="OUT_OF_SCOPE"/);
  assert.match(outHtml, /Ngoài phạm vi/);

  // Legacy message without explicit request_mode falls back cleanly via route.
  assert.equal(resolveRequestMode({ route: 'CALCULATOR_ONLY' }), 'DIRECT_QA');
  assert.equal(resolveRequestMode({ route: 'CASE_ANALYSIS' }), 'CASE_ANALYSIS');
  assert.equal(resolveRequestMode({}), null);

  const topBarHtml = renderToStaticMarkup(
    <TopBar
      onMenuClick={() => {}}
      onEvidenceClick={() => {}}
      hasCitations={true}
      ready={true}
      activeMode="CASE_ANALYSIS"
    />,
  );
  assert.match(topBarHtml, /Phân tích tình huống/);
});

test('2. Clarification and CaseSummary UI render unverified facts, missing facts, refined statuses, and planned evidence', () => {
  const summary = sampleCaseSummary();
  const panelHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={{ status: 'CLARIFICATION_REQUIRED', warnings: [], checks: [] }}
      hasConversation={true}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );
  assert.match(panelHtml, /Sự kiện đã ghi nhận \(chưa xác minh\)/);
  assert.match(panelHtml, /UNPAID_WAGES_DURATION/);
  assert.match(panelHtml, /Chưa xác minh \(UNVERIFIED\)/);
  assert.match(panelHtml, /Đủ dữ kiện trọng yếu \(ACTIVE\)/);
  assert.match(panelHtml, /Cần làm rõ thêm \(POSSIBLE\)/);
  assert.match(panelHtml, /FORCE_MAJEURE_WAGE_DELAY/);
  assert.match(panelHtml, /Căn cứ dự kiến cần tra cứu \(v1\.2\)/);
  assert.match(panelHtml, /Điều 20 Khoản 1/);
  assert.match(panelHtml, /calculate_contract_duration/);

  const secondSummary = sampleCaseSummary({
    refined_issues: [
      {
        issue_code: 'CONTRACT_TERM',
        status: 'RESOLVED_OUT',
        supporting_fact_ids: [],
        missing_fact_keys: [],
        rationale_code: 'NOT_LABOR_CONTRACT_RELATIONSHIP',
      },
      {
        issue_code: 'EMPLOYEE_UNILATERAL_TERMINATION',
        status: 'UNSUPPORTED_SCOPE',
        supporting_fact_ids: [],
        missing_fact_keys: [],
        rationale_code: 'SPECIAL_OCCUPATION_EXTERNAL_REGULATION',
      },
    ],
  });
  const secondPanelHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={{ status: 'INSUFFICIENT_CONTEXT', warnings: [], checks: [] }}
      hasConversation={true}
      caseSummary={secondSummary}
      requestMode="CASE_ANALYSIS"
    />,
  );
  assert.match(secondPanelHtml, /Đã loại trừ \(RESOLVED_OUT\)/);
  assert.match(secondPanelHtml, /Ngoài phạm vi quy tắc \(UNSUPPORTED_SCOPE\)/);

  const mobileHtml = renderToStaticMarkup(
    <MobileEvidenceSheet
      open={true}
      onClose={() => {}}
      citations={[]}
      toolTrace={[]}
      verification={{ status: 'CLARIFICATION_REQUIRED', warnings: [], checks: [] }}
      caseSummary={summary}
      requestMode="CASE_ANALYSIS"
    />,
  );
  assert.match(mobileHtml, /Hồ sơ tình huống \(chưa xác minh\)/);
  assert.match(mobileHtml, /UNPAID_WAGES_DURATION/);
});

test('3. Direct-QA regression preserves citations, tool traces, and avoids case tab leakage', () => {
  const panelHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[
        {
          index: 1,
          chunk_id: 'll_6af59ba448952c1c927978713d34d984',
          article_number: 35,
          clause_number: 1,
          point_label: null,
          excerpt: 'Người lao động có quyền đơn phương chấm dứt hợp đồng lao động...',
          document_name: 'labor_law',
          source_file: 'labor_law.docx',
        },
      ]}
      toolTrace={[
        {
          sequence: 1,
          tool_name: 'get_clause',
          status: 'ok',
          duration_ms: 42,
          parameters: { article_number: 35, clause_number: 1 },
          result_summary: 'Completed',
          error_code: null,
        },
      ]}
      verification={{
        status: 'SUPPORTED',
        warnings: [],
        checks: [{ label: 'CLAIM-1', passed: true }],
      }}
      hasConversation={true}
      caseSummary={null}
      requestMode="DIRECT_QA"
    />,
  );
  assert.doesNotMatch(panelHtml, /Tình huống/);
  assert.match(panelHtml, /Điều 35, Khoản 1/);
  assert.match(panelHtml, /ll_6af59ba448952c1c927978713d34d984/);
});

test('4. API client timeout aligns with 300s proxy and handles timeout, network, validation, and unavailable errors', async () => {
  assert.equal(DEFAULT_TIMEOUT_MS, 300_000);
  assert.equal(resolveTimeoutMs(undefined), 300_000);
  assert.equal(resolveTimeoutMs('invalid'), 300_000);
  assert.equal(resolveTimeoutMs('1000'), MIN_TIMEOUT_MS);
  assert.equal(resolveTimeoutMs('999999'), MAX_TIMEOUT_MS);
  assert.equal(resolveTimeoutMs('180000'), 180_000);

  const unavailableClient = createApiClient({
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          request_id: 'r1',
          error_code: 'AGENT_WORKFLOW_UNAVAILABLE',
          message: 'Hệ thống đang bận.',
          retryable: true,
          timestamp: '2026-12-06T00:00:00Z',
        }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      ),
  });
  await assert.rejects(
    () => unavailableClient.chat('Xin chào'),
    (err: unknown) =>
      err instanceof ApiClientError && err.kind === 'unavailable' && err.message === 'Hệ thống đang bận.',
  );

  const validationClient = createApiClient({
    fetchImpl: async () => new Response('{}', { status: 422 }),
  });
  await assert.rejects(
    () => validationClient.chat(' '),
    (err: unknown) => err instanceof ApiClientError && err.kind === 'validation',
  );

  const networkClient = createApiClient({
    fetchImpl: async () => {
      throw new TypeError('Failed to fetch');
    },
  });
  await assert.rejects(
    () => networkClient.chat('Câu hỏi'),
    (err: unknown) => err instanceof ApiClientError && err.kind === 'network',
  );

  const timeoutClient = createApiClient({
    timeoutMs: 25,
    fetchImpl: (_input: RequestInfo | URL, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      }),
  });
  await assert.rejects(
    () => timeoutClient.chat('Câu hỏi chậm'),
    (err: unknown) =>
      err instanceof ApiClientError &&
      err.kind === 'timeout' &&
      err.message.includes('quá thời gian chờ'),
  );
});
