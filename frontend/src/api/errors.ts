import type { ApiErrorEnvelope } from './types';

export type ApiErrorKind = 'network' | 'timeout' | 'validation' | 'unavailable' | 'http';

const DEFAULT_ERROR_MESSAGES: Record<ApiErrorKind, string> = {
  timeout:
    'Yêu cầu xử lý vượt quá thời gian chờ phản hồi. Vui lòng thử lại hoặc chia nhỏ câu hỏi.',
  network: 'Không thể kết nối tới máy chủ. Vui lòng kiểm tra kết nối mạng và thử lại.',
  unavailable: 'Hệ thống tạm thời chưa sẵn sàng xử lý yêu cầu này. Vui lòng thử lại sau.',
  validation: 'Nội dung gửi lên chưa hợp lệ. Vui lòng kiểm tra và thử lại.',
  http: 'Máy chủ trả về lỗi không mong muốn. Vui lòng thử lại.',
};

const ERROR_CODE_MESSAGES: Record<string, string> = {
  PUBLIC_UPLOAD_DISABLED:
    'Chức năng tải tệp lên đang bị khóa trên cấu hình public để bảo vệ an toàn dữ liệu.',
  FILE_TOO_LARGE: 'Dung lượng tệp vượt quá giới hạn 10 MB cho phép.',
  ARCHIVE_EXPANSION_LIMIT_EXCEEDED:
    'Tệp DOCX giải nén vượt quá giới hạn an toàn (chống ZIP-bomb).',
  UNSUPPORTED_FILE_TYPE: 'Chỉ hỗ trợ tải lên tệp định dạng .docx hoặc .pdf.',
  FILE_SIGNATURE_MISMATCH:
    'Định dạng thực của tệp không khớp phần mở rộng (.docx/.pdf) hoặc tệp đã bị thay đổi.',
  PATH_TRAVERSAL_REJECTED: 'Tên tệp chứa ký tự đường dẫn không hợp lệ.',
  ENCRYPTED_DOCUMENT: 'Tài liệu đang đặt mật khẩu hoặc bị mã hóa nên không thể phân tích.',
  EMPTY_DOCUMENT: 'Tệp tải lên bị rỗng hoặc không có nội dung văn bản.',
  DOCUMENT_PARSE_TIMEOUT: 'Quá thời gian xử lý tài liệu; vui lòng thử lại với tệp gọn hơn.',
  CASE_OWNERSHIP_FORBIDDEN: 'Bạn không có quyền truy cập hồ sơ vụ việc này.',
};

export class ApiClientError extends Error {
  constructor(
    public readonly kind: ApiErrorKind,
    public readonly envelope?: ApiErrorEnvelope,
  ) {
    const codeMessage = envelope?.error_code
      ? ERROR_CODE_MESSAGES[envelope.error_code]
      : undefined;
    super(codeMessage || envelope?.message?.trim() || DEFAULT_ERROR_MESSAGES[kind]);
    this.name = 'ApiClientError';
  }
}
