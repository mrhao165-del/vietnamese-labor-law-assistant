export type Route =
  | 'RETRIEVAL_ONLY'
  | 'CALCULATOR_ONLY'
  | 'RETRIEVAL_AND_CALCULATOR'
  | 'CASE_ANALYSIS'
  | 'OUT_OF_SCOPE';
export type RequestMode = 'DIRECT_QA' | 'CASE_ANALYSIS' | 'OUT_OF_SCOPE';
export type RefinedIssueStatus = 'ACTIVE' | 'POSSIBLE' | 'RESOLVED_OUT' | 'UNSUPPORTED_SCOPE';
export type FactCriticality = 'CRITICAL' | 'IMPORTANT' | 'OPTIONAL';
export type DatePrecision = 'EXACT' | 'MONTH' | 'YEAR' | 'RELATIVE' | 'UNKNOWN';
export type ExtractionQuality =
  | 'OK'
  | 'LOW_CONFIDENCE_LAYOUT'
  | 'GARBLED_TEXT'
  | 'NEEDS_OCR'
  | 'UNSUPPORTED';
export type ContractComparisonStatus =
  | 'CONFLICT_WITH_LAW'
  | 'CONSISTENT_WITH_LAW'
  | 'REQUIRES_CLARIFICATION'
  | 'LOW_QUALITY_BLOCKED'
  | 'INSUFFICIENT_CONTRACT_DATA';
export type VerificationStatus =
  | 'SUPPORTED'
  | 'PARTIALLY_SUPPORTED'
  | 'UNSUPPORTED'
  | 'INSUFFICIENT_CONTEXT'
  | 'CLARIFICATION_REQUIRED'
  | 'ARTICLE_NOT_FOUND'
  | 'OUT_OF_SCOPE'
  | 'OUTPUT_INVALID';
export type FeedbackValue = 'up' | 'down';

export interface ApiErrorEnvelope {
  request_id: string;
  error_code: string;
  message: string;
  retryable: boolean;
  details?: Record<string, unknown>;
  timestamp: string;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface Citation {
  index: number;
  chunk_id: string;
  article_number: number;
  clause_number: number | null;
  point_label: string | null;
  excerpt: string;
  document_name: string | null;
  source_file: string | null;
}

export interface ToolTrace {
  sequence: number;
  tool_name: string;
  status: string;
  duration_ms: number;
  parameters: Record<string, unknown>;
  result_summary: string | null;
  error_code: string | null;
}

export interface VerificationCheck {
  label: string;
  passed: boolean;
  kind?: string;
  status?: string;
  reason_codes?: string[];
}

export interface Verification {
  status: VerificationStatus;
  warnings: string[];
  checks: VerificationCheck[];
}

export interface CaseFactSummary {
  fact_id: string;
  fact_key: string;
  fact_type: string;
  raw_value: string;
  normalized_value: string | number | boolean;
  assertion_mode: string;
  verification_status: string;
}

export interface MissingFactSummary {
  issue_code: string;
  fact_key: string;
  criticality: FactCriticality | string;
  reason: string;
}

export interface RefinedIssueSummary {
  issue_code: string;
  status: RefinedIssueStatus | string;
  supporting_fact_ids: string[];
  missing_fact_keys: string[];
  rationale_code: string;
}

export interface PlannedEvidenceSummary {
  evidence_id: string;
  issue_code: string;
  article_number: number;
  clause_number: number | null;
  required: boolean;
  description_vi: string;
}

export interface CalculatorResultSummary {
  call_id: string;
  tool_name: string;
  status: string;
  rule_id: string | null;
  values: Record<string, unknown>;
  legal_basis_chunk_ids: string[];
  error_code: string | null;
}

export interface LegalApplicationSummary {
  application_id: string;
  issue_code: string;
  rule_id: string | null;
  rule_version: string | null;
  outcome_code: string;
  outcome_summary_vi: string;
  conclusion_strength: string;
  assumptions: string[];
  caveats: string[];
  facts_used: string[];
  evidence_chunk_ids: string[];
  calculator_call_ids: string[];
}

export interface DecisionOptionSummary {
  option_id: string;
  application_id: string;
  issue_code: string;
  condition_vi: string;
  possible_action_vi: string;
  expected_effect_vi: string;
  risks_vi: string[];
  assumptions_vi: string[];
  next_checks_vi: string[];
  recommended_action_category: string;
}

export interface GuardrailClaimSummary {
  claim_id: string;
  kind: string;
  status: string;
  reason_codes: string[];
  valid_ref_count: number;
  total_ref_count: number;
}

export interface GuardrailV2Summary {
  status: string;
  provenance_integrity_rate: number | null;
  released_provenance_integrity_rate: number | null;
  unsupported_application_claim_released: number;
  released_claim_count: number;
  blocked_claim_count: number;
  warnings: string[];
  failed_closed: boolean;
}

export interface CaseTelemetrySummary {
  tool_count: number;
  retrieval_call_count: number;
  calculator_call_count: number;
  llm_call_count: number;
  context_chars_used: number;
}

export interface TimelineEventSummary {
  event_id: string;
  event_type: string;
  date_value: string;
  date_precision: DatePrecision | string;
  raw_expression?: string | null;
  assertion_mode: string;
  verification_status: string;
  source_type: string;
  source_ref: string;
  conflict_group_id?: string | null;
  calculator_eligible: boolean;
}

export interface TemporalConflictSummary {
  conflict_group_id: string;
  conflict_kind: string;
  event_ids: string[];
  event_types: string[];
  reason_vi: string;
  blocks_calculator: boolean;
}

export interface AttachedDocumentSummary {
  document_id: string;
  display_name_sanitized: string;
  extraction_quality: ExtractionQuality | string;
  comparison_allowed: boolean;
  clause_count: number;
}

export interface CaseDocumentRecord {
  id: string;
  case_id: string;
  owner_id?: string | null;
  stored_filename: string;
  display_name_sanitized: string;
  media_type: string;
  compressed_size_bytes: number;
  expanded_size_bytes: number;
  sha256: string;
  extraction_quality: ExtractionQuality | string;
  retention_expires_at?: string | null;
  created_at: string;
}

export interface DocumentFactPolicy {
  extraction_quality: ExtractionQuality | string;
  fact_extraction_allowed: boolean;
  reference_only: boolean;
  rule_critical_eligible: boolean;
  requires_user_confirmation: boolean;
  default_verification_status: string;
  warning_vi?: string | null;
}

export interface DocumentEvidence {
  evidence_id: string;
  document_id: string;
  document_type: string;
  page_number?: number | null;
  paragraph_index?: number | null;
  table_index?: number | null;
  row_index?: number | null;
  col_index?: number | null;
  block_index?: number | null;
  text: string;
  extraction_method: string;
  extraction_quality: ExtractionQuality | string;
  prompt_injection_signals: string[];
}

export interface UserDocumentRef {
  ref_type: 'user_document';
  document_id: string;
  evidence_id: string;
  page_or_block: string;
  extraction_quality: string;
  quote: string;
}

export interface CanonicalLawRef {
  ref_type: 'canonical_law';
  chunk_id: string;
  article_number: number;
  clause_number?: number | null;
  point_label?: string | null;
  content_sha256: string;
}

export interface ContractClauseExtract {
  clause_id: string;
  clause_kind: string;
  raw_value: string;
  normalized_value: string | number | boolean;
  unit?: string | null;
  source_type: 'USER_DOCUMENT';
  verification_status: 'UNVERIFIED';
  eligible_for_comparison: boolean;
  user_document_ref: UserDocumentRef;
}

export interface ContractComparisonFinding {
  finding_id: string;
  topic: string;
  status: ContractComparisonStatus | string;
  contract_clause_summary_vi: string;
  statutory_rule_summary_vi: string;
  comparison_summary_vi: string;
  contract_refs: UserDocumentRef[];
  law_refs: CanonicalLawRef[];
  calculator_tool?: string | null;
  calculator_rule_id?: string | null;
  calculator_values?: Record<string, unknown>;
  caveats_vi?: string[];
}

export interface DocumentUploadResponse {
  document: CaseDocumentRecord;
  fact_policy: DocumentFactPolicy;
  page_count?: number | null;
  scan_only_pages: number[];
  ocr_attempted: false;
  evidences: DocumentEvidence[];
  user_document_refs: UserDocumentRef[];
  prompt_injection_signals: string[];
  warnings_vi: string[];
  parse_latency_ms: number;
}

export interface DocumentAnalysisDetailResponse {
  document: CaseDocumentRecord;
  fact_policy: DocumentFactPolicy;
  page_count?: number | null;
  scan_only_pages: number[];
  ocr_attempted: false;
  evidences: DocumentEvidence[];
  user_document_refs: UserDocumentRef[];
  extracted_clauses: ContractClauseExtract[];
  comparison_allowed: boolean;
  contract_comparisons: ContractComparisonFinding[];
  conflation_count: number;
  guardrail_status?: string | null;
  prompt_injection_signals: string[];
  warnings_vi: string[];
  disclaimer_vi: string;
}

export interface CaseRecord {
  id: string;
  owner_id?: string | null;
  title: string;
  status: string;
  created_at: string;
  updated_at: string;
  conversation_ids: string[];
}

export interface CaseSummary {
  status: string;
  reason_code: string;
  known_facts: CaseFactSummary[];
  candidate_issues: string[];
  missing_facts: MissingFactSummary[];
  refined_issues: RefinedIssueSummary[];
  fields_needed: string[];
  clarification_questions: string[];
  planned_evidence: PlannedEvidenceSummary[];
  planned_calculators: string[];
  scope_caveats: string[];
  calculator_results?: CalculatorResultSummary[];
  legal_applications?: LegalApplicationSummary[];
  decision_options?: DecisionOptionSummary[];
  guardrail_claims?: GuardrailClaimSummary[];
  guardrail_summary?: GuardrailV2Summary | null;
  timeline_events?: TimelineEventSummary[];
  temporal_conflicts?: TemporalConflictSummary[];
  attached_documents?: AttachedDocumentSummary[];
  contract_comparisons?: ContractComparisonFinding[];
  telemetry?: CaseTelemetrySummary | null;
  disclaimer_vi?: string | null;
}

export interface MessageMetadata {
  router_decision?: string | null;
  planned_tools?: string[];
  route?: Route | null;
  request_mode?: RequestMode | null;
  case_id?: string | null;
  case_summary?: CaseSummary | null;
  final_status?: string;
  citations?: Citation[];
  tool_trace?: ToolTrace[];
  verification?: Verification | null;
  warnings?: string[];
  latency_ms?: number;
  pipeline_version?: string;
}

export interface Message {
  id: string;
  conversation_id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  metadata: MessageMetadata;
  feedback: FeedbackValue | null;
}

export interface ChatResponse {
  request_id: string;
  conversation_id: string;
  case_id?: string | null;
  user_message_id: string;
  assistant_message_id: string;
  answer: string;
  answer_text: string;
  verification_code: string | null;
  user_facing_message: string | null;
  router_decision: string | null;
  planned_tools: string[];
  route: Route | null;
  request_mode?: RequestMode | null;
  case_summary?: CaseSummary | null;
  final_status: string;
  citations: Citation[];
  tool_trace: ToolTrace[];
  verification: Verification | null;
  warnings: string[];
  latency_ms: number;
  pipeline_version: string;
  created_at: string;
}

export interface Readiness {
  ready: boolean;
  checks: Record<string, boolean>;
}
