/**
 * Every /learning… route is a Learning page: an environment deployed without
 * Learning must not open one by URL either, so each sits behind
 * ProtectedRoute app="learn". Reads App.tsx as text, the
 * App.matchingRoutes.test.ts way, so a Learning route added later is covered
 * without rendering the app.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';

const app = readFileSync(join(__dirname, 'App.tsx'), 'utf8');

/** Each `<Route path="/learning…"` element, up to the next Route. */
function learningRoutes(): string[] {
  const out: string[] = [];
  const re = /<Route\s+path="\/learning[^"]*"/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(app)) !== null) {
    const rest = app.slice(m.index + m[0].length);
    const end = rest.search(/<Route\s|<\/Route>/);
    out.push(m[0] + (end === -1 ? rest : rest.slice(0, end)));
  }
  return out;
}

it('there are six /learning routes', () => {
  expect(learningRoutes()).toHaveLength(6);
});

it('every /learning route needs the Learning app', () => {
  for (const r of learningRoutes()) expect(r, r).toMatch(/<ProtectedRoute\b[^>]*\bapp="learn"/);
});
