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

export class ApiClientError extends Error {
  constructor(
    public readonly kind: ApiErrorKind,
    public readonly envelope?: ApiErrorEnvelope,
  ) {
    super(envelope?.message?.trim() || DEFAULT_ERROR_MESSAGES[kind]);
    this.name = 'ApiClientError';
  }
}
