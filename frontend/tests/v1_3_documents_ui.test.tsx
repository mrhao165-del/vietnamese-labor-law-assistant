import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';

import { createApiClient } from '../src/api/client';
import { ApiClientError } from '../src/api/errors';
import type {
  CaseDocumentRecord,
  DocumentAnalysisDetailResponse,
} from '../src/api/types';
import { CaseDocumentsSection } from '../src/components/CaseDocumentsSection';
import { EvidencePanel } from '../src/components/EvidencePanel';
import { MobileEvidenceSheet } from '../src/components/MobileEvidenceSheet';

function makeDoc(
  id: string,
  name: string,
  quality: CaseDocumentRecord['extraction_quality'],
): CaseDocumentRecord {
  return {
    id,
    case_id: 'case-12',
    owner_id: null,
    stored_filename: '00000000-0000-4000-8000-000000000001.docx',
    display_name_sanitized: name,
    media_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    compressed_size_bytes: 12_400,
    expanded_size_bytes: 48_000,
    sha256: 'a'.repeat(64),
    extraction_quality: quality,
    retention_expires_at: '2026-12-08T12:00:00Z',
    created_at: '2026-12-07T12:00:00Z',
  };
}

function sampleAnalysis(): DocumentAnalysisDetailResponse {
  return {
    document: makeDoc('doc-ok', 'hop_dong_48_thang.docx', 'OK'),
    fact_policy: {
      extraction_quality: 'OK',
      fact_extraction_allowed: true,
      reference_only: false,
      rule_critical_eligible: true,
      requires_user_confirmation: false,
      default_verification_status: 'UNVERIFIED',
      warning_vi: null,
    },
    page_count: 1,
    scan_only_pages: [],
    ocr_attempted: false,
    evidences: [],
    user_document_refs: [
      {
        ref_type: 'user_document',
        document_id: 'doc-ok',
        evidence_id: 'DE-P0000',
        page_or_block: 'paragraph:0',
        extraction_quality: 'HIGH_TEXT',
        quote: 'Hợp đồng lao động xác định thời hạn 48 tháng.',
      },
    ],
    extracted_clauses: [],
    comparison_allowed: true,
    contract_comparisons: [
      {
        finding_id: 'CMP-001',
        topic: 'CONTRACT_DURATION',
        status: 'CONFLICT_WITH_LAW',
        contract_clause_summary_vi: 'Theo hợp đồng bạn cung cấp: thời hạn 48 tháng.',
        statutory_rule_summary_vi:
          'Theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019: Hợp đồng xác định thời hạn tối đa 36 tháng.',
        comparison_summary_vi:
          'Điều khoản 48 tháng trong hợp đồng vượt khung tối đa 36 tháng theo điểm b khoản 1 Điều 20.',
        contract_refs: [
          {
            ref_type: 'user_document',
            document_id: 'doc-ok',
            evidence_id: 'DE-P0000',
            page_or_block: 'paragraph:0',
            extraction_quality: 'HIGH_TEXT',
            quote: 'Hợp đồng lao động xác định thời hạn 48 tháng.',
          },
        ],
        law_refs: [
          {
            ref_type: 'canonical_law',
            chunk_id: 'll_d0c5f537983c0aad635529f412e426f5',
            article_number: 20,
            clause_number: 1,
            point_label: 'b',
            content_sha256: 'f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647',
          },
        ],
      },
    ],
    conflation_count: 0,
    guardrail_status: 'SUPPORTED',
    prompt_injection_signals: [],
    warnings_vi: [],
    disclaimer_vi: 'Chỉ hỗ trợ tra cứu, không phải tư vấn pháp lý chính thức.',
  };
}

test('1. CaseDocumentsSection renders all 5 ExtractionQuality badges, provenance preview, comparison separation, and delete controls', () => {
  const docs = [
    makeDoc('doc-ok', 'hop_dong_48_thang.docx', 'OK'),
    makeDoc('doc-low', 'bang_phuc_tap.docx', 'LOW_CONFIDENCE_LAYOUT'),
    makeDoc('doc-garbled', 'loi_font.pdf', 'GARBLED_TEXT'),
    makeDoc('doc-ocr', 'scan.pdf', 'NEEDS_OCR'),
    makeDoc('doc-bad', 'khong_ho_tro.pdf', 'UNSUPPORTED'),
  ];
  const html = renderToStaticMarkup(
    <CaseDocumentsSection
      caseId="case-12"
      documents={docs}
      selectedAnalysis={sampleAnalysis()}
      onUploadFile={() => undefined}
      onSelectDocumentAnalysis={() => undefined}
      onDeleteDocument={() => undefined}
      onDeleteCase={() => undefined}
    />,
  );

  assert.match(html, /Văn bản rõ ràng \(OK\)/);
  assert.match(html, /Bố cục phức tạp \(chỉ tham khảo\)/);
  assert.match(html, /Lỗi font \/ ký tự rác \(GARBLED_TEXT\)/);
  assert.match(html, /Bản scan cần text layer \(NEEDS_OCR\)/);
  assert.match(html, /Không hỗ trợ trích xuất \(UNSUPPORTED\)/);
  assert.match(html, /DE-P0000/);
  assert.match(html, /paragraph:0/);
  assert.match(html, /USER_DOCUMENT/);
  assert.match(html, /CANONICAL_LAW/);
  assert.match(html, /Có dấu hiệu khác quy định luật/);
  assert.match(html, /ll_d0c5f537983c0aad635529f412e426f5/);
  assert.match(html, /Xóa tài liệu/);
  assert.match(html, /Xóa hồ sơ vụ việc/);
});

test('2. EvidencePanel and MobileEvidenceSheet integrate attachment tab cleanly without breaking Direct-QA', () => {
  const mobileHtml = renderToStaticMarkup(
    <MobileEvidenceSheet
      open={true}
      onClose={() => undefined}
      citations={[]}
      toolTrace={[]}
      verification={null}
      caseId="case-12"
      caseDocuments={[makeDoc('doc-ok', 'hop_dong.docx', 'OK')]}
      onUploadDocument={() => undefined}
      onDeleteDocument={() => undefined}
      onDeleteCase={() => undefined}
    />,
  );
  assert.match(mobileHtml, /Tài liệu đính kèm hồ sơ/);
  assert.match(mobileHtml, /hop_dong\.docx/);

  const panelHtml = renderToStaticMarkup(
    <EvidencePanel
      citations={[]}
      toolTrace={[]}
      verification={null}
      hasConversation={false}
      caseId="case-12"
      caseDocuments={[makeDoc('doc-ok', 'hop_dong.docx', 'OK')]}
      onUploadDocument={() => undefined}
    />,
  );
  assert.match(panelHtml, /Tài liệu/);
});

test('3. Multipart upload omits JSON Content-Type and maps upload error codes to Vietnamese', async () => {
  const seenHeaders: Record<string, string>[] = [];
  const seenUrls: string[] = [];

  const client = createApiClient({
    fetchImpl: async (input, init) => {
      seenUrls.push(String(input));
      seenHeaders.push((init?.headers ?? {}) as Record<string, string>);
      if (String(input).includes('/documents/doc-bad')) {
        return new Response(
          JSON.stringify({
            request_id: 'r1',
            error_code: 'PUBLIC_UPLOAD_DISABLED',
            message: 'Yêu cầu không thể được xử lý.',
            retryable: false,
            timestamp: '2026-12-07T00:00:00Z',
          }),
          { status: 403, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(
        JSON.stringify({
          document: makeDoc('doc-ok', 'hd.docx', 'OK'),
          fact_policy: {
            extraction_quality: 'OK',
            fact_extraction_allowed: true,
            reference_only: false,
            rule_critical_eligible: true,
            requires_user_confirmation: false,
            default_verification_status: 'UNVERIFIED',
          },
          scan_only_pages: [],
          ocr_attempted: false,
          evidences: [],
          user_document_refs: [],
          prompt_injection_signals: [],
          warnings_vi: [],
          parse_latency_ms: 12.5,
        }),
        { status: 201, headers: { 'Content-Type': 'application/json' } },
      );
    },
  });

  const blob = new Blob(['test'], {
    type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  });
  const res = await client.uploadCaseDocument('case-12', blob, 'hd.docx');
  assert.equal(res.document.id, 'doc-ok');
  assert.equal(seenHeaders[0]['Content-Type'], undefined);

  await assert.rejects(
    () => client.deleteCaseDocument('case-12', 'doc-bad'),
    (err: unknown) =>
      err instanceof ApiClientError && err.message.includes('cấu hình public'),
  );

  await client.chat('Kiểm tra hợp đồng', 'conv-1', undefined, 'case-12');
  assert.equal(seenHeaders[2]['Content-Type'], 'application/json');
  assert.equal(seenUrls[2], '/api/v1/chat');
});
