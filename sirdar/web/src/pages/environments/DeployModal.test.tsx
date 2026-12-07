// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const perms = vi.hoisted(() => ({ add: true, change: true }));
vi.mock('@portal/auth/AuthContext', () => ({
  useAuth: () => ({
    can: (r: string, a: string) => r === 'deploy' && (a === 'view' || (a === 'add' && perms.add) || (a === 'change' && perms.change)),
  }),
}));
const api = vi.hoisted(() => ({ startDeployment: vi.fn(), trustKnownHost: vi.fn(), listSnapshots: vi.fn() }));
vi.mock('../../lib/sirdarApi', async (orig) => ({ ...(await orig<typeof import('../../lib/sirdarApi')>()), ...api }));

import { ApiError } from '@portal/lib/api';

import DeployModal from './DeployModal';
import { DO_ENV, ENV, ESXI_ENV, LAN_ENV, ONE_SLOT_ENV, PROD_ENV, PX_ENV, PX_NEW_ENV, RUNNING, SNAP, SNAP_TAKING } from './testData';

beforeEach(() => {
  perms.add = true; perms.change = true;
  Object.values(api).forEach((f) => f.mockReset());
  api.startDeployment.mockResolvedValue(RUNNING);
  api.listSnapshots.mockResolvedValue({ snapshots: [SNAP, SNAP_TAKING] });
});
Element.prototype.scrollIntoView = () => {};   // jsdom lacks it (ComboBox calls it)
afterEach(cleanup);

function open(env = ENV) {
  const onStarted = vi.fn();
  const onClose = vi.fn();
  render(<DeployModal env={env} onStarted={onStarted} onClose={onClose} />);
  return { onStarted, onClose };
}
const deployBtn = () =>
  screen.getByRole('button', { name: /^(Deploy|Reset and deploy|Reset and restore|Starting…)$/ }) as HTMLButtonElement;

it("starts an Update from the environment's ref", async () => {
  const { onStarted } = open({ ...ENV, git_ref: 'release/2.9' });
  expect(screen.getByRole('heading', { name: 'Deploy uat' })).toBeTruthy();
  expect(screen.getByText(/Runs in \/opt\/serversherpa\/uat/)).toBeTruthy();
  expect((screen.getByLabelText('Git ref') as HTMLInputElement).value).toBe('release/2.9');
  expect(screen.getByRole('radio', { name: 'Update' }).getAttribute('aria-checked')).toBe('true');
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('uat', { mode: 'update', git_ref: 'release/2.9' });
});

it('Reset data needs the typed environment name', async () => {
  const { onStarted } = open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  expect(screen.getByText(/can't be undone/)).toBeTruthy();
  expect(deployBtn().textContent).toBe('Reset and deploy');
  expect(deployBtn().disabled).toBe(true);
  await userEvent.type(screen.getByLabelText('Type uat to confirm'), 'ua');
  expect(deployBtn().disabled).toBe(true);
  await userEvent.type(screen.getByLabelText('Type uat to confirm'), 't');
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(api.startDeployment).toHaveBeenCalledWith('uat', { mode: 'reset', git_ref: 'main', confirm_name: 'uat' });
});

it('without deploy:change Reset data is locked', async () => {
  perms.change = false;
  open();
  const reset = screen.getByRole('radio', { name: 'Reset data' });
  expect(reset.getAttribute('aria-disabled')).toBe('true');
  await userEvent.click(reset);
  expect(reset.getAttribute('aria-checked')).toBe('false');
  expect(screen.getByText('Reset data needs permission to change deployments.')).toBeTruthy();
});

it('checks the ref first, and shows ref and target errors where they belong', async () => {
  open();
  await userEvent.clear(screen.getByLabelText('Git ref'));
  await userEvent.type(screen.getByLabelText('Git ref'), 'a..b');
  await userEvent.click(deployBtn());
  expect(screen.getByText("That isn't a valid branch, tag or commit.")).toBeTruthy();
  expect(api.startDeployment).not.toHaveBeenCalled();

  api.startDeployment.mockRejectedValueOnce(new ApiError(422, 'ref_not_found', { code: 'ref_not_found' }));
  await userEvent.clear(screen.getByLabelText('Git ref'));
  await userEvent.type(screen.getByLabelText('Git ref'), 'nope');
  await userEvent.click(deployBtn());
  expect(await screen.findByText('The repository has no branch, tag or commit by that name.')).toBeTruthy();

  api.startDeployment.mockRejectedValueOnce(new ApiError(502, 'git_missing', {
    code: 'git_missing', reason: "git isn't installed on the target. Install it (sudo apt-get install git) and try again." }));
  await userEvent.click(deployBtn());
  expect(await screen.findByText(/sudo apt-get install git/)).toBeTruthy();

  api.startDeployment.mockRejectedValueOnce(new ApiError(409, 'deploy_in_progress', { code: 'deploy_in_progress' }));
  await userEvent.click(deployBtn());
  expect(await screen.findByText('A deployment of this environment is already running.')).toBeTruthy();
});

it('an unknown host key asks to trust it, then deploys', async () => {
  api.startDeployment
    .mockRejectedValueOnce(new ApiError(409, 'host_key_unknown', {
      code: 'host_key_unknown', host: '10.10.48.63', port: 22, key_type: 'ssh-ed25519', fingerprint: 'SHA256:abc' }))
    .mockResolvedValueOnce(RUNNING);
  api.trustKnownHost.mockResolvedValue({});
  const { onStarted } = open({ ...ENV, target: 'ssh' });
  await userEvent.click(deployBtn());
  const trust = await screen.findByRole('button', { name: 'Trust and deploy' });
  // jsdom doesn't enforce inert: change the ref behind the prompt; the replay must ignore it.
  await userEvent.clear(screen.getByLabelText('Git ref'));
  await userEvent.type(screen.getByLabelText('Git ref'), 'release/other');
  await userEvent.click(trust);
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.trustKnownHost).toHaveBeenCalledWith('10.10.48.63', 22, 'SHA256:abc');
  expect(api.startDeployment).toHaveBeenCalledTimes(2);
  expect(api.startDeployment.mock.calls[0]).toEqual(['uat', { mode: 'update', git_ref: 'main' }]);
  expect(api.startDeployment.mock.calls[1]).toEqual(api.startDeployment.mock.calls[0]);
});

const UNKNOWN_KEY = () => new ApiError(409, 'host_key_unknown', {
  code: 'host_key_unknown', host: '10.10.48.63', port: 22, key_type: 'ssh-ed25519', fingerprint: 'SHA256:abc' });

it('canceling the host-key prompt returns focus to the Git ref', async () => {
  api.startDeployment.mockRejectedValueOnce(UNKNOWN_KEY());
  open({ ...ENV, target: 'ssh' });
  await userEvent.click(deployBtn());
  await userEvent.click(within(await screen.findByRole('dialog', { name: 'Trust this server?' })).getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Trust and deploy' })).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('Git ref')));
});

it('a failed start returns focus to the Git ref', async () => {
  api.startDeployment.mockRejectedValueOnce(new ApiError(409, 'deploy_in_progress', { code: 'deploy_in_progress' }));
  open();
  await userEvent.click(deployBtn());
  expect(await screen.findByText('A deployment of this environment is already running.')).toBeTruthy();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('Git ref')));
});

it('without deploy:add nothing can be started', () => {
  perms.add = false; perms.change = false;
  open();
  expect(deployBtn().disabled).toBe(true);
  expect(screen.getByText('You can view deployments but not start them.')).toBeTruthy();
});

it('Escape closes it, but not while starting', async () => {
  let release!: () => void;
  api.startDeployment.mockReturnValue(new Promise((r) => { release = () => r(RUNNING); }));
  const { onClose, onStarted } = open();
  await userEvent.click(deployBtn());
  await userEvent.keyboard('{Escape}');
  expect(onClose).not.toHaveBeenCalled();
  release();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  cleanup();
  const again = open();
  await userEvent.keyboard('{Escape}');
  expect(again.onClose).toHaveBeenCalledTimes(1);
});

it('Reset data can restore a ready snapshot after the reset', async () => {
  const { onStarted } = open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  expect(screen.getByRole('radio', { name: 'Start empty' }).getAttribute('aria-checked')).toBe('true');
  await userEvent.click(screen.getByRole('radio', { name: 'From a snapshot' }));
  expect(deployBtn().textContent).toBe('Reset and restore');
  await userEvent.type(screen.getByLabelText('Type uat to confirm'), 'uat');
  expect(deployBtn().disabled).toBe(true);                     // no snapshot chosen yet
  await userEvent.click(screen.getByRole('combobox', { name: 'Snapshot' }));
  expect(screen.queryByRole('button', { name: /uat-2026-10-04/ })).toBeNull();
  await userEvent.click(await screen.findByRole('button', { name: /^dev-2026-10-04/ }));
  expect(screen.getByText(/Everyone signed in here now is signed out/)).toBeTruthy();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('uat', {
    mode: 'reset', git_ref: 'main', confirm_name: 'uat', snapshot_id: 's1' });
});

it('without a ready snapshot Reset data starts empty only', async () => {
  api.listSnapshots.mockResolvedValue({ snapshots: [] });
  open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  expect(screen.getByRole('radio', { name: 'From a snapshot' }).getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText('No snapshot is ready, so it starts empty.')).toBeTruthy();
});

it("the starts-empty hint waits for the snapshot list", async () => {
  let resolve!: (v: { snapshots: unknown[] }) => void;
  api.listSnapshots.mockReturnValue(new Promise((r) => { resolve = r; }));
  open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  expect(screen.queryByText('No snapshot is ready, so it starts empty.')).toBeNull();
  resolve({ snapshots: [] });
  expect(await screen.findByText('No snapshot is ready, so it starts empty.')).toBeTruthy();
  cleanup();
  api.listSnapshots.mockRejectedValue(new ApiError(500, 'internal', {}));
  open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  await waitFor(() => expect(api.listSnapshots).toHaveBeenCalledTimes(2));
  await Promise.resolve();
  expect(screen.queryByText('No snapshot is ready, so it starts empty.')).toBeNull();
});

it.each(['snapshot_not_found', 'snapshot_not_ready'])('a %s refusal clears the chosen snapshot', async (code) => {
  api.startDeployment.mockRejectedValueOnce(new ApiError(409, code, { code }));
  open();
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  await userEvent.click(screen.getByRole('radio', { name: 'From a snapshot' }));
  await userEvent.type(screen.getByLabelText('Type uat to confirm'), 'uat');
  await userEvent.click(screen.getByRole('combobox', { name: 'Snapshot' }));
  await userEvent.click(await screen.findByRole('button', { name: /^dev-2026-10-04/ }));
  await userEvent.click(deployBtn());
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(deployBtn().disabled).toBe(true);                     // the stale choice is gone
  expect((screen.getByRole('combobox', { name: 'Snapshot' }) as HTMLInputElement).value).toBe('');
});

it("a seeded environment's first deploy says it restores the snapshot", async () => {
  open({ ...ENV, current_sha: null, status: 'new', seed_snapshot: { id: 's1', name: 'dev-2026-10-04' } });
  expect(await screen.findByText(/This first deploy restores the snapshot/)).toBeTruthy();
  expect(screen.getByText('dev-2026-10-04', { selector: 'b' })).toBeTruthy();
  cleanup();
  open({ ...ENV, seed_snapshot: { id: 's1', name: 'dev-2026-10-04' } });    // deployed already
  expect(screen.queryByText(/This first deploy restores/)).toBeNull();
});

it('Proxmox: a VM snapshot is taken first unless turned off', async () => {
  const { onStarted } = open(PX_ENV);
  expect(screen.getByText(/Prepares the VM ss-uat3 on Proxmox/)).toBeTruthy();
  expect(screen.getByText('Step 0 snapshots the whole VM before anything changes. Restore it from the Backups tab.'))
    .toBeTruthy();
  expect(screen.getByRole('radio', { name: 'On' }).getAttribute('aria-checked')).toBe('true');
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenLastCalledWith('uat3', { mode: 'update', git_ref: 'main', take_vm_snapshot: true });
  cleanup();
  open(PX_ENV);
  await userEvent.click(screen.getByRole('radio', { name: 'Off' }));
  await userEvent.click(deployBtn());
  await waitFor(() => expect(api.startDeployment).toHaveBeenCalledTimes(2));
  expect(api.startDeployment).toHaveBeenLastCalledWith('uat3', { mode: 'update', git_ref: 'main', take_vm_snapshot: false });
});

it('Proxmox before its first deploy: nothing to snapshot, and SSH environments never send the choice', async () => {
  open(PX_NEW_ENV);
  expect(screen.queryByRole('radio', { name: 'On' })).toBeNull();
  expect(screen.getByText(/The first deploy builds the VM/)).toBeTruthy();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(api.startDeployment).toHaveBeenCalledWith('uat3', { mode: 'update', git_ref: 'main' }));
  cleanup();
  open(ENV);
  expect(screen.queryByRole('radio', { name: 'On' })).toBeNull();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(api.startDeployment).toHaveBeenCalledTimes(2));
  expect(api.startDeployment).toHaveBeenLastCalledWith('uat', { mode: 'update', git_ref: 'main' });
});

it('ESXi: prepares the VM on ESXi and offers a VM snapshot first', async () => {
  const { onStarted } = open(ESXI_ENV);
  expect(screen.getByText(/Prepares the VM ss-uat3 on ESXi, then runs in \/opt\/serversherpa\/uat3 on it\./)).toBeTruthy();
  expect(screen.getByText('VM snapshot first')).toBeTruthy();
  expect(screen.getByText(/^Step 0 snapshots the whole VM before anything changes \(but on ESXi a disk grow replaces the snapshots, with a new one taken after the grow\)\. Restore it/)).toBeTruthy();
  expect(screen.getByRole('radio', { name: 'On' }).getAttribute('aria-checked')).toBe('true');
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenLastCalledWith('uat3', { mode: 'update', git_ref: 'main', take_vm_snapshot: true });
});

it('DigitalOcean: Update only, to the idle slot; traffic stays until Activate', async () => {
  const { onStarted } = open(DO_ENV);
  expect(screen.queryByRole('radio', { name: 'Reset data' })).toBeNull();
  expect(screen.getByText('Deploys to Purple. Traffic stays on Orange until you activate Purple.')).toBeTruthy();
  expect(screen.getByText(/Migrations must work with the code still live on Orange/)).toBeTruthy();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('uat9', { mode: 'update', git_ref: 'main' });
});

it('DigitalOcean: one slot, or auto-activate, goes live by itself', () => {
  open(ONE_SLOT_ENV);
  expect(screen.getByText('Deploys to Orange and goes live when its smoke test passes.')).toBeTruthy();
  cleanup();
  open({ ...DO_ENV, auto_activate: true });
  expect(screen.getByText('Deploys to Purple and goes live when its smoke test passes.')).toBeTruthy();
});

it('a retiring production says why and does not deploy', () => {
  open({ ...PROD_ENV, retiring: true });
  expect(screen.getByText("Retiring production can't be deployed; un-retire it first in Settings.")).toBeTruthy();
  expect(deployBtn().disabled).toBe(true);
});

it("DigitalOcean: the seed line follows the API's rule (no live slot, no slot commit, no running commit)", () => {
  const seed = { id: 's1', name: 'dev-2026-10-04' };
  const fresh = {
    ...DO_ENV, current_sha: null, active_slot: null, seed_snapshot: seed,
    do: { ...DO_ENV.do!, slots: DO_ENV.do!.slots.map((s) => ({ ...s, sha: null, image_tag: null, active: false })) },
  };
  open(fresh);
  expect(screen.getByText(/This first deploy restores the snapshot/)).toBeTruthy();
  cleanup();
  // A slot already ran a deploy (its up step set its commit): the database is seeded, no second seed.
  open({ ...fresh, do: { ...fresh.do, slots: [{ ...fresh.do.slots[0], sha: 'f00dbabe'.repeat(5) }, fresh.do.slots[1]] } });
  expect(screen.queryByText(/This first deploy restores the snapshot/)).toBeNull();
});

it('Blue/Green: Update only, to the idle slot; no VM snapshot choice', async () => {
  const { onStarted } = open(LAN_ENV);
  expect(screen.queryByRole('radio', { name: 'Reset data' })).toBeNull();
  expect(screen.queryByRole('radiogroup', { name: 'VM snapshot first' })).toBeNull();
  expect(screen.getByText('Deploys to Purple. Traffic stays on Orange until you activate Purple.')).toBeTruthy();
  expect(screen.getByText(/Migrations must work with the code still live on Orange/)).toBeTruthy();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('lan9', { mode: 'update', git_ref: 'main' });
});

it('Blue/Green: auto-activate goes live by itself', () => {
  open({ ...LAN_ENV, auto_activate: true });
  expect(screen.getByText('Deploys to Purple and goes live when its smoke test passes.')).toBeTruthy();
});

it("Blue/Green: the seed line reads the LAN slots as DigitalOcean's", () => {
  const seed = { id: 's1', name: 'dev-2026-10-04' };
  const fresh = {
    ...LAN_ENV, current_sha: null, active_slot: null, seed_snapshot: seed,
    lan_slots: LAN_ENV.lan_slots!.map((s) => ({ ...s, sha: null, image_tag: null, active: false })),
  };
  open(fresh);
  expect(screen.getByText(/This first deploy restores the snapshot/)).toBeTruthy();
  cleanup();
  open({ ...fresh, lan_slots: [{ ...fresh.lan_slots[0], sha: 'f00dbabe'.repeat(5) }, fresh.lan_slots[1]] });
  expect(screen.queryByText(/This first deploy restores the snapshot/)).toBeNull();
});

const SEED_HINT = 'Learning is new on this environment. Seeding loads Learning\'s sample documents and an "Everyone" rule '
  + 'that gives the sample training to everyone added to an initiative from now on. It also reloads the label '
  + "builder's stock fonts and templates, putting back any that were deleted.";
const withLearn = (env: typeof ENV) => ({ ...env, apps: [...env.apps, 'learn'] });
const seedToggle = () => screen.queryByLabelText('Seed starter content') as HTMLInputElement | null;

it('the Update that turns Learning on offers Seed starter content, off by default', async () => {
  const { onStarted } = open(withLearn(ENV));
  expect(seedToggle()!.checked).toBe(false);
  expect(screen.getByText(SEED_HINT)).toBeTruthy();
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('uat', { mode: 'update', git_ref: 'main' });
});

it('ticking Seed starter content sends seed_content with the Update', async () => {
  const { onStarted } = open(withLearn(ENV));
  await userEvent.click(seedToggle()!);
  await userEvent.click(deployBtn());
  await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
  expect(api.startDeployment).toHaveBeenCalledWith('uat', { mode: 'update', git_ref: 'main', seed_content: true });
});

it('no seed choice once Learning is locked, without Learning, in Reset, or when the first deploy restores a snapshot', async () => {
  open({ ...withLearn(ENV), learning_locked_at: '2026-12-06T12:00:00Z' });
  expect(seedToggle()).toBeNull();
  cleanup();
  open(ENV);
  expect(seedToggle()).toBeNull();
  cleanup();
  open({ ...withLearn(ENV), current_sha: null, status: 'new', seed_snapshot: { id: 's1', name: 'dev-2026-10-04' } });
  expect(await screen.findByText(/This first deploy restores the snapshot/)).toBeTruthy();
  expect(seedToggle()).toBeNull();
  cleanup();
  // Ticked, then Reset: the choice goes, and the reset sends no seed.
  open(withLearn(ENV));
  await userEvent.click(seedToggle()!);
  await userEvent.click(screen.getByRole('radio', { name: 'Reset data' }));
  expect(seedToggle()).toBeNull();
  await userEvent.type(screen.getByLabelText('Type uat to confirm'), 'uat');
  await userEvent.click(deployBtn());
  await waitFor(() => expect(api.startDeployment).toHaveBeenCalledWith('uat', { mode: 'reset', git_ref: 'main', confirm_name: 'uat' }));
});

it.each([['DigitalOcean', DO_ENV], ['Blue/Green', LAN_ENV]])('%s: the Update that turns Learning on offers the seed too',
  async (_, env) => {
    const { onStarted } = open(withLearn(env));
    expect(seedToggle()!.checked).toBe(false);
    await userEvent.click(seedToggle()!);
    await userEvent.click(deployBtn());
    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(RUNNING));
    expect(api.startDeployment).toHaveBeenCalledWith(env.name, { mode: 'update', git_ref: 'main', seed_content: true });
  });
