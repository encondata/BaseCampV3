/**
 * Guardrail: Learning shows nowhere in an environment deployed without it.
 *
 * The Learning pages and nav are gated by `app: 'learn'`; this scans the
 * rest of the portal's source (comments stripped) for the places that reach
 * into Learning from outside it, and fails when:
 *  (1) a file that calls `useLearningAccess(` or imports from
 *      `components/learning/` does not also call `useLearningShown(`;
 *  (2) a file that names `learning_send_at` or `'learn_sessions'` does not
 *      also call `useLearningShown(` or mark something `app: 'learn'`.
 * The files either rule matches are pinned too, so a new consumer fails here
 * until it is added on purpose. Skipped: tests, the Learning pages and
 * components themselves, App.tsx (its routes carry `app="learn"`, see
 * App.learningRoutes.test.ts) and lib/api.ts, which only declares the types.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { expect, it } from 'vitest';

const SRC = __dirname;

const SKIPPED_DIRS = ['pages/learning/', 'components/learning/', 'test/'];
const SKIPPED_FILES = ['App.tsx', 'lib/api.ts'];

/** Path relative to src/, with forward slashes. */
const rel = (p: string) => relative(SRC, p).split(sep).join('/');

function walk(dir: string, out: string[] = []): string[] {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) {
      if (e.name === 'node_modules') continue;
      walk(p, out);
    } else if (/\.tsx?$/.test(e.name) && !/\.test\.tsx?$/.test(e.name) && !/\.d\.ts$/.test(e.name)) {
      out.push(p);
    }
  }
  return out;
}

/** Drop block and line comments (a `//` after `:` is part of a URL). */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '))
    .replace(/(^|[^:'"`])\/\/.*$/gm, '$1');
}

/** Whether any relative import in `src` resolves into components/learning/. */
function importsLearningComponents(file: string, src: string): boolean {
  return [...src.matchAll(/(?:\bfrom|\bimport)\s*\(?\s*['"]([^'"]+)['"]/g)]
    .map((m) => m[1])
    .some((spec) => spec.startsWith('.')
      && rel(resolve(dirname(file), spec)).startsWith('components/learning/'));
}

const files = walk(SRC)
  .filter((f) => {
    const r = rel(f);
    return !SKIPPED_FILES.includes(r) && !SKIPPED_DIRS.some((d) => r.startsWith(d));
  })
  .map((f) => ({ path: rel(f), src: stripComments(readFileSync(f, 'utf8')), file: f }));

const reachesLearning = (f: { src: string; file: string }) =>
  f.src.includes('useLearningAccess(') || importsLearningComponents(f.file, f.src);
const namesLearningData = (f: { src: string }) =>
  f.src.includes('learning_send_at') || f.src.includes("'learn_sessions'");
const showsLearning = (f: { src: string }) => f.src.includes('useLearningShown(');

it('every file that uses Learning access or components also asks whether Learning is shown', () => {
  const missing = files.filter((f) => reachesLearning(f) && !showsLearning(f)).map((f) => f.path);
  expect(missing).toEqual([]);
});

it("every file that names Learning data is gated by useLearningShown or app: 'learn'", () => {
  const missing = files
    .filter((f) => namesLearningData(f) && !showsLearning(f) && !f.src.includes("app: 'learn'"))
    .map((f) => f.path);
  expect(missing).toEqual([]);
});

it('the files reaching into Learning are exactly the known ones', () => {
  const matched = files.filter((f) => reachesLearning(f) || namesLearningData(f)).map((f) => f.path);
  expect(matched.sort()).toEqual([
    'components/dev/CleanupTab.tsx',
    'components/workers/CertsPanel.tsx',
    'pages/InitiativeDetail.tsx',
    'pages/InitiativeTimeline.tsx',
    'pages/Reports.tsx',
    'pages/WorkerDetail.tsx',
  ]);
});
