/**
 * Variables lives under Admin at /admin/variables (moved out of Developer ›
 * Database 2026-12-10). Its only gate is the developer-only `devtools`
 * permission — no god mode — and the old /dev/database/variables URL
 * redirects there. Reads App.tsx as text, like App.matchingRoutes.test.ts.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';

import { ROUTE_RESOURCE } from './lib/access';

const app = readFileSync(join(__dirname, 'App.tsx'), 'utf8');

/** The `<Route path="…"` element for `path`, up to the next Route. */
function route(path: string): string | undefined {
  const start = app.indexOf(`<Route path="${path}"`);
  if (start === -1) return undefined;
  const rest = app.slice(start + 1);
  const end = rest.search(/<Route\s|<\/Route>/);
  return app.slice(start, end === -1 ? undefined : start + 1 + end);
}

it('/admin/variables renders Variables behind devtools', () => {
  const r = route('/admin/variables');
  expect(r, 'no /admin/variables route').toBeDefined();
  expect(r).toContain('<ProtectedRoute resource="devtools"><Variables /></ProtectedRoute>');
});

it('the old /dev/database/variables URL redirects to /admin/variables', () => {
  expect(route('/dev/database/variables')).toContain('<LegacyRedirect to="/admin/variables" />');
});

it('the route table maps /admin/variables to devtools', () => {
  expect(ROUTE_RESOURCE['/admin/variables']).toBe('devtools');
  expect(ROUTE_RESOURCE['/dev/database/variables']).toBeUndefined();
});
