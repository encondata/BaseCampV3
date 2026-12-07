/** Deploy an environment: a git ref and Update (default) or Reset data
 *  (needs deploy:change and the typed environment name; it can restore a
 *  snapshot after the reset). DigitalOcean and LAN Blue/Green offer Update
 *  only, to the idle slot. Opened from the environment page and from the Dashboard. */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { useAuth } from '@portal/auth/AuthContext';
import ComboBox from '@portal/components/ComboBox';

import { Toggle } from '../../components/AppsMail';
import { useHostKeyTrust } from '../../components/useHostKeyTrust';
import { arrowNav } from '../../lib/arrowNav';
import { refProblem } from '../../lib/envRules';
import {
  deployErrorText, listSnapshots, startDeployment, type Deployment, type Environment, type Snapshot,
} from '../../lib/sirdarApi';

import {
  ESXI_GROW_NOTE, goesLive, hostLabel, idleSlot, onBluegreen, onDo, onVmHost, slotTitle, snapshotLabel,
} from './labels';

type Mode = 'update' | 'reset';
type Field = 'ref' | 'confirm' | 'snapshot' | 'form';
/** vmSnapshot: null for an environment that doesn't choose (SSH, or a VM never deployed).
 *  seedContent: the Update that turns Learning on, with Seed starter content ticked. */
type Attempt = {
  mode: Mode; ref: string; confirm: string; snapshotId: string; vmSnapshot: boolean | null; seedContent: boolean;
};
const SEED_HINT = 'Learning is new on this environment. Seeding loads Learning\'s sample documents and an "Everyone" rule '
  + 'that gives the sample training to everyone added to an initiative from now on. It also reloads the label '
  + "builder's stock fonts and templates, putting back any that were deleted.";
const VM_SNAPSHOT: ['on' | 'off', string][] = [['on', 'On'], ['off', 'Off']];
const MODES: [Mode, string, string][] = [
  ['update', 'Update', 'Keeps the data. Once the environment has been deployed, a database dump is taken first.'],
  ['reset', 'Reset data', "Deletes this environment's database and files, then starts it empty or from a snapshot. This can't be undone."],
];
const AFTER: ['empty' | 'snapshot', string][] = [['empty', 'Start empty'], ['snapshot', 'From a snapshot']];
const CODE_FIELD: Record<string, Field> = {
  ref_invalid: 'ref', ref_not_found: 'ref', confirm_name_mismatch: 'confirm',
  snapshot_not_found: 'snapshot', snapshot_not_ready: 'snapshot',
};

export default function DeployModal({ env, onStarted, onClose }: {
  env: Environment; onStarted: (dep: Deployment) => void; onClose: () => void;
}) {
  const { can } = useAuth();
  const canAdd = can('deploy', 'add');
  const canChange = can('deploy', 'change');
  const [ref, setRef] = useState(env.git_ref);
  const [mode, setMode] = useState<Mode>('update');
  const [confirm, setConfirm] = useState('');
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  // The starts-empty hint waits for the list: until then "none ready" isn't known.
  const [snapshotsLoaded, setSnapshotsLoaded] = useState(false);
  const [after, setAfter] = useState<'empty' | 'snapshot'>('empty');
  const [snapshotId, setSnapshotId] = useState('');
  // Both slots share the data VM: Update only, to the idle slot, and never a VM snapshot.
  const bluegreen = onBluegreen(env);
  const slotted = onDo(env) || bluegreen;
  // A deployed single-server VM environment snapshots its VM in step 0 unless turned off.
  const choosesVmSnapshot = onVmHost(env) && !bluegreen && env.current_sha !== null;
  const [vmSnapshot, setVmSnapshot] = useState<'on' | 'off'>('on');
  // Off by default: the seed's "Everyone" rule reaches every initiative add from then on.
  const [seedContent, setSeedContent] = useState(false);
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({});
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  busyRef.current = busy;
  const refInput = useRef<HTMLInputElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const hostKey = useHostKeyTrust<Attempt>({
    canTrust: canChange, trustLabel: 'Trust and deploy',
    onTrusted: (attempt) => { void run(attempt); }, onProblem: (message) => setErrors({ form: message }),
  });
  const hostKeyOpen = useRef(false);
  hostKeyOpen.current = hostKey.open;
  // The form is inert while the host-key modal is open (a layout effect, so inert is
  // lifted before HostKeyModal's cleanup hands focus back). @types/react 18 has no `inert` prop.
  const scrimRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { scrimRef.current?.toggleAttribute('inert', hostKey.open); }, [hostKey.open]);

  // After a failed start, focus goes back to the Git ref once nothing else holds it:
  // not while the host-key prompt is open (its cleanup refocuses its opener first,
  // and this effect runs after that cleanup), and not while a replay is starting.
  const refocus = useRef(false);
  useEffect(() => {
    if (refocus.current && !hostKey.open && !busy) { refocus.current = false; refInput.current?.focus(); }
  });

  // Snapshots are optional: without them Reset data offers "Start empty" only.
  useEffect(() => {
    let live = true;
    listSnapshots().then((r) => {
      if (live) { setSnapshots(r.snapshots.filter((x) => x.status === 'ready')); setSnapshotsLoaded(true); }
    })
      .catch(() => { /* no snapshot choice */ });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    refInput.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented && !busyRef.current && !hostKeyOpen.current) onCloseRef.current();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (opener && opener.isConnected) opener.focus();
    };
  }, []);

  const reset = mode === 'reset';
  const restoring = reset && after === 'snapshot';
  // The API refuses an Update of a retiring production (production_retiring).
  const retiring = env.type === 'production' && env.retiring;
  const ready = canAdd && !busy && !retiring && (!reset || (canChange && confirm === env.name))
    && (!restoring || !!snapshotId);
  // A first deploy restores the seed. On DigitalOcean and LAN Blue/Green that is the API's _do_ran /
  // lan_slots.ran rule: nothing live, no running commit, and no slot whose up step ran (its sha is set then);
  // the database is shared by both slots.
  const firstDeploy = env.current_sha === null
    && (!slotted || (env.active_slot === null && !(env.do?.slots ?? env.lan_slots ?? []).some((s) => s.sha)));
  const seeded = mode === 'update' && firstDeploy ? env.seed_snapshot : null;
  // The Update that turns Learning on may seed starter content (the API's _seed_requested): learn runs, no deploy
  // has started it yet, and no snapshot is restored.
  const offersSeed = mode === 'update' && env.apps.includes('learn') && !env.learning_locked_at && !seeded;

  // Replays exactly the attempt that hit the host-key prompt, whatever the form says now.
  const run = async (attempt: Attempt) => {
    if (busyRef.current) return;
    busyRef.current = true;
    refocus.current = false;
    setBusy(true);
    setErrors({});
    try {
      const vm = attempt.vmSnapshot === null ? {} : { take_vm_snapshot: attempt.vmSnapshot };
      onStarted(await startDeployment(env.name, attempt.mode === 'reset'
        ? { mode: attempt.mode, git_ref: attempt.ref, confirm_name: attempt.confirm,
            ...(attempt.snapshotId ? { snapshot_id: attempt.snapshotId } : {}), ...vm }
        : { mode: attempt.mode, git_ref: attempt.ref, ...(attempt.seedContent ? { seed_content: true } : {}), ...vm }));
    } catch (err) {
      refocus.current = true;
      if (!hostKey.handle(err, env.target, attempt)) {
        const code = (err as { code?: string }).code ?? '';
        // The chosen snapshot is gone or not ready: don't offer it again as chosen.
        if (CODE_FIELD[code] === 'snapshot') setSnapshotId('');
        setErrors({ [CODE_FIELD[code] ?? 'form']: deployErrorText(err, "Couldn't start the deployment.") });
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const submit = () => {
    if (busyRef.current) return;
    const problem = refProblem(ref);
    if (problem) { setErrors({ ref: problem }); return; }
    if (restoring && !snapshotId) { setErrors({ snapshot: 'Choose a snapshot.' }); return; }
    if (reset && confirm !== env.name) { setErrors({ confirm: `Type ${env.name} to confirm.` }); return; }
    void run({ mode, ref: ref.trim(), confirm, snapshotId: restoring ? snapshotId : '',
               vmSnapshot: choosesVmSnapshot ? vmSnapshot === 'on' : null, seedContent: offersSeed && seedContent });
  };

  return (
    <>
      <div className="modal-scrim" ref={scrimRef} onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose(); }}>
        <div className="modal-card reports-modal-card rgm-card sirdar-deploy-card" role="dialog" aria-modal="true"
             aria-labelledby="sirdar-deploy-title">
          <div className="modal-head">
            <div className="rgm-head-text">
              <div className="eyebrow">Deploy</div>
              <h3 id="sirdar-deploy-title">Deploy {env.name}</h3>
              <p className="page-hint">
                {bluegreen
                  ? `Prepares the data VM and the idle app VM on ${hostLabel(env)}, then runs in ${env.env_dir} on them. `
                  : onVmHost(env) && env.vm
                  ? `Prepares the VM ${env.vm.name} on ${hostLabel(env)}, then runs in ${env.env_dir} on it. `
                  : `Runs in ${env.env_dir} on the target. `}
                You can follow each step's log while it runs.
              </p>
            </div>
            <button type="button" className="modal-close" aria-label="Close" disabled={busy} onClick={onClose}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"
                   strokeLinecap="round"><path d="M5 5l14 14M19 5L5 19" /></svg>
            </button>
          </div>
          <div className="modal-body pf-form sirdar-deploy-form">
            <div>
              <label className="field-label" htmlFor="deploy-ref">Git ref</label>
              <input id="deploy-ref" ref={refInput} type="text" value={ref} maxLength={200} autoComplete="off"
                     spellCheck={false} aria-invalid={!!errors.ref} onChange={(e) => setRef(e.target.value)} />
              <p className="page-hint">A branch, tag or full commit SHA. The target resolves it to a commit before anything runs.</p>
              {errors.ref && <p className="form-error" role="alert">{errors.ref}</p>}
              {slotted && (() => {
                const target = idleSlot(env);
                if (!target) return null;
                const live = goesLive(env, target);
                return (
                  <>
                    <p className="page-hint">
                      {live ? `Deploys to ${slotTitle(target)} and goes live when its smoke test passes.`
                        : `Deploys to ${slotTitle(target)}. Traffic stays on ${slotTitle(env.active_slot)} until you activate ${slotTitle(target)}.`}
                    </p>
                    {env.slots.length > 1 && env.active_slot && (
                      <p className="page-hint">
                        Migrations must work with the code still live on {slotTitle(env.active_slot)}: add columns and tables
                        first, remove them in a later release.
                      </p>
                    )}
                  </>
                );
              })()}
            </div>
            {(!slotted || seeded) && (
              <div>
                {!slotted && (
                  <>
                    <span className="field-label" id="deploy-mode-label">Mode</span>
                    <div className="segmented" role="radiogroup" aria-labelledby="deploy-mode-label">
                      {MODES.map(([m, label]) => {
                        const locked = m === 'reset' && !canChange;
                        return (
                          <button key={m} type="button" role="radio" aria-checked={mode === m} aria-disabled={locked}
                                  className={mode === m ? 'on' : ''} tabIndex={mode === m ? 0 : -1} onKeyDown={arrowNav}
                                  onClick={() => { if (!locked) { setMode(m); setErrors({}); } }}>{label}</button>
                        );
                      })}
                    </div>
                    <p className="page-hint">{MODES.find(([m]) => m === mode)?.[2]}</p>
                    {!canChange && <p className="page-hint">Reset data needs permission to change deployments.</p>}
                  </>
                )}
                {seeded && (
                  <p className="page-hint">
                    This first deploy restores the snapshot <b>{seeded.name}</b>: its database, files and sign-in keys.
                  </p>
                )}
              </div>
            )}
            {offersSeed && (
              <div>
                <Toggle label="Seed starter content" checked={seedContent} onChange={setSeedContent} />
                <p className="page-hint">{SEED_HINT}</p>
              </div>
            )}
            {onVmHost(env) && !bluegreen && (
              <div>
                {choosesVmSnapshot ? (
                  <>
                    <span className="field-label" id="deploy-vmsnap-label">VM snapshot first</span>
                    <div className="segmented" role="radiogroup" aria-labelledby="deploy-vmsnap-label">
                      {VM_SNAPSHOT.map(([v, label]) => (
                        <button key={v} type="button" role="radio" aria-checked={vmSnapshot === v}
                                className={vmSnapshot === v ? 'on' : ''} tabIndex={vmSnapshot === v ? 0 : -1}
                                onKeyDown={arrowNav} onClick={() => setVmSnapshot(v)}>{label}</button>
                      ))}
                    </div>
                    <p className="page-hint">
                      Step 0 snapshots the whole VM before anything changes
                      {env.target_kind === 'esxi' && ` ${ESXI_GROW_NOTE}`}. Restore it from the Backups tab.
                    </p>
                  </>
                ) : (
                  <p className="page-hint">The first deploy builds the VM; there's nothing to snapshot yet.</p>
                )}
              </div>
            )}
            {reset && (
              <div>
                <span className="field-label" id="deploy-after-label">After the reset</span>
                <div className="segmented" role="radiogroup" aria-labelledby="deploy-after-label">
                  {AFTER.map(([a, label]) => {
                    const locked = a === 'snapshot' && snapshots.length === 0;
                    return (
                      <button key={a} type="button" role="radio" aria-checked={after === a} aria-disabled={locked}
                              className={after === a ? 'on' : ''} tabIndex={after === a ? 0 : -1} onKeyDown={arrowNav}
                              onClick={() => { if (!locked) { setAfter(a); setErrors({}); } }}>{label}</button>
                    );
                  })}
                </div>
                {after === 'snapshot' && (
                  <>
                    <label className="field-label sirdar-sub-label" htmlFor="deploy-snapshot">Snapshot</label>
                    <ComboBox inputId="deploy-snapshot" ariaLabel="Snapshot" portal value={snapshotId}
                              placeholder="Choose a snapshot…"
                              options={snapshots.map((x) => ({ value: x.id, label: snapshotLabel(x) }))}
                              onChange={(v) => { setSnapshotId(v); setErrors({}); }} />
                    <p className="page-hint">
                      Its users sign in with their own passwords and 2FA: the snapshot's keys replace this
                      environment's. Everyone signed in here now is signed out.
                    </p>
                  </>
                )}
                {snapshotsLoaded && snapshots.length === 0 && <p className="page-hint">No snapshot is ready, so it starts empty.</p>}
                {errors.snapshot && <p className="form-error" role="alert">{errors.snapshot}</p>}
              </div>
            )}
            {reset && (
              <div>
                <label className="field-label" htmlFor="deploy-confirm">Type {env.name} to confirm</label>
                <input id="deploy-confirm" type="text" value={confirm} maxLength={64} autoComplete="off"
                       spellCheck={false} aria-invalid={!!errors.confirm} onChange={(e) => setConfirm(e.target.value)} />
                {errors.confirm && <p className="form-error" role="alert">{errors.confirm}</p>}
              </div>
            )}
            {retiring && <p className="form-error">Retiring production can't be deployed; un-retire it first in Settings.</p>}
            {!canAdd && <p className="page-hint">You can view deployments but not start them.</p>}
            {errors.form && <p className="form-error" role="alert">{errors.form}</p>}
          </div>
          <div className="modal-foot">
            <button type="button" className="btn-ghost" disabled={busy} onClick={onClose}>Cancel</button>
            <button type="button" className="btn-solid" disabled={!ready} onClick={submit}>
              {busy ? 'Starting…' : restoring ? 'Reset and restore' : reset ? 'Reset and deploy' : 'Deploy'}
            </button>
          </div>
        </div>
      </div>
      {hostKey.modal}
    </>
  );
}
