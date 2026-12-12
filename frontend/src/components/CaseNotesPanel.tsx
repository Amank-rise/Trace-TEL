import { useEffect, useState, type FormEvent } from 'react';
import { Bookmark, RefreshCw, StickyNote, Trash2 } from 'lucide-react';
import { apiClient, errorMessage, type AnalystNoteRecord } from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  primaryButton,
  subCardClass,
} from '../lib/ui';

export function CaseNotesPanel({
  caseId,
  canEdit,
  onJumpToEntity,
}: {
  caseId: string;
  canEdit: boolean;
  onJumpToEntity: (entityValue: string) => void;
}) {
  const [notes, setNotes] = useState<AnalystNoteRecord[]>([]);
  const [entityType, setEntityType] = useState('SUBSCRIBER');
  const [entityValue, setEntityValue] = useState('');
  const [noteText, setNoteText] = useState('');
  const [bookmarked, setBookmarked] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function reload() {
    setError('');
    try {
      const { data } = await apiClient.get<AnalystNoteRecord[]>(`/cases/${caseId}/notes`);
      setNotes(data);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  useEffect(() => {
    void reload();
  }, [caseId]);

  async function addNote(event: FormEvent) {
    event.preventDefault();
    if (!noteText.trim()) return;
    setBusy(true);
    setError('');
    try {
      await apiClient.post(`/cases/${caseId}/notes`, {
        entity_type: entityValue.trim() ? entityType : null,
        entity_value: entityValue.trim() || null,
        note_text: noteText.trim(),
        is_bookmarked: bookmarked,
      });
      setEntityValue('');
      setNoteText('');
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function toggleBookmark(note: AnalystNoteRecord) {
    setError('');
    try {
      await apiClient.patch(`/cases/${caseId}/notes/${note.note_id}`, {
        is_bookmarked: !note.is_bookmarked,
      });
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function removeNote(noteId: string) {
    setError('');
    try {
      await apiClient.delete(`/cases/${caseId}/notes/${noteId}`);
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <div className="tt-enter space-y-5">
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}

      {canEdit && (
        <form onSubmit={addNote} className={`${cardClass} space-y-3`}>
          <div className="flex items-center gap-2 font-semibold">
            <StickyNote className="h-4 w-4 text-sky-500" />
            <h2>Add investigator note or entity bookmark</h2>
          </div>
          <div className="grid gap-3 md:grid-cols-[180px_1fr_auto]">
            <select
              className={inputClass}
              value={entityType}
              onChange={(e) => setEntityType(e.target.value)}
            >
              <option value="SUBSCRIBER">Subscriber</option>
              <option value="IMEI">IMEI</option>
              <option value="CELL">Cell ID</option>
              <option value="IP">IP Address</option>
              <option value="CASE">General Case</option>
            </select>
            <input
              className={`${inputClass} font-mono`}
              value={entityValue}
              onChange={(e) => setEntityValue(e.target.value)}
              placeholder="Optional entity identifier (e.g. +919876543210 or Cell_104)"
            />
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="accent-sky-600"
                checked={bookmarked}
                onChange={(e) => setBookmarked(e.target.checked)}
              />
              Bookmark entity
            </label>
          </div>
          <textarea
            className={inputClass}
            rows={3}
            required
            value={noteText}
            onChange={(e) => setNoteText(e.target.value)}
            placeholder="Record analytical observation, verification status, or next investigative step…"
          />
          <button className={primaryButton} disabled={busy}>
            {busy ? 'Saving…' : 'Save note'}
          </button>
        </form>
      )}

      <div className={cardClass}>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-semibold">Case notes & bookmarks ({notes.length})</h2>
          <button className={compactSecondaryButton} onClick={() => void reload()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>
        {notes.length === 0 ? (
          <p className="text-sm text-slate-500">No notes or bookmarks recorded yet.</p>
        ) : (
          <div className="space-y-3">
            {notes.map((note) => (
              <article key={note.note_id} className={subCardClass}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    {note.is_bookmarked && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 font-semibold text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                        <Bookmark className="h-3 w-3" /> Bookmarked
                      </span>
                    )}
                    {note.entity_value && (
                      <span className="rounded-md bg-slate-200/70 px-2 py-0.5 font-mono dark:bg-slate-800">
                        {note.entity_type}: {note.entity_value}
                      </span>
                    )}
                    <span className="text-slate-500">
                      by {note.author_username || note.author_id} · {new Date(note.created_at).toLocaleString()}
                    </span>
                  </div>
                  <div className="flex gap-2">
                    {note.entity_value && note.entity_type === 'SUBSCRIBER' && (
                      <button
                        type="button"
                        className={compactSecondaryButton}
                        onClick={() => onJumpToEntity(note.entity_value!)}
                      >
                        Inspect in Analytics
                      </button>
                    )}
                    {canEdit && (
                      <>
                        <button
                          type="button"
                          className={compactSecondaryButton}
                          onClick={() => void toggleBookmark(note)}
                        >
                          {note.is_bookmarked ? 'Unbookmark' : 'Bookmark'}
                        </button>
                        <button
                          type="button"
                          className={compactSecondaryButton}
                          aria-label="Delete note"
                          onClick={() => void removeNote(note.note_id)}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                        </button>
                      </>
                    )}
                  </div>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm">{note.note_text}</p>
              </article>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
