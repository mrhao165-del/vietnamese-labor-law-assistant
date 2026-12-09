import { useCallback, useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { api, SLOW_REQUEST_WARNING_MS } from './api/client';
import { ApiClientError } from './api/errors';
import { resolveRequestMode } from './api/modeLabels';
import type {
  CaseDocumentRecord,
  CaseSummary,
  Citation,
  Conversation,
  DocumentAnalysisDetailResponse,
  Message,
  RequestMode,
  ToolTrace,
  Verification,
} from './api/types';
import { ChatView } from './components/ChatView';
import { EmptyState } from './components/EmptyState';
import { EvidencePanel } from './components/EvidencePanel';
import { MessageInput } from './components/MessageInput';
import { MobileEvidenceSheet } from './components/MobileEvidenceSheet';
import { Sidebar } from './components/Sidebar';
import { TopBar } from './components/TopBar';

export default function App() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [currentId, setCurrentId] = useState<string | null>(null);
  const [activeCaseId, setActiveCaseId] = useState<string | null>(null);
  const [caseDocuments, setCaseDocuments] = useState<CaseDocumentRecord[]>([]);
  const [selectedDocAnalysis, setSelectedDocAnalysis] =
    useState<DocumentAnalysisDetailResponse | null>(null);
  const [uploadingDocument, setUploadingDocument] = useState(false);
  const [deletingCase, setDeletingCase] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [selected, setSelected] = useState<Message | null>(null);
  const [thinking, setThinking] = useState(false);
  const [slowNotice, setSlowNotice] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [ready, setReady] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  const loadConversations = useCallback(async () => {
    try {
      setConversations(await api.conversations());
    } catch {
      setError('Không thể tải lịch sử hội thoại.');
    }
  }, []);

  const loadMessages = useCallback(async (id: string) => {
    try {
      const next = await api.messages(id);
      setMessages(next);
      const lastAssistant =
        [...next].reverse().find((item) => item.role === 'assistant') ?? null;
      setSelected(lastAssistant);
      const linkedCase =
        [...next].reverse().find((item) => Boolean(item.metadata.case_id))?.metadata.case_id ?? null;
      setActiveCaseId(linkedCase);
      setSelectedDocAnalysis(null);
      if (linkedCase) {
        try {
          setCaseDocuments(await api.listCaseDocuments(linkedCase));
        } catch {
          setCaseDocuments([]);
        }
      } else {
        setCaseDocuments([]);
      }
    } catch {
      setError('Không thể tải tin nhắn.');
    }
  }, []);

  useEffect(() => {
    void loadConversations();
    api
      .readiness()
      .then((item) => setReady(item.ready))
      .catch(() => setReady(false));
  }, [loadConversations]);

  useEffect(() => {
    if (currentId) {
      void loadMessages(currentId);
      return;
    }
    setMessages([]);
    setSelected(null);
    setActiveCaseId(null);
    setCaseDocuments([]);
    setSelectedDocAnalysis(null);
  }, [currentId, loadMessages]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, thinking]);

  const send = useCallback(
    async (question: string) => {
      if (thinking) {
        return;
      }

      setThinking(true);
      setSlowNotice(false);
      setError(null);
      const slowTimer = globalThis.setTimeout(
        () => setSlowNotice(true),
        SLOW_REQUEST_WARNING_MS,
      );
      try {
        const result = await api.chat(
          question,
          currentId ?? undefined,
          undefined,
          activeCaseId ?? undefined,
        );
        if (result.case_id) {
          setActiveCaseId(result.case_id);
        }
        setCurrentId(result.conversation_id);
        await loadMessages(result.conversation_id);
        await loadConversations();
      } catch (caught) {
        setError(caught instanceof ApiClientError ? caught.message : 'Không thể gửi câu hỏi.');
      } finally {
        globalThis.clearTimeout(slowTimer);
        setSlowNotice(false);
        setThinking(false);
      }
    },
    [activeCaseId, currentId, loadConversations, loadMessages, thinking],
  );

  const loadDocumentAnalysis = useCallback(
    async (docId: string, overrideCaseId?: string) => {
      const targetCaseId = overrideCaseId ?? activeCaseId;
      if (!targetCaseId) return;
      try {
        setError(null);
        const detail = await api.getCaseDocumentAnalysis(targetCaseId, docId);
        setSelectedDocAnalysis(detail);
      } catch (caught) {
        setError(
          caught instanceof ApiClientError
            ? caught.message
            : 'Không thể tải phân tích nguồn tài liệu.',
        );
      }
    },
    [activeCaseId],
  );

  const uploadCaseFile = useCallback(
    async (file: File) => {
      setUploadingDocument(true);
      setError(null);
      try {
        let targetCaseId = activeCaseId;
        if (!targetCaseId) {
          const title = `Hồ sơ ${file.name}`.slice(0, 120);
          const created = await api.createCase(title, currentId ?? undefined);
          targetCaseId = created.id;
          setActiveCaseId(targetCaseId);
        }
        const uploaded = await api.uploadCaseDocument(targetCaseId, file, file.name);
        setCaseDocuments(await api.listCaseDocuments(targetCaseId));
        setEvidenceOpen(true);
        await loadDocumentAnalysis(uploaded.document.id, targetCaseId);
      } catch (caught) {
        setError(
          caught instanceof ApiClientError ? caught.message : 'Không thể tải tài liệu lên.',
        );
      } finally {
        setUploadingDocument(false);
      }
    },
    [activeCaseId, currentId, loadDocumentAnalysis],
  );

  const removeCaseDocument = useCallback(
    async (docId: string) => {
      if (!activeCaseId) return;
      setError(null);
      try {
        await api.deleteCaseDocument(activeCaseId, docId);
        setCaseDocuments((prev) => prev.filter((item) => item.id !== docId));
        setSelectedDocAnalysis((prev) => (prev?.document.id === docId ? null : prev));
      } catch (caught) {
        setError(caught instanceof ApiClientError ? caught.message : 'Không thể xóa tài liệu.');
      }
    },
    [activeCaseId],
  );

  const removeCase = useCallback(async () => {
    if (!activeCaseId) return;
    setDeletingCase(true);
    setError(null);
    try {
      await api.deleteCase(activeCaseId);
      setActiveCaseId(null);
      setCaseDocuments([]);
      setSelectedDocAnalysis(null);
    } catch (caught) {
      setError(caught instanceof ApiClientError ? caught.message : 'Không thể xóa hồ sơ vụ việc.');
    } finally {
      setDeletingCase(false);
    }
  }, [activeCaseId]);

  const feedback = useCallback(async (messageId: string, value: 'up' | 'down') => {
    try {
      await api.feedback(messageId, value);
      setMessages((items) =>
        items.map((item) => (item.id === messageId ? { ...item, feedback: value } : item)),
      );
    } catch {
      setError('Không thể lưu phản hồi.');
    }
  }, []);

  const deleteConversation = useCallback(
    async (id: string) => {
      try {
        await api.deleteConversation(id);
        if (id === currentId) {
          setCurrentId(null);
        }
        await loadConversations();
      } catch {
        setError('Không thể xóa cuộc trò chuyện.');
      }
    },
    [currentId, loadConversations],
  );

  const startNewConversation = useCallback(() => {
    setCurrentId(null);
    setError(null);
  }, []);

  const selectConversation = useCallback((id: string) => {
    setCurrentId(id);
    setSidebarOpen(false);
  }, []);

  const citations: Citation[] = selected?.metadata.citations ?? [];
  const trace: ToolTrace[] = selected?.metadata.tool_trace ?? [];
  const verification: Verification | null = selected?.metadata.verification ?? null;
  const caseSummary: CaseSummary | null = selected?.metadata.case_summary ?? null;
  const requestMode: RequestMode | null = resolveRequestMode(selected?.metadata);

  return (
    <div className="flex h-full overflow-hidden bg-background">
      <div className="hidden lg:block">
        <Sidebar
          conversations={conversations}
          currentId={currentId}
          loading={false}
          onNewChat={startNewConversation}
          onSelect={selectConversation}
          onDelete={deleteConversation}
        />
      </div>

      {sidebarOpen && (
        <div className="lg:hidden fixed inset-0 z-50">
          <button
            type="button"
            className="absolute inset-0 bg-black/40"
            onClick={() => setSidebarOpen(false)}
            aria-label="Đóng menu"
          />
          <div className="absolute inset-y-0 left-0">
            <Sidebar
              conversations={conversations}
              currentId={currentId}
              loading={false}
              onNewChat={() => {
                startNewConversation();
                setSidebarOpen(false);
              }}
              onSelect={selectConversation}
              onDelete={deleteConversation}
            />
            <button
              type="button"
              className="absolute top-3 right-3"
              onClick={() => setSidebarOpen(false)}
              aria-label="Đóng"
            >
              <X />
            </button>
          </div>
        </div>
      )}

      <main className="flex-1 min-w-0 flex flex-col">
        <TopBar
          onMenuClick={() => setSidebarOpen(true)}
          onEvidenceClick={() => setEvidenceOpen(true)}
          hasCitations={citations.length > 0 || caseSummary !== null || caseDocuments.length > 0}
          ready={ready}
          activeMode={requestMode}
        />

        {slowNotice && thinking && (
          <p
            role="status"
            className="mx-3 mt-2 rounded bg-sky-50 border border-sky-200 p-2 text-sm text-sky-800"
          >
            Hệ thống đang xử lý trên CPU (có thể mất tối đa vài phút đối với bước kiểm chứng);
            vui lòng tiếp tục chờ phản hồi an toàn.
          </p>
        )}

        {error && (
          <p
            role="alert"
            className="m-3 rounded bg-error-container p-2 text-sm text-on-error-container"
          >
            {error}
          </p>
        )}

        <div className="flex flex-1 min-h-0">
          <div className="flex-1 flex flex-col min-w-0">
            {messages.length ? (
              <ChatView
                messages={messages}
                isThinking={thinking}
                onFeedback={feedback}
                onViewCitation={(message) => {
                  setSelected(message);
                  setEvidenceOpen(true);
                }}
                endRef={endRef}
              />
            ) : (
              <EmptyState onSuggestion={send} isThinking={thinking} />
            )}
            <MessageInput onSend={send} disabled={thinking || ready === false} />
          </div>

          <div className="hidden xl:flex">
            <EvidencePanel
              citations={citations}
              toolTrace={trace}
              verification={verification}
              hasConversation={messages.length > 0}
              caseSummary={caseSummary}
              requestMode={requestMode}
              caseId={activeCaseId}
              caseDocuments={caseDocuments}
              selectedDocumentAnalysis={selectedDocAnalysis}
              uploadingDocument={uploadingDocument}
              deletingCase={deletingCase}
              onUploadDocument={(file) => void uploadCaseFile(file)}
              onSelectDocumentAnalysis={(docId) => void loadDocumentAnalysis(docId)}
              onDeleteDocument={(docId) => void removeCaseDocument(docId)}
              onDeleteCase={() => void removeCase()}
            />
          </div>
        </div>
      </main>

      <MobileEvidenceSheet
        open={evidenceOpen}
        onClose={() => setEvidenceOpen(false)}
        citations={citations}
        toolTrace={trace}
        verification={verification}
        caseSummary={caseSummary}
        requestMode={requestMode}
        caseId={activeCaseId}
        caseDocuments={caseDocuments}
        selectedDocumentAnalysis={selectedDocAnalysis}
        uploadingDocument={uploadingDocument}
        deletingCase={deletingCase}
        onUploadDocument={(file) => void uploadCaseFile(file)}
        onSelectDocumentAnalysis={(docId) => void loadDocumentAnalysis(docId)}
        onDeleteDocument={(docId) => void removeCaseDocument(docId)}
        onDeleteCase={() => void removeCase()}
      />
    </div>
  );
}
