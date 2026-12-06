export type Route =
  | 'RETRIEVAL_ONLY'
  | 'CALCULATOR_ONLY'
  | 'RETRIEVAL_AND_CALCULATOR'
  | 'CASE_ANALYSIS'
  | 'OUT_OF_SCOPE';
export type RequestMode = 'DIRECT_QA' | 'CASE_ANALYSIS' | 'OUT_OF_SCOPE';
export type RefinedIssueStatus = 'ACTIVE' | 'POSSIBLE' | 'RESOLVED_OUT' | 'UNSUPPORTED_SCOPE';
export type FactCriticality = 'CRITICAL' | 'IMPORTANT' | 'OPTIONAL';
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

export interface Verification {
  status: VerificationStatus;
  warnings: string[];
  checks: Array<{ label: string; passed: boolean }>;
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
}

export interface MessageMetadata {
  router_decision?: string | null;
  planned_tools?: string[];
  route?: Route | null;
  request_mode?: RequestMode | null;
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
