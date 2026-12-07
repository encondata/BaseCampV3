/** Settings tab: edit the environment record — its apps, mail and kiosk signing digests included. Changes reach the target on the next deploy. Optional secrets are write-only. */
import { useEffect, useState } from 'react';

import { useAuth } from '@portal/auth/AuthContext';
import ComboBox from '@portal/components/ComboBox';
import DataTable from '@portal/components/DataTable';

import { AppToggles, DigestsField, MailFields } from '../../components/AppsMail';
import FcmKeyField from '../../components/FcmKeyField';
import SecretField, { type SecretAction } from '../../components/SecretField';
import {
  appsOn, appsProblem, formOfEnv, mailBody, mailProblem, parseDigests, type AppsMailForm,
} from '../../lib/appRules';
import { ipv4Problem, portProblem, refProblem } from '../../lib/envRules';
import { FCM_KEY, FCM_REFUSED } from '../../lib/fcmKey';
import {
  INTEGRATION_LABEL, deployErrorText, errorDetail, getEnvironmentDefaults, proxyIpField, updateEnvironment,
  type DeployTarget, type Deployment, type Environment, type EnvironmentPatch, type VmDefaults,
} from '../../lib/sirdarApi';

import DeleteEnvironmentModal from './DeleteEnvironmentModal';
import DoSettingsSection from './DoSettingsSection';
import EnvFileModal from './EnvFileModal';
import FirstAdminCard from './FirstAdminCard';
import {
  deploymentRunning, gbOf, hostLabel, mbOf, onBluegreen, onDo, onVmHost, sshTargets, targetLabel, vmRef, vmStage,
} from './labels';

/** The bare name (home) follows the portal's address and port: never edited on its own. */
const editable = (env: Environment) => env.services.filter((s) => s.service !== 'home');
const SMTP_PORT = 587;   // apps.DEFAULT_SMTP_PORT

const SECRET_LABELS: Record<string, string> = {
  SS_ANTHROPIC_API_KEY: 'Anthropic API key', SS_DB_TESTING_PASSWORD: 'Database testing password',
  SS_SMTP_PASSWORD: 'SMTP password', [FCM_KEY]: 'Firebase push key',
};
const FCM_HINT = "The Firebase service-account JSON. Turns on push notifications to admins' phones.";
const BUCKET_RE = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/;
const SECRET_RE = /^[A-Za-z0-9._~+/=:@%^*!?,;-]{1,1024}$/;
/** API error code → field key. Secret errors use `secret:<KEY>` from the error's `key`. */
const CODE_FIELD: Record<string, string> = {
  ref_invalid: 'ref', target_invalid: 'target', target_not_configured: 'target', base_domain_invalid: 'domain',
  proxy_ip_invalid: 'proxy', bind_ip_invalid: 'bind', keep_dumps_invalid: 'keep', bucket_invalid: 'bucket',
  log_level_invalid: 'level', port_invalid: 'services', host_ip_invalid: 'services', ports_conflict: 'services',
  service_unknown: 'services', host_ip_managed: 'services', target_kind_locked: 'target',
  vm_cores_invalid: 'machine', vm_memory_invalid: 'machine', vm_disk_invalid: 'machine', vm_disk_shrink: 'machine',
  vm_keep_snapshots_invalid: 'machine',
  apps_invalid: 'apps', mailpit_required: 'apps', learn_needs_wiki: 'apps', learning_locked: 'apps', mail_invalid: 'mail',
  smtp_host_invalid: 'mail', smtp_port_invalid: 'mail', smtp_username_invalid: 'mail', smtp_from_invalid: 'mail',
  smtp_password_invalid: 'mail', smtp_required_for_first_admin: 'mail', signing_digest_invalid: 'digests',
  smtp_password_without_smtp: 'secret:SS_SMTP_PASSWORD',
};

type Svc = { host_ip: string; port: string };
function fromEnv(env: Environment) {
  return {
    ref: env.git_ref, target: env.target, domain: env.base_domain, proxy: env.proxy_ip, bind: env.bind_ip,
    keep: String(env.keep_dumps), bucket: env.spaces_bucket, level: env.log_level,
    services: Object.fromEntries(editable(env).map((s) => [s.service, { host_ip: s.host_ip, port: String(s.port) }])) as Record<string, Svc>,
    cores: String(env.vm?.cores ?? ''), memory: env.vm ? gbOf(env.vm.memory_mb) : '',
    disk: String(env.vm?.disk_gb ?? ''), keepVm: String(env.vm?.keep_snapshots ?? ''),
    ...formOfEnv(env.apps, env.mail, env.kiosk_signing_digests, SMTP_PORT),
  };
}
type Form = ReturnType<typeof fromEnv>;

function TextField({ id, label, value, error, hint, disabled, onChange }: {
  id: string; label: string; value: string; error?: string; hint?: string; disabled: boolean;
  onChange: (v: string) => void;
}) {
  return (
    <div>
      <label className="field-label" htmlFor={id}>{label}</label>
      <input id={id} type="text" value={value} autoComplete="off" spellCheck={false} disabled={disabled}
             aria-invalid={!!error} onChange={(e) => onChange(e.target.value)} />
      {hint && <p className="page-hint">{hint}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  );
}

export default function EnvSettings({ env, targets, onSaved, onDeleteStarted }: {
  env: Environment; targets: DeployTarget[]; onSaved: (env: Environment) => void;
  /** Given: offer Delete environment, and hand its teardown deployment back. */
  onDeleteStarted?: (dep: Deployment) => void;
}) {
  const { can } = useAuth();
  const locked = !can('deploy', 'change');
  const deploying = deploymentRunning(env);
  const [deleting, setDeleting] = useState(false);
  const [envFileOpen, setEnvFileOpen] = useState(false);
  const off = locked || deploying;
  const onVm = onVmHost(env);
  // DigitalOcean: its target, names, proxy and bucket belong to what Sirdar built (the API's do_field_locked).
  const cloud = onDo(env);
  // LAN Blue/Green: three VMs (env.machines), no single env.vm; their sizes can't change yet.
  const bluegreen = onBluegreen(env);
  const vmNames = env.machines.map((m) => m.name);
  // A VM's or the droplets' service addresses are set by step 0 (the API's host_ip_managed).
  const managedAddr = onVm || cloud;
  const esxi = env.target_kind === 'esxi';
  // A deploy has started Learning: Learning and the wiki stay on (the API's learning_locked).
  const learnLocked = !!env.learning_locked_at;
  // The API's teardown needs both.
  const mayDelete = can('deploy', 'add') && can('deploy', 'change');
  const [form, setForm] = useState<Form>(() => fromEnv(env));
  const [secretAction, setSecretAction] = useState<Record<string, SecretAction>>({});
  const [secretValue, setSecretValue] = useState<Record<string, string>>({});
  const [levels, setLevels] = useState<string[]>([env.log_level]);
  const [optional, setOptional] = useState<string[]>(Object.keys(SECRET_LABELS));
  // The API's Machine limits; until they load, only the shape is checked here (the API checks the range).
  const [vmLimits, setVmLimits] = useState<VmDefaults['limits'] | null>(null);
  const [passwordMin, setPasswordMin] = useState<number | undefined>(undefined);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState('');
  const [saving, setSaving] = useState(false);

  // Another environment, or this form's own successful save, resets the form. A
  // reload (the page polls while a deploy runs, and deploys bump updated_at) never
  // does: it would wipe unsaved edits and typed secrets.
  const reset = (from: Environment) => { setForm(fromEnv(from)); setSecretAction({}); setSecretValue({}); };
  useEffect(() => { reset(env); }, [env.name]);  // eslint-disable-line react-hooks/exhaustive-deps
  // A deploy locked Learning while the form was open (the page polls): Learning
  // and the wiki turn back on in the form too, so Save isn't stuck on the lock;
  // other unsaved edits stay.
  useEffect(() => {
    if (learnLocked) setForm((f) => (f.apps.learn && f.apps.wiki ? f : { ...f, apps: { ...f.apps, learn: true, wiki: true } }));
  }, [learnLocked]);
  useEffect(() => {
    getEnvironmentDefaults().then((d) => { setLevels(d.log_levels); setOptional(d.optional_secrets); setVmLimits(d.vm?.limits ?? null); setPasswordMin(d.first_admin?.password_min_length); }).catch(() => { /* only the current level is offered */ });
  }, []);

  const set = <K extends keyof Form>(key: K, value: Form[K]) => { setForm((f) => ({ ...f, [key]: value })); setNotice(''); };
  const setSvc = (service: string, key: keyof Svc, value: string) => {
    setForm((f) => ({ ...f, services: { ...f.services, [service]: { ...f.services[service], [key]: value } } }));
    setNotice('');
  };
  const setAppsMail = (patch: Partial<AppsMailForm>) => { setForm((f) => ({ ...f, ...patch })); setNotice(''); };
  // The SMTP password only means something while the form sends mail through SMTP
  // (Mailpit to SMTP sets it in the same save).
  const secretKeys = Object.keys(env.secrets_set)
    .filter((k) => k !== 'SS_SMTP_PASSWORD' || form.mailMode === 'smtp');
  // Saving Mailpit drops a stored SMTP password.
  const smtpPasswordToMailpit = env.mail?.mode === 'smtp' && form.mailMode === 'mailpit'
    && (!!env.secrets_set.SS_SMTP_PASSWORD || !!env.mail.password_set);
  // The API drops the saved SMTP password when the host (any case) or user changes without a new one.
  const smtpPasswordDropped = form.mailMode === 'smtp' && env.mail?.mode === 'smtp' && !!env.secrets_set.SS_SMTP_PASSWORD
    && (form.smtpHost.trim().toLowerCase() !== (env.mail.host ?? '').toLowerCase()
        || form.smtpUsername !== (env.mail.username ?? ''))
    && secretAction.SS_SMTP_PASSWORD !== 'clear'
    && !(secretAction.SS_SMTP_PASSWORD === 'set' && secretValue.SS_SMTP_PASSWORD);
  const ssh = sshTargets(targets).map((t) => ({ value: t.id, label: t.label }));
  const targetOptions = ssh.some((o) => o.value === form.target)
    ? ssh : [{ value: form.target, label: targetLabel(targets, form.target) }, ...ssh];

  const validate = (): Record<string, string> => {
    const e: Record<string, string> = {};
    const put = (key: string, message: string) => { if (message) e[key] = message; };
    put('ref', refProblem(form.ref));
    if (!cloud) {
      put('domain', form.domain.trim() ? '' : 'Enter a base domain.');
      put('proxy', ipv4Problem(form.proxy, env.proxy === 'switchyard' ? 'forwarded-for IP' : 'proxy IP'));
      put('bind', ipv4Problem(form.bind, 'bind IP'));
      put('bucket', BUCKET_RE.test(form.bucket.trim()) ? ''
        : "That bucket name isn't valid (3–63 lowercase letters, numbers, dots and hyphens).");
    }
    const keep = Number(form.keep);
    put('keep', /^\d+$/.test(form.keep.trim()) && keep >= 1 && keep <= 100 ? '' : 'Keep 1 to 100 dumps.');
    for (const s of editable(env)) {
      const v = form.services[s.service];
      // A VM's or DigitalOcean environment's addresses are managed: only the ports are edited.
      const problem = (!managedAddr && ipv4Problem(v.host_ip, `${s.service} address`))
        || (portProblem(v.port) && `${s.service}: ${portProblem(v.port)}`);
      if (problem) { e.services = problem; break; }
    }
    if (onVm && env.vm) {
      const within = (n: number, range?: [number, number]) => !range || (n >= range[0] && n <= range[1]);
      const whole = (raw: string) => (/^\d+$/.test(raw.trim()) ? Number(raw) : NaN);
      const lim = vmLimits;
      const between = (range: [number, number] | undefined, fallback: string) =>
        range ? `${range[0]} to ${range[1]}` : fallback;
      if (!(whole(form.cores) >= 1) || !within(whole(form.cores), lim?.cores)) {
        e.machine = `Use ${between(lim?.cores, 'a whole number of')} vCPUs.`;
      } else if (!/^\d+(\.\d)?$/.test(form.memory.trim()) || !(mbOf(form.memory) > 0)
                 || !within(mbOf(form.memory), lim?.memory_mb)) {
        e.machine = lim
          ? `Use ${gbOf(lim.memory_mb[0])} to ${gbOf(lim.memory_mb[1])} GB of memory.`
          : 'Enter the memory in GB, like 8 or 2.5.';
      } else if (!(whole(form.disk) >= 1) || !within(whole(form.disk), lim?.disk_gb)) {
        e.machine = `Use a disk of ${between(lim?.disk_gb, 'a whole number of')} GB.`;
      } else if (Number(form.disk) < env.vm.disk_gb) {
        e.machine = 'A disk can grow but never shrink.';
      } else if (!(whole(form.keepVm) >= 1) || !within(whole(form.keepVm), lim?.keep_snapshots)) {
        e.machine = lim
          ? `Keep ${lim.keep_snapshots[0]} to ${lim.keep_snapshots[1]} VM snapshots.`
          : 'Enter how many VM snapshots to keep, as a whole number.';
      }
    }
    if (!e.services) {
      const used = editable(env).map((s) => Number(form.services[s.service].port));
      if (new Set(used).size !== used.length) e.services = "Two services can't use the same port.";
    }
    put('apps', appsProblem(form, learnLocked));
    if (form.mailMode === 'smtp') put('mail', mailProblem(form));
    // Hidden while the kiosk is off: it can't block Save, and the stored digests stay.
    if (form.apps.kiosk) put('digests', parseDigests(form.digests).problem);
    for (const key of secretKeys) {
      // The Firebase key is checked as its file is chosen: only a valid one is ever 'set'.
      if (!optional.includes(key) || secretAction[key] !== 'set' || key === FCM_KEY) continue;
      const v = secretValue[key] ?? '';
      put(`secret:${key}`, !v ? 'Enter a value, or choose Keep.'
        : SECRET_RE.test(v) ? '' : 'Use letters, numbers and ._~+/=:@%^*!?,;- only, with no spaces or quotes.');
    }
    return e;
  };

  const patchOf = (): EnvironmentPatch => {
    const t = (s: string) => s.trim();
    const patch: EnvironmentPatch = {};
    if (t(form.ref) !== env.git_ref) patch.git_ref = t(form.ref);
    if (!cloud) {
      if (form.target !== env.target) patch.target = form.target;
      if (t(form.domain) !== env.base_domain) patch.base_domain = t(form.domain);
      if (t(form.proxy) !== env.proxy_ip) patch.proxy_ip = t(form.proxy);
      if (t(form.bind) !== env.bind_ip) patch.bind_ip = t(form.bind);
      if (t(form.bucket) !== env.spaces_bucket) patch.spaces_bucket = t(form.bucket);
    }
    if (Number(form.keep) !== env.keep_dumps) patch.keep_dumps = Number(form.keep);
    if (form.level !== env.log_level) patch.log_level = form.level;
    const services: NonNullable<EnvironmentPatch['services']> = {};
    for (const s of editable(env)) {
      const v = form.services[s.service];
      const change: { port?: number; host_ip?: string } = {};
      if (Number(v.port) !== s.port) change.port = Number(v.port);
      if (!managedAddr && t(v.host_ip) !== s.host_ip) change.host_ip = t(v.host_ip);
      if (Object.keys(change).length) services[s.service] = change;
    }
    if (Object.keys(services).length) patch.services = services;
    const secrets: Record<string, string> = {};
    for (const key of secretKeys.filter((k) => optional.includes(k))) {
      if (secretAction[key] === 'set') secrets[key] = secretValue[key] ?? '';
      else if (secretAction[key] === 'clear') secrets[key] = '';
    }
    if (Object.keys(secrets).length) patch.secrets = secrets;
    if (onVm && env.vm) {
      const vm: NonNullable<EnvironmentPatch['vm']> = {};
      if (Number(form.cores) !== env.vm.cores) vm.cores = Number(form.cores);
      if (mbOf(form.memory) !== env.vm.memory_mb) vm.memory_mb = mbOf(form.memory);
      if (Number(form.disk) !== env.vm.disk_gb) vm.disk_gb = Number(form.disk);
      if (Number(form.keepVm) !== env.vm.keep_snapshots) vm.keep_snapshots = Number(form.keepVm);
      if (Object.keys(vm).length) patch.vm = vm;
    }
    // Both in OPTIONAL_APPS order: the stored list may come back in any order. Locked, Learning and the wiki stay on.
    const apps = appsOn(learnLocked ? { ...form.apps, learn: true, wiki: true } : form.apps);
    if (apps.join() !== appsOn(formOfEnv(env.apps, env.mail, [], SMTP_PORT).apps).join()) patch.apps = apps;
    const mail = mailBody(form, false);
    if (JSON.stringify(mail) !== JSON.stringify(mailBody(formOfEnv(env.apps, env.mail, [], SMTP_PORT), false))) {
      patch.mail = mail;
    }
    const digests = parseDigests(form.digests).digests;
    if (form.apps.kiosk && digests.join() !== (env.kiosk_signing_digests ?? []).join()) {
      patch.kiosk_signing_digests = digests;
    }
    return patch;
  };

  const save = async () => {
    if (saving) return;
    const e = validate();
    setErrors(e);
    setNotice('');
    if (Object.keys(e).length) return;
    const patch = patchOf();
    if (Object.keys(patch).length === 0) { setNotice('Nothing to save.'); return; }
    setSaving(true);
    try {
      const saved = await updateEnvironment(env.name, patch);
      onSaved(saved);
      reset(saved);
      setNotice('Saved. The next deploy applies these settings.');
    } catch (err) {
      const code = (err as { code?: string }).code ?? '';
      const key = errorDetail<{ key?: string }>(err)?.key;
      const field = code.startsWith('secret_') && key ? `secret:${key}` : CODE_FIELD[code] ?? 'form';
      setErrors({ [field]: code === 'secret_invalid' && key === FCM_KEY
        ? FCM_REFUSED : deployErrorText(err, "Couldn't save the settings.") });
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="sirdar-section">
      {locked && <p className="page-hint">You can view these settings but not change them.</p>}
      {!locked && deploying && <p className="page-hint">Settings can't change while a deployment is running.</p>}
      {cloud && (
        <dl className="sirdar-kv">
          <dt>Base domain</dt><dd className="mono">{env.base_domain}</dd>
          <dt>Bucket</dt><dd className="mono">{env.do?.bucket ?? env.spaces_bucket}</dd>
        </dl>
      )}
      <div className="pf-form sirdar-env-grid">
        <TextField id="env-set-ref" label="Default git ref" value={form.ref} error={errors.ref} disabled={off}
                   onChange={(v) => set('ref', v)} />
        {cloud ? null : onVm ? (
          <TextField id="env-set-target" label="Target" value={bluegreen ? `${hostLabel(env)} · Blue/Green (${vmNames.join(', ')})`
                       : `${hostLabel(env)} · ${env.vm?.name ?? ''}`} disabled
                     error={errors.target}
                     hint={bluegreen ? 'It stays on the VMs Sirdar built for it.' : 'It stays on the VM Sirdar built for it.'}
                     onChange={() => {}} />
        ) : (
          <div>
            <label className="field-label" htmlFor="env-set-target">Target</label>
            <ComboBox inputId="env-set-target" ariaLabel="Target" portal value={form.target} options={targetOptions}
                      disabled={off} onChange={(v) => set('target', v)} />
            {errors.target && <p className="form-error" role="alert">{errors.target}</p>}
          </div>
        )}
        {!cloud && (
          <>
            <TextField id="env-set-domain" label="Base domain" value={form.domain} error={errors.domain}
                       disabled={off} hint={'Each service is named <service>.<base domain>.'}
                       onChange={(v) => set('domain', v)} />
            <TextField id="env-set-proxy" label={proxyIpField(env.proxy).label} value={form.proxy} error={errors.proxy}
                       disabled={off}
                       hint={env.proxy ? `Published through ${INTEGRATION_LABEL[env.proxy]}, chosen when it was created.`
                         + (env.proxy === 'switchyard' ? ` ${proxyIpField(env.proxy).hint}` : '') : undefined}
                       onChange={(v) => set('proxy', v)} />
            <TextField id="env-set-bind" label="Bind IP" value={form.bind} error={errors.bind} disabled={off}
                       onChange={(v) => set('bind', v)} />
          </>
        )}
        <TextField id="env-set-keep" label="Dumps to keep" value={form.keep} error={errors.keep} disabled={off}
                   hint="Pre-deploy database dumps kept on the target." onChange={(v) => set('keep', v)} />
        {!cloud && (
          <TextField id="env-set-bucket" label="Spaces bucket" value={form.bucket} error={errors.bucket}
                     disabled={off} onChange={(v) => set('bucket', v)} />
        )}
        <div>
          <label className="field-label" htmlFor="env-set-level">Log level</label>
          <ComboBox inputId="env-set-level" ariaLabel="Log level" portal value={form.level} disabled={off}
                    options={levels.map((l) => ({ value: l, label: l }))} onChange={(v) => set('level', v)} />
          {errors.level && <p className="form-error" role="alert">{errors.level}</p>}
        </div>
      </div>

      {onVm && !bluegreen && (
        <>
          <h3 className="sirdar-sub">Machine</h3>
          <p className="page-hint">
            {esxi
              ? "The next deploy's step 0 resizes the VM: ESXi shuts it down and starts it again to change its vCPUs, "
                + 'memory or disk. A disk can grow but never shrink.'
              : "The next deploy's step 0 resizes the VM (Proxmox restarts it when it must). A disk can grow but never "
                + 'shrink.'}
          </p>
          <div className="pf-form sirdar-env-grid">
            <TextField id="env-set-cores" label="vCPUs" value={form.cores} disabled={off}
                       onChange={(v) => set('cores', v)} />
            <TextField id="env-set-memory" label="Memory (GB)" value={form.memory} disabled={off}
                       onChange={(v) => set('memory', v)} />
            <TextField id="env-set-disk" label="Disk (GB)" value={form.disk} disabled={off}
                       onChange={(v) => set('disk', v)} />
            <TextField id="env-set-keepvm" label="VM snapshots to keep" value={form.keepVm} disabled={off}
                       hint="The newest stay; older ones Sirdar took are deleted." onChange={(v) => set('keepVm', v)} />
          </div>
          {esxi && env.vm && /^\d+$/.test(form.disk.trim()) && Number(form.disk.trim()) > env.vm.disk_gb && (
            <p className="page-hint">
              ESXi can't grow a disk that has snapshots: the next deploy deletes this environment's VM snapshots
              first, then takes a new one.
            </p>
          )}
          {errors.machine && <p className="form-error" role="alert">{errors.machine}</p>}
        </>
      )}

      <h3 className="sirdar-sub">Services</h3>
      <DataTable
        ariaLabel="Service addresses"
        columns={[{ key: 'service', label: 'Service' }, { key: 'host', label: 'Public name', mono: true },
                  { key: 'addr', label: 'Address', width: '200px' }, { key: 'port', label: 'Port', width: '120px' }]}
        rows={editable(env).map((s) => ({
          key: s.service,
          cells: [
            <b className="cell-top">{s.service}</b>,
            s.hostname ?? '—',
            managedAddr
              ? <span className="mono">{s.host_ip}</span>
              : <input type="text" aria-label={`${s.service} address`} value={form.services[s.service]?.host_ip ?? ''}
                       disabled={off} onChange={(e) => setSvc(s.service, 'host_ip', e.target.value)} />,
            <input className="sirdar-port-input" type="text" inputMode="numeric" aria-label={`${s.service} port`}
                   value={form.services[s.service]?.port ?? ''} disabled={off}
                   onChange={(e) => setSvc(s.service, 'port', e.target.value)} />,
          ],
        }))}
      />
      {errors.services && <p className="form-error" role="alert">{errors.services}</p>}

      <h3 className="sirdar-sub">Apps &amp; mail</h3>
      <AppToggles form={form} onChange={setAppsMail} error={errors.apps} errorId="env-set-apps-error" disabled={off}
                  learnLocked={learnLocked} />
      {form.apps.kiosk && (
        <DigestsField id="env-set-digests" value={form.digests} error={errors.digests} disabled={off}
                      onChange={(v) => set('digests', v)} />
      )}
      <MailFields idPrefix="env-set" form={form} onChange={setAppsMail} error={errors.mail} disabled={off}
                  showPassword={false} />
      {smtpPasswordToMailpit && <p className="page-hint">Switching to Mailpit clears the saved SMTP password.</p>}

      <h3 className="sirdar-sub">Secrets</h3>
      <p className="page-hint">Write-only. Sirdar generated the others and never shows them.</p>
      <div className="pf-form">
        {secretKeys.map((key) => (
          <div key={key}>
            {key === FCM_KEY ? (
              <FcmKeyField id={`env-secret-${key}`} label={SECRET_LABELS[key]} hint={FCM_HINT}
                           isSet={env.secrets_set[key]} action={secretAction[key] ?? 'keep'}
                           error={errors[`secret:${key}`]} disabled={off || !optional.includes(key)}
                           onAction={(a) => { setSecretAction((m) => ({ ...m, [key]: a })); setNotice(''); }}
                           onValue={(v) => setSecretValue((m) => ({ ...m, [key]: v }))} />
            ) : (
              <SecretField id={`env-secret-${key}`} label={SECRET_LABELS[key] ?? key}
                           isSet={env.secrets_set[key]} adding={false} action={secretAction[key] ?? 'keep'}
                           value={secretValue[key] ?? ''} error={errors[`secret:${key}`]} disabled={off || !optional.includes(key)}
                           onAction={(a) => { setSecretAction((m) => ({ ...m, [key]: a })); setNotice(''); }}
                           onValue={(v) => setSecretValue((m) => ({ ...m, [key]: v }))} />
            )}
            {key === 'SS_SMTP_PASSWORD' && smtpPasswordDropped && (
              <p className="page-hint">Changing the server or user clears the saved password; enter it again.</p>
            )}
          </div>
        ))}
      </div>
      {/* The whole current .env (the generated secrets too); the API asks for the password again. */}
      {!locked && (
        <div className="sirdar-actions">
          <button type="button" className="btn-ghost" disabled={!env.current_sha}
                  title={env.current_sha ? undefined : "This environment hasn't deployed yet, so it has no .env."}
                  onClick={() => setEnvFileOpen(true)}>
            Download .env
          </button>
        </div>
      )}

      {errors.form && <p className="form-error" role="alert">{errors.form}</p>}
      {notice && <p className="page-hint" role="status">{notice}</p>}
      {!locked && (
        <div className="sirdar-actions">
          <button type="button" className="btn-solid" disabled={saving || deploying} onClick={() => void save()}>
            {saving ? 'Saving…' : 'Save settings'}
          </button>
        </div>
      )}
      {env.first_admin && !env.first_admin.done && (
        <FirstAdminCard env={env} disabled={deploying} minLength={passwordMin} onSaved={onSaved} />
      )}
      {cloud && env.do && (
        <DoSettingsSection env={env} disabled={off} onSaved={onSaved} onDeployStarted={(dep) => onDeleteStarted?.(dep)} />
      )}
      {mayDelete && onDeleteStarted && (
        <div className="sirdar-danger-zone">
          <h3 className="sirdar-sub">Delete environment</h3>
          <p className="page-hint">
            {cloud
              ? 'Saves a snapshot first (optional, except for production), removes the DNS records Sirdar made and '
                + 'everything it built on DigitalOcean (droplets, database, bucket, load balancer, certificate and '
                + 'firewall), and removes it from Sirdar.'
              : bluegreen
              ? `Saves a snapshot first (optional), destroys its three VMs on ${hostLabel(env)} (`
                + `${vmNames.slice(0, -1).join(', ')} and ${vmNames[vmNames.length - 1]}) with everything on them, `
                + 'removes the DNS records and proxy hosts Sirdar made, and removes it from Sirdar.'
              : onVm && env.vm && vmStage(env.vm) === 'none'
              ? `No VM was created yet; nothing on ${hostLabel(env)} is removed. Deleting it removes the DNS records `
                + 'and proxy hosts Sirdar made, and removes it from Sirdar.'
              : onVm && env.vm && vmStage(env.vm) === 'partial'
              ? `Removes the partly built VM ${env.vm.name}${vmRef(env.vm) ? ` (${vmRef(env.vm)})` : ''} if `
                + `${hostLabel(env)} has it. Deleting it removes the DNS records and proxy hosts Sirdar made, and `
                + 'removes it from Sirdar.'
              : onVm
              ? `Destroys its VM on ${hostLabel(env)} with everything on it, VM snapshots included, removes the DNS `
                + 'records and proxy hosts Sirdar made, and removes it from Sirdar.'
              : 'Stops it, deletes its data, backups and folder on the host, removes the DNS records and proxy hosts '
                + 'Sirdar made, and removes it from Sirdar.'}
          </p>
          <div className="sirdar-actions">
            <button type="button" className="btn-solid btn-danger" disabled={deploying}
                    title={deploying ? 'A deployment is running.' : undefined} onClick={() => setDeleting(true)}>
              Delete environment…
            </button>
          </div>
        </div>
      )}
      {envFileOpen && <EnvFileModal env={env} onClose={() => setEnvFileOpen(false)} />}
      {deleting && onDeleteStarted && (
        <DeleteEnvironmentModal env={env} onClose={() => setDeleting(false)}
                                onStarted={(dep) => { setDeleting(false); onDeleteStarted(dep); }} />
      )}
    </section>
  );
}
