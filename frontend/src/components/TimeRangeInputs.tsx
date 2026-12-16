import { inputClass } from '../lib/ui';

/** Validate local datetime-local values and convert them into ISO UTC query parameters. */
export function buildTimeRangeParams(
  startTime: string,
  endTime: string,
): Record<string, string> {
  const params: Record<string, string> = {};
  const startDate = startTime ? new Date(startTime) : null;
  const endDate = endTime ? new Date(endTime) : null;

  if (startDate && Number.isNaN(startDate.getTime())) {
    throw new Error('Enter a valid start date and time.');
  }
  if (endDate && Number.isNaN(endDate.getTime())) {
    throw new Error('Enter a valid end date and time.');
  }
  if (startDate && endDate && startDate > endDate) {
    throw new Error('Start date & time must be earlier than or equal to end date & time.');
  }

  if (startDate) params.start_utc = startDate.toISOString();
  if (endDate) params.end_utc = endDate.toISOString();
  return params;
}

/** Format an active local datetime-local range for display badges. */
export function formatLocalRangeLabel(startTime: string, endTime: string): string {
  const fmt = (val: string) => val.replace('T', ' ');
  if (startTime && endTime) return `${fmt(startTime)} → ${fmt(endTime)}`;
  if (startTime) return `From ${fmt(startTime)}`;
  if (endTime) return `Up to ${fmt(endTime)}`;
  return '';
}

export function TimeRangeInputs({
  startTime,
  endTime,
  onStartChange,
  onEndChange,
}: {
  startTime: string;
  endTime: string;
  onStartChange: (value: string) => void;
  onEndChange: (value: string) => void;
}) {
  return (
    <>
      <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
        From (date &amp; time)
        <input
          className={`${inputClass} mt-1 font-mono [color-scheme:light] dark:[color-scheme:dark]`}
          type="datetime-local"
          step={1}
          value={startTime}
          onChange={(e) => onStartChange(e.target.value)}
        />
      </label>
      <label className="text-xs font-medium text-slate-600 dark:text-slate-300">
        To (date &amp; time)
        <input
          className={`${inputClass} mt-1 font-mono [color-scheme:light] dark:[color-scheme:dark]`}
          type="datetime-local"
          step={1}
          value={endTime}
          onChange={(e) => onEndChange(e.target.value)}
        />
      </label>
    </>
  );
}
