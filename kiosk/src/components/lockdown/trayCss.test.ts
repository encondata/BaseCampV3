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

it("the sign-in notice keeps the dialog's weight and line height, not the hint's", () => {
  const notice = /\.kiosk-net-foot \.page-hint\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
  expect(notice).toMatch(/font-size:\s*13px;/);
  expect(notice).toMatch(/color:\s*var\(--text-dark\);/);
  expect(notice).toMatch(/font-weight:\s*inherit;/);
  expect(notice).toMatch(/line-height:\s*inherit;/);
});

it("the Network dialog's password column is 260px wide, narrower only when the footer is", () => {
  const pass = /\.kiosk-wifi-pass\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
  expect(pass).toMatch(/(^|;)\s*width:\s*260px;/);
  expect(pass).toMatch(/max-width:\s*100%;/);
});

// The Network window is portaled straight into the shell (SystemTray), outside any .portal-page.
const theme = readFileSync(
  fileURLToPath(new URL('../../../../portal/src/styles/portal-theme.css', import.meta.url)), 'utf8');

it('a window in the shell shares the page header rules at no more specificity', () => {
  // :where() keeps them at the page rules' weight, so .rgm-head-text's margins and the
  // footer's sign-in notice (.kiosk-net-foot .page-hint), later in the cascade, still win.
  for (const tail of ['.eyebrow', '.eyebrow::after', '.page-hint']) {
    const esc = tail.replace(/[.:]/g, (c) => `\\${c}`);
    expect(theme).toMatch(new RegExp(
      String.raw`\.portal-page ${esc},\s*:where\(\.portal-shell\) > \.modal-scrim ${esc}\s*\{`));
  }
  // ...and only because the kiosk loads them first
  const main = readFileSync(fileURLToPath(new URL('../../main.tsx', import.meta.url)), 'utf8');
  const at = (s: string) => main.indexOf(s);
  expect(at("'@portal/styles/portal-theme.css'")).toBeGreaterThan(-1);
  expect(at("'@portal/styles/portal-theme.css'")).toBeLessThan(at("'@portal/styles/reports.css'"));
  expect(at("'@portal/styles/reports.css'")).toBeLessThan(at("'./styles/kiosk.css'"));
});

it("every kiosk card that scrolls its body gives that body the themed bar, not the browser's", () => {
  // chrome.css themes .modal-card's own bar; these cards pin their head and foot and scroll the body
  const scrollers = new Set<string>();
  for (const [, list, body] of css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!/overflow(-y)?:\s*auto/.test(body)) continue;
    for (const sel of list.split(',')) {
      const card = /\.kiosk-shell \.modal-card\.reports-modal-card\.rgm-card\.([\w-]+) > \.modal-body$/.exec(sel.trim());
      if (card) scrollers.add(card[1]);
    }
  }
  expect(scrollers).toContain('confirm-card');   // the Network window and the PIN pad
  const themed = /\.kiosk-shell \.modal-card\.reports-modal-card\.rgm-card:is\(([^)]*)\) > \.modal-body::-webkit-scrollbar-thumb\s*\{([^}]*)\}/
    .exec(css);
  expect(themed).not.toBeNull();
  const cards = themed![1].split(',').map((c) => c.trim().replace(/^\./, ''));
  expect(cards.sort()).toEqual([...scrollers].sort());
  expect(themed![2]).toMatch(/border-radius:\s*999px;/);
  for (const part of ['::-webkit-scrollbar ', '::-webkit-scrollbar-track', '::-webkit-scrollbar-corner']) {
    expect(css).toContain(`:is(${themed![1]}) > .modal-body${part}`);
  }
});
