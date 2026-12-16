/** Test helper: jsdom loads no CSS, so the lockdown windows' tests read the
 *  page header rules from portal-theme.css and match the window's own
 *  elements against them. The tray's Network window and the PIN pad are
 *  portaled straight into a .portal-shell, outside any .portal-page. */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { expect } from 'vitest';

// (jsdom's import.meta.url is not a file URL: resolve from __dirname)
const theme = readFileSync(join(__dirname, '../../../../portal/src/styles/portal-theme.css'), 'utf8')
  .replace(/\/\*[\s\S]*?\*\//g, '');

/** Every selector in the portal-theme.css rule that lists `pageSelector`. */
export function selectorsOf(pageSelector: string): string[] {
  for (const [, list] of theme.matchAll(/([^{}]+)\{/g)) {
    const selectors = list.split(',').map((s) => s.trim());
    if (selectors.includes(pageSelector)) return selectors;
  }
  return [];
}

/** Whether `el` matches a selector in the same rule as `pageSelector`
 *  (a `::after` selector is matched on its element). */
export function styledBy(el: Element, pageSelector: string): boolean {
  const selectors = selectorsOf(pageSelector);
  // a moved rule says so, rather than reading as a style that no longer reaches the window
  expect(selectors, `${pageSelector} not found in portal-theme.css`).toContain(pageSelector);
  return selectors.some((s) => el.matches(s.replace(/::after$/, '')));
}
