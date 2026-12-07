import type { MessageMetadata, RequestMode } from './types';

export interface ModeBadgeDisplay {
  mode: RequestMode;
  label: string;
  toneClass: string;
}

const DIRECT_ROUTES = new Set([
  'RETRIEVAL_ONLY',
  'CALCULATOR_ONLY',
  'RETRIEVAL_AND_CALCULATOR',
]);

export function resolveRequestMode(metadata?: MessageMetadata | null): RequestMode | null {
  if (!metadata) return null;
  if (
    metadata.request_mode === 'DIRECT_QA' ||
    metadata.request_mode === 'CASE_ANALYSIS' ||
    metadata.request_mode === 'OUT_OF_SCOPE'
  ) {
    return metadata.request_mode;
  }
  if (metadata.case_summary || metadata.route === 'CASE_ANALYSIS') {
    return 'CASE_ANALYSIS';
  }
  if (metadata.route === 'OUT_OF_SCOPE') {
    return 'OUT_OF_SCOPE';
  }
  if (metadata.route && DIRECT_ROUTES.has(metadata.route)) {
    return 'DIRECT_QA';
  }
  return null;
}

export function modeBadgeInfo(mode: RequestMode): ModeBadgeDisplay {
  switch (mode) {
    case 'DIRECT_QA':
      return {
        mode,
        label: 'Tra cứu điều luật',
        toneClass: 'bg-emerald-50 text-emerald-800 border-emerald-200',
      };
    case 'CASE_ANALYSIS':
      return {
        mode,
        label: 'Phân tích tình huống',
        toneClass: 'bg-sky-50 text-sky-800 border-sky-200',
      };
    case 'OUT_OF_SCOPE':
      return {
        mode,
        label: 'Ngoài phạm vi',
        toneClass: 'bg-slate-100 text-slate-700 border-slate-200',
      };
  }
}

const ISSUE_CODE_LABELS: Record<string, string> = {
  CONTRACT_TERM: 'Loại & thời hạn hợp đồng (Điều 20)',
  EMPLOYEE_UNILATERAL_TERMINATION: 'Đơn phương chấm dứt hợp đồng (Điều 35)',
};

export function issueCodeLabel(issueCode: string): string {
  return ISSUE_CODE_LABELS[issueCode] ?? issueCode;
}

const REFINED_STATUS_INFO: Record<string, { label: string; toneClass: string }> = {
  ACTIVE: {
    label: 'Đủ dữ kiện trọng yếu (ACTIVE)',
    toneClass: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  },
  POSSIBLE: {
    label: 'Cần làm rõ thêm (POSSIBLE)',
    toneClass: 'bg-amber-50 text-amber-800 border-amber-200',
  },
  RESOLVED_OUT: {
    label: 'Đã loại trừ (RESOLVED_OUT)',
    toneClass: 'bg-slate-100 text-slate-700 border-slate-200',
  },
  UNSUPPORTED_SCOPE: {
    label: 'Ngoài phạm vi quy tắc (UNSUPPORTED_SCOPE)',
    toneClass: 'bg-rose-50 text-rose-800 border-rose-200',
  },
};

export function refinedIssueStatusInfo(status: string): { label: string; toneClass: string } {
  return (
    REFINED_STATUS_INFO[status] ?? {
      label: status,
      toneClass: 'bg-slate-100 text-slate-700 border-slate-200',
    }
  );
}

const CRITICALITY_LABELS: Record<string, string> = {
  CRITICAL: 'Bắt buộc',
  IMPORTANT: 'Quan trọng',
  OPTIONAL: 'Bổ trợ',
};

export function factCriticalityLabel(criticality: string): string {
  return CRITICALITY_LABELS[criticality] ?? criticality;
}

const MISSING_REASON_LABELS: Record<string, string> = {
  ABSENT: 'Chưa được cung cấp',
  INFERRED_NOT_ALLOWED: 'Mới suy đoán gián tiếp, cần xác nhận',
  NON_EXACT_VALUE: 'Thời điểm/giá trị chưa cụ thể',
  CONFLICTING_VALUES: 'Có dữ kiện xung đột',
  CONDITIONAL_TRIGGERED: 'Phát sinh điều kiện bổ sung (Điều 97.4)',
};

export function missingReasonLabel(reason: string): string {
  return MISSING_REASON_LABELS[reason] ?? reason;
}

export function assertionModeLabel(mode: string): string {
  return mode === 'EXPLICIT' ? 'Nêu rõ' : mode === 'INFERRED' ? 'Suy đoán' : mode;
}

const CONCLUSION_STRENGTH_INFO: Record<string, { label: string; toneClass: string }> = {
  CONDITIONAL_SUPPORTED: {
    label: 'Hỗ trợ có điều kiện',
    toneClass: 'bg-sky-50 text-sky-800 border-sky-200',
  },
  QUALIFIED_EXCEPTION: {
    label: 'Ngoại lệ có điều kiện',
    toneClass: 'bg-amber-50 text-amber-800 border-amber-200',
  },
  EXTERNAL_REGULATION_REQUIRED: {
    label: 'Cần quy định riêng',
    toneClass: 'bg-amber-50 text-amber-800 border-amber-200',
  },
  INSUFFICIENT_FACTS: {
    label: 'Chưa đủ sự kiện',
    toneClass: 'bg-slate-100 text-slate-700 border-slate-200',
  },
  UNSUPPORTED_SCOPE: {
    label: 'Ngoài phạm vi quy tắc',
    toneClass: 'bg-rose-50 text-rose-800 border-rose-200',
  },
};

export function conclusionStrengthInfo(strength: string): { label: string; toneClass: string } {
  return (
    CONCLUSION_STRENGTH_INFO[strength] ?? {
      label: strength,
      toneClass: 'bg-slate-100 text-slate-700 border-slate-200',
    }
  );
}

const CLAIM_KIND_LABELS: Record<string, string> = {
  FACT: 'Sự kiện (FACT)',
  LEGAL: 'Nguồn luật (LEGAL)',
  CALCULATION: 'Tính toán (CALCULATION)',
  APPLICATION: 'Áp dụng quy tắc (APPLICATION)',
  OPTION: 'Phương án cân nhắc (OPTION)',
  RECOMMENDATION: 'Bước tiếp theo (RECOMMENDATION)',
};

export function claimKindLabel(kind: string): string {
  return CLAIM_KIND_LABELS[kind] ?? kind;
}

const ACTION_CATEGORY_LABELS: Record<string, string> = {
  GATHER_EVIDENCE: 'Thu thập chứng cứ',
  VERIFY_CONTRACT: 'Kiểm tra hợp đồng',
  VERIFY_TIMELINE: 'Đối chiếu mốc thời gian',
  CONSULT_COUNSEL: 'Tham vấn chuyên môn',
  CONTACT_LABOR_AUTHORITY: 'Liên hệ cơ quan lao động',
  DOCUMENT_COMMUNICATION: 'Trao đổi bằng văn bản',
  PREPARE_NOTICE: 'Chuẩn bị thông báo',
};

export function actionCategoryLabel(category: string): string {
  return ACTION_CATEGORY_LABELS[category] ?? category;
}
