/** The top-bar tray buttons show a keyboard focus ring, the same one as the
 *  crumbs beside them (jsdom loads no CSS, so this reads the stylesheet). */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { expect, it } from 'vitest';

const css = readFileSync(fileURLToPath(new URL('../../styles/kiosk.css', import.meta.url)), 'utf8');

it('the tray buttons have the crumbs\' focus-visible ring', () => {
  const ring = /outline:\s*2px solid var\(--accent\);\s*outline-offset:\s*1px/;
  expect(css).toMatch(new RegExp(String.raw`a\.kiosk-crumb:focus-visible\s*\{[^}]*` + ring.source));
  expect(css).toMatch(new RegExp(String.raw`\.kiosk-sys-btn:focus-visible\s*\{[^}]*` + ring.source));
});

it("the tray's sign-in mark gives way only after the network name", () => {
  // The name shrinks first (1000 to 1); then the mark ends in an ellipsis, never past the button.
  expect(css).toMatch(/\.kiosk-sys-btn > span:not\(\.kiosk-sys-mark\)\s*\{[^}]*flex-shrink:\s*1000;/);
  const mark = /\.kiosk-sys-btn > \.kiosk-sys-mark\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
  expect(mark).toMatch(/flex:\s*0 1 auto;/);
  expect(mark).toMatch(/min-width:\s*0;/);
  expect(mark).toMatch(/overflow:\s*hidden;/);
  expect(mark).toMatch(/text-overflow:\s*ellipsis;/);
  expect(mark).not.toMatch(/flex:\s*none|overflow:\s*visible/);
});

it("the Network dialog's sign-in notice has no browser paragraph margins", () => {
  expect(css).toMatch(/\.kiosk-net-foot \.page-hint\s*\{[^}]*margin:\s*0;/);
});
