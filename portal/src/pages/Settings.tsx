/**
 * System settings — console-wide controls that affect every user, in
 * tabs: Administration, Security, AI lookup, Branding, Labels and Project
 * plans (live; the last is pages/settings/ProjectPlanSettings), Maintenance /
 * About (placeholders until their content lands). Gated on
 * `settings:view`; the controls are interactive only with
 * `settings:change` (each takes a `canChange` prop). Personal preferences
 * live on /me — see pages/me/MePreferences.tsx.
 */

import { useLocation, useNavigate } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';
import AdminControls from '../components/settings/AdminControls';
import AiLookupControls from '../components/settings/AiLookupControls';
import BrandingControls from '../components/settings/BrandingControls';
import LabelControls from '../components/settings/LabelControls';
import SecurityControls from '../components/settings/SecurityControls';
import ProjectPlanSettings from './settings/ProjectPlanSettings';
import '../styles/settings.css';

type Tab = 'administration' | 'security' | 'ai-lookup' | 'branding' | 'labels' | 'maintenance' | 'project-plans' | 'about';

const TABS: { key: Tab; label: string; to: string }[] = [
  { key: 'administration', label: 'Administration', to: '/settings' },
  { key: 'security', label: 'Security', to: '/settings/security' },
  { key: 'ai-lookup', label: 'AI lookup', to: '/settings/ai-lookup' },
  { key: 'branding', label: 'Branding', to: '/settings/branding' },
  { key: 'labels', label: 'Labels', to: '/settings/labels' },
  { key: 'maintenance', label: 'Maintenance', to: '/settings/maintenance' },
  { key: 'project-plans', label: 'Project plans', to: '/settings/project-plans' },
  { key: 'about', label: 'About', to: '/settings/about' },
];

const PLACEHOLDERS: Record<Extract<Tab, 'maintenance' | 'about'>, { title: string; hint: string }> = {
  maintenance: { title: 'Maintenance', hint: 'Backups, housekeeping, and scheduled maintenance windows.' },
  about: { title: 'About', hint: 'Version, build, environment, and license details.' },
};

export function settingsTabFor(pathname: string): Tab {
  if (pathname.startsWith('/settings/security')) return 'security';
  if (pathname.startsWith('/settings/ai-lookup')) return 'ai-lookup';
  if (pathname.startsWith('/settings/branding')) return 'branding';
  if (pathname.startsWith('/settings/labels')) return 'labels';
  if (pathname.startsWith('/settings/maintenance')) return 'maintenance';
  if (pathname.startsWith('/settings/project-plans')) return 'project-plans';
  if (pathname.startsWith('/settings/about')) return 'about';
  return 'administration';
}

export default function Settings() {
  const { can } = useAuth();
  const canChange = can('settings', 'change');
  const navigate = useNavigate();
  const tab = settingsTabFor(useLocation().pathname);

  return (
    <div className="portal-page">
      <div className="eyebrow">System</div>
      <h1 className="page-title">System settings</h1>
      <p className="page-hint">
        Console-wide controls that affect every user.
        {!canChange && ' Read-only — you can see the current state but changing it needs the settings permission.'}
      </p>

      <div className="segmented me-tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.key} role="tab" aria-selected={tab === t.key}
                  className={tab === t.key ? 'on' : ''} onClick={() => navigate(t.to)}>
            {t.label}
          </button>
        ))}
      </div>

      <div className="set-stack">
        {tab === 'administration' && (
          <section className="set-section">
            <div className="set-head">
              <h3>Administration</h3>
              <p>Read-only maintenance mode, background services, and the broadcast banner.</p>
            </div>
            <AdminControls canChange={canChange} />
          </section>
        )}
        {tab === 'security' && <SecurityControls canChange={canChange} />}
        {tab === 'ai-lookup' && (
          <section className="set-section">
            <div className="set-head">
              <h3>AI lookup</h3>
              <p>Fill missing Makes / Models details from the web through Claude. Only make and model names are sent.</p>
            </div>
            <AiLookupControls canChange={canChange} />
          </section>
        )}
        {tab === 'branding' && <BrandingControls canChange={canChange} />}
        {tab === 'labels' && (
          <section className="set-section">
            <div className="set-head">
              <h3>Labels</h3>
              <p>How asset labels are generated.</p>
            </div>
            <LabelControls canChange={canChange} />
          </section>
        )}
        {tab === 'project-plans' && <ProjectPlanSettings canChange={canChange} />}
        {(tab === 'maintenance' || tab === 'about') && (
          <section className="set-section">
            <div className="set-head">
              <h3>{PLACEHOLDERS[tab].title}</h3>
              <p>{PLACEHOLDERS[tab].hint}</p>
            </div>
            <p className="set-note">Nothing to configure here yet — this tab is a placeholder.</p>
          </section>
        )}
      </div>
    </div>
  );
}
