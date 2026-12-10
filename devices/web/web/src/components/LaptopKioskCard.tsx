/** The Laptop Kiosk card on the Apps page: the kiosk-setup.sh download (a
 *  public same-origin route, so a plain link works) and the one line to run
 *  it. Shown to everyone on every device type. */
import { useEffect, useRef, useState } from 'react';

export const SETUP_COMMAND = 'bash ~/Downloads/kiosk-setup.sh';
const COPIED_MS = 2000;

export default function LaptopKioskCard() {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(SETUP_COMMAND);
    } catch {
      return;   // no clipboard here: the line stays selectable
    }
    setCopied(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), COPIED_MS);
  }

  return (
    <article className="devices-card">
      <div className="devices-card-main">
        <div className="devices-card-text">
          <div className="devices-card-title">
            <h2>Laptop Kiosk</h2>
            <span className="chip tag">Ubuntu</span>
          </div>
          <p className="page-hint">Ubuntu 22.04 or newer</p>
          <p className="devices-notes">Then open Terminal on the laptop and paste:</p>
          <div className="devices-command">
            <code className="mono">{SETUP_COMMAND}</code>
            <button type="button" className="btn-ghost" onClick={() => void copy()}>
              {copied ? 'Copied' : 'Copy'}
            </button>
          </div>
          <p className="page-hint">Later runs: double-click Set up kiosk on the laptop's desktop.</p>
        </div>
        <a className="btn-solid" href="/laptop/kiosk-setup.sh" download>Download kiosk-setup.sh</a>
      </div>
    </article>
  );
}
