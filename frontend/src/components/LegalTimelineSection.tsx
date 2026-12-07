import {
  assertionModeLabel,
  datePrecisionInfo,
  eventTypeLabel,
  eventVerificationInfo,
  temporalConflictKindLabel,
} from '../api/modeLabels';
import type { TemporalConflictSummary, TimelineEventSummary } from '../api/types';

export function LegalTimelineSection({
  timelineEvents,
  temporalConflicts,
}: {
  timelineEvents: TimelineEventSummary[];
  temporalConflicts: TemporalConflictSummary[];
}) {
  if (!timelineEvents.length && !temporalConflicts.length) {
    return null;
  }

  return (
    <section aria-label="Dòng thời gian vụ việc">
      <h3 className="font-semibold mb-1.5">Dòng thời gian vụ việc (Legal Timeline)</h3>

      {temporalConflicts.length > 0 && (
        <div
          role="alert"
          className="mb-2 rounded border border-rose-300 bg-rose-50 p-2 text-xs text-rose-900 space-y-1.5"
        >
          <div className="font-semibold">
            Cảnh báo xung đột thời gian (hệ thống không tự động ghi đè)
          </div>
          <ul className="space-y-1">
            {temporalConflicts.map((conflict) => (
              <li key={conflict.conflict_group_id}>
                <div className="font-medium">
                  {conflict.conflict_group_id} · {temporalConflictKindLabel(conflict.conflict_kind)}
                </div>
                <div>{conflict.reason_vi}</div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {timelineEvents.length > 0 && (
        <ol className="space-y-1.5">
          {timelineEvents.map((ev) => {
            const precisionBadge = datePrecisionInfo(ev.date_precision);
            const verificationBadge = eventVerificationInfo(ev.verification_status);
            const showRaw = Boolean(ev.raw_expression && ev.raw_expression !== ev.date_value);
            return (
              <li
                key={ev.event_id}
                className="rounded border border-outline-variant p-2 space-y-1"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="font-medium">{eventTypeLabel(ev.event_type)}</span>
                  <span
                    className={`inline-block rounded border px-2 py-0.5 text-xs font-medium ${precisionBadge.toneClass}`}
                  >
                    {precisionBadge.label}
                  </span>
                </div>
                <div>
                  <span>{ev.date_value}</span>
                  {showRaw && (
                    <span className="text-xs text-on-surface-variant">
                      {' '}
                      (nguyên văn: {ev.raw_expression})
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1.5 flex-wrap text-xs">
                  <span
                    className={`inline-block rounded border px-1.5 py-0.5 ${verificationBadge.toneClass}`}
                  >
                    {verificationBadge.label}
                  </span>
                  <span className="text-on-surface-variant">
                    {assertionModeLabel(ev.assertion_mode)} ·{' '}
                    {ev.calculator_eligible
                      ? 'Đủ điều kiện tính toán'
                      : 'Chưa đủ điều kiện tính toán'}
                  </span>
                  {ev.conflict_group_id && (
                    <span className="rounded border border-rose-300 bg-rose-50 px-1.5 py-0.5 text-rose-800">
                      {ev.conflict_group_id}
                    </span>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
