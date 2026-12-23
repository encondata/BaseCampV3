import { useId, useMemo, useState, type FormEvent } from 'react';

import ComboBox from '../ComboBox';
import TagInput from '../TagInput';
import { useAuth } from '../../auth/AuthContext';
import { apiFetch, type StatusValue } from '../../lib/api';
import {
  splitTrades, WORKER_BLACKLIST, type PartnerRef, type WorkerItem, type WorkerLevelDef,
} from '../../lib/workers';

export default function ProfileForm({ worker, levels, statuses, tradeSuggestions, onDone, onCancel }: {
  worker: WorkerItem;
  levels: WorkerLevelDef[];
  statuses: StatusValue[];
  /** trades already in use elsewhere, offered while typing in the Trade box */
  tradeSuggestions?: string[];
  onDone: () => void;
  onCancel: () => void;
}) {
  const [trades, setTrades] = useState(() => splitTrades(worker.trade));
  const [level, setLevel] = useState(worker.level ?? '');
  // Only staff may change a worker's supplying partner (403 staff_only_field):
  // anyone else reads it as plain text, and it is not sent.
  const { scope } = useAuth();
  const isGlobal = scope?.global === true;
  const [partnerId, setPartnerId] = useState(worker.partner?.id ?? '');
  const [partners, setPartners] = useState<PartnerRef[] | null>(null);
  const [status, setStatus] = useState(worker.status);
  const [note, setNote] = useState(worker.status_note ?? '');
  // '' = not set; No is a real answer, distinct from not set
  const [travel, setTravel] = useState(
    worker.will_travel == null ? '' : worker.will_travel ? 'yes' : 'no');
  const [region, setRegion] = useState(worker.travel_region ?? '');
  const [restrictions, setRestrictions] = useState(worker.travel_restrictions ?? '');
  const id = useId();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  // listWorkerStatuses() filters to is_active, so a worker sitting on a retired
  // status isn't in it — the select would render blank and read as "no status
  // set". The row already carries its label, so seed the option back from there.
  // Appended last: the server sorts by sort_order, and this is the exception.
  const options = useMemo<{ key: string; label: string }[]>(() => (
    statuses.some((s) => s.key === worker.status)
      ? statuses
      : [...statuses, { key: worker.status, label: worker.status_label }]
  ), [statuses, worker.status, worker.status_label]);

  const loadPartners = async () => {
    if (partners) return;
    const resp = await apiFetch('/partners');
    if (resp.ok) {
      const body = await resp.json() as { id: string; name: string; archived_at: string | null }[];
      setPartners(body.filter((p) => !p.archived_at));
    }
  };

  // a trade matching a suggestion case-insensitively saves in the suggestion's spelling
  const canonicalTrades = (tags: string[]) => {
    const spelling = new Map((tradeSuggestions ?? []).map((s) => [s.trim().toLowerCase(), s.trim()]));
    // a tag may itself hold commas (pasted text), so re-split before joining
    return splitTrades(tags.join(',')).map((t) => spelling.get(t.toLowerCase()) || t);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (status === WORKER_BLACKLIST && !note.trim()) {
      setError('Blacklisting requires a reason.');
      return;
    }
    setSaving(true);
    setError('');
    const resp = await apiFetch(`/workers/${worker.person_id}/profile`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        trade: canonicalTrades(trades).join(', ') || null,
        level: level || null,
        ...(isGlobal ? { partner_id: partnerId || null } : {}),
        status,
        status_note: note.trim() || null,
        will_travel: travel === '' ? null : travel === 'yes',
        travel_region: region.trim() || null,
        travel_restrictions: restrictions.trim() || null,
      }),
    });
    if (!resp.ok) {
      let code = 'unknown';
      try { code = (await resp.json())?.detail?.code ?? code; } catch { /* noop */ }
      setError(code === 'blacklist_requires_note'
        ? 'Blacklisting requires a reason.'
        : code === 'cannot_target_self'
          ? 'You cannot blacklist yourself.'
          : code === 'rank_too_low'
            ? 'Their rank is at or above yours.'
            : 'Could not save — try again.');
      setSaving(false);
      return;
    }
    onDone();
  };

  return (
    <form className="pf-form" onSubmit={submit}>
      <div><label>Trade / specialty</label>
        <TagInput value={trades} onChange={setTrades} suggestions={tradeSuggestions ?? []}
                  placeholder="Add a trade…" maxTags={Math.max(12, trades.length)} /></div>
      <div><label>Level</label>
        <ComboBox
          placeholder="Type to pick a level…"
          value={level}
          clearable
          onChange={setLevel}
          options={levels.map((l) => ({
            value: l.level, label: `${l.level} · ${l.title}`, sub: l.description,
          }))}
        /></div>
      {isGlobal ? (
        <div><label>Supplying partner (blank = direct hire)</label>
          <ComboBox
            placeholder="Type to search partners…"
            value={partnerId}
            clearable
            onChange={setPartnerId}
            onOpen={() => void loadPartners()}
            options={(partners ?? (worker.partner ? [worker.partner] : []))
              .map((p) => ({ value: p.id, label: p.name }))}
          /></div>
      ) : (
        <div><label>Supplying partner</label>
          <p className="pf-static">{worker.partner?.name ?? 'Direct hire'}</p></div>
      )}
      <div><label>Status</label>
        <select className="org-select" value={status}
                onChange={(e) => setStatus(e.target.value)}>
          {options.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select></div>
      {status === WORKER_BLACKLIST && (
        <div className="full">
          <label>Blacklist reason *</label>
          <input value={note} onChange={(e) => setNote(e.target.value)}
                 placeholder="Why is this worker blocked?" required />
          <p className="pf-error" style={{ marginTop: 6 }}>
            Saving disables their login and signs them out everywhere.
          </p>
        </div>
      )}
      {status !== WORKER_BLACKLIST && worker.status === WORKER_BLACKLIST && (
        <p className="set-note full" style={{ padding: 0, margin: 0 }}>
          Leaving blacklist re-enables their login account.
        </p>
      )}
      <div><label htmlFor={`${id}-travel`}>Will travel</label>
        <select id={`${id}-travel`} className="org-select" value={travel}
                onChange={(e) => setTravel(e.target.value)}>
          <option value="">Not set</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </select></div>
      <div><label htmlFor={`${id}-region`}>Travel region</label>
        <input id={`${id}-region`} value={region} onChange={(e) => setRegion(e.target.value)} /></div>
      <div className="full"><label htmlFor={`${id}-restrictions`}>Travel restrictions</label>
        <input id={`${id}-restrictions`} value={restrictions}
               onChange={(e) => setRestrictions(e.target.value)} /></div>
      <div className="pf-form-actions">
        <button className="btn-solid" type="submit" disabled={saving}>
          {saving ? 'Saving…' : 'Save profile'}
        </button>
        <button className="mini-btn" type="button" onClick={onCancel} disabled={saving}>
          Cancel
        </button>
        {error && <span className="pf-error">{error}</span>}
      </div>
    </form>
  );
}
