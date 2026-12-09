import { ApiClientError } from './errors';
import type {
  ApiErrorEnvelope,
  CaseDocumentRecord,
  CaseRecord,
  ChatResponse,
  Conversation,
  DocumentAnalysisDetailResponse,
  DocumentUploadResponse,
  FeedbackValue,
  Message,
  Readiness,
} from './types';

export const DEFAULT_TIMEOUT_MS = 300_000;
export const MIN_TIMEOUT_MS = 5_000;
export const MAX_TIMEOUT_MS = 300_000;
export const SLOW_REQUEST_WARNING_MS = 15_000;

export function resolveTimeoutMs(raw?: string): number {
  if (!raw) return DEFAULT_TIMEOUT_MS;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed) || parsed <= 0) return DEFAULT_TIMEOUT_MS;
  return Math.min(MAX_TIMEOUT_MS, Math.max(MIN_TIMEOUT_MS, Math.round(parsed)));
}

const rawBaseUrl =
  typeof import.meta !== 'undefined' && import.meta.env
    ? (import.meta.env.VITE_API_BASE_URL as string | undefined)
    : undefined;
const rawTimeoutMs =
  typeof import.meta !== 'undefined' && import.meta.env
    ? (import.meta.env.VITE_API_TIMEOUT_MS as string | undefined)
    : undefined;
const defaultBaseUrl = (rawBaseUrl ?? '').replace(/\/$/, '');
const defaultTimeoutMs = resolveTimeoutMs(rawTimeoutMs);

export interface ApiClientOptions {
  baseUrl?: string;
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
}

export function createApiClient(options: ApiClientOptions = {}) {
  const baseUrl = (options.baseUrl ?? defaultBaseUrl).replace(/\/$/, '');
  const timeoutMs = options.timeoutMs ?? defaultTimeoutMs;
  const fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);

  async function request<T>(
    path: string,
    init: RequestInit = {},
    signal?: AbortSignal,
  ): Promise<T> {
    const controller = new AbortController();
    const timer = globalThis.setTimeout(() => controller.abort(), timeoutMs);
    const abort = () => controller.abort();
    signal?.addEventListener('abort', abort, { once: true });
    try {
      const isFormData = typeof FormData !== 'undefined' && init.body instanceof FormData;
      const defaultHeaders: Record<string, string> = isFormData
        ? {}
        : { 'Content-Type': 'application/json' };
      const response = await fetchImpl(`${baseUrl}${path}`, {
        ...init,
        signal: controller.signal,
        headers: { ...defaultHeaders, ...init.headers },
      });
      if (!response.ok) {
        const envelope = (await response.json().catch(() => undefined)) as
          | ApiErrorEnvelope
          | undefined;
        throw new ApiClientError(
          response.status === 422
            ? 'validation'
            : response.status >= 500
              ? 'unavailable'
              : 'http',
          envelope,
        );
      }
      return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
    } catch (error) {
      if (error instanceof ApiClientError) throw error;
      if (controller.signal.aborted && !signal?.aborted) throw new ApiClientError('timeout');
      throw new ApiClientError('network');
    } finally {
      globalThis.clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
    }
  }

  return {
    health: (signal?: AbortSignal) => request<{ status: string }>('/health', {}, signal),
    readiness: (signal?: AbortSignal) => request<Readiness>('/ready', {}, signal),
    conversations: (signal?: AbortSignal) =>
      request<Conversation[]>('/api/v1/conversations', {}, signal),
    createConversation: (title: string) =>
      request<Conversation>('/api/v1/conversations', {
        method: 'POST',
        body: JSON.stringify({ title }),
      }),
    messages: (id: string, signal?: AbortSignal) =>
      request<Message[]>(`/api/v1/conversations/${encodeURIComponent(id)}/messages`, {}, signal),
    deleteConversation: (id: string) =>
      request<void>(`/api/v1/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    chat: (question: string, conversationId?: string, signal?: AbortSignal, caseId?: string) =>
      request<ChatResponse>(
        '/api/v1/chat',
        {
          method: 'POST',
          body: JSON.stringify({
            question,
            conversation_id: conversationId,
            ...(caseId ? { case_id: caseId } : {}),
          }),
        },
        signal,
      ),
    createCase: (title: string, conversationId?: string) =>
      request<CaseRecord>('/api/v1/cases', {
        method: 'POST',
        body: JSON.stringify({
          title,
          ...(conversationId ? { conversation_id: conversationId } : {}),
        }),
      }),
    deleteCase: (caseId: string) =>
      request<void>(`/api/v1/cases/${encodeURIComponent(caseId)}`, { method: 'DELETE' }),
    listCaseDocuments: (caseId: string, signal?: AbortSignal) =>
      request<CaseDocumentRecord[]>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/documents`,
        {},
        signal,
      ),
    uploadCaseDocument: (caseId: string, file: File | Blob, filename?: string, signal?: AbortSignal) => {
      const formData = new FormData();
      if (filename) {
        formData.append('file', file, filename);
      } else {
        formData.append('file', file);
      }
      return request<DocumentUploadResponse>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/documents`,
        {
          method: 'POST',
          body: formData,
        },
        signal,
      );
    },
    getCaseDocumentAnalysis: (caseId: string, documentId: string, signal?: AbortSignal) =>
      request<DocumentAnalysisDetailResponse>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/documents/${encodeURIComponent(documentId)}/analysis`,
        {},
        signal,
      ),
    deleteCaseDocument: (caseId: string, documentId: string) =>
      request<void>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/documents/${encodeURIComponent(documentId)}`,
        { method: 'DELETE' },
      ),
    feedback: (messageId: string, value: FeedbackValue) =>
      request<void>(`/api/v1/messages/${encodeURIComponent(messageId)}/feedback`, {
        method: 'PUT',
        body: JSON.stringify({ value }),
      }),
  };
}

export const api = createApiClient();
