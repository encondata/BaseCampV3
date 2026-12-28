/** Developer → System Config: tabbed system settings. Each tab is one
 *  component; adding a tab = one entry + one file. */

import { useState } from 'react';

import EmailTab from '../components/system/EmailTab';
import EnvTab from '../components/system/EnvTab';
import LoggingTab from '../components/system/LoggingTab';
import SpecLookupTab from '../components/system/SpecLookupTab';
import '../styles/system.css';

const TABS = [
  { key: 'logging', label: 'Logging', component: LoggingTab },
  { key: 'env', label: 'Environment', component: EnvTab },
  { key: 'spec-lookup', label: 'Spec lookup', component: SpecLookupTab },
  { key: 'email', label: 'Email', component: EmailTab },
] as const;

export default function SystemConfig() {
  const [active, setActive] = useState<string>(TABS[0].key);
  const Tab = TABS.find((t) => t.key === active)?.component ?? LoggingTab;
  return (
    <div className="portal-page">
      <div className="eyebrow">Developer</div>
      <h1 className="page-title">System Config</h1>
      <p className="page-hint">Runtime settings for the ServerSherpa processes.</p>
      <div className="sysconf-tabbar" role="tablist">
        {TABS.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={active === t.key}
                  className={`sysconf-tab${active === t.key ? ' active' : ''}`}
                  onClick={() => setActive(t.key)}>
            {t.label}
          </button>
        ))}
      </div>
      <Tab />
    </div>
  );
}
