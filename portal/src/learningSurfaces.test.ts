/**
 * Guardrail: Learning shows nowhere in an environment deployed without it.
 *
 * The Learning pages and nav are gated by `app: 'learn'`; this scans the
 * rest of the portal's source (comments stripped) for the places that reach
 * into Learning from outside it: a file that calls `useLearningAccess(` or
 * `canManageLearning(`, imports from `components/learning/` or `lib/learning*`,
 * names `learning_send_at`, `'learn_sessions'` or `'learning_compliance'`,
 * checks `=== 'learning'` (or `==`), or, outside `lib/notification*.ts`, uses
 * `NOTIFICATION_CATEGORIES` or `CONFIGURABLE`. Each such file must call
 * `useLearningShown(` or `categoriesFor(`, or mark something `app: 'learn'`
 * or `app="learn"`, or be pinned in ALLOWED with the reason it needs none.
 * The matched files are pinned too, so a new consumer fails here until it is
 * added on purpose. Skipped: tests, Learning's own pages, components and
 * lib/learning* modules, App.tsx (its routes carry `app="learn"`, see
 * App.learningRoutes.test.ts) and lib/api.ts, which only declares the types.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { expect, it } from 'vitest';

const SRC = __dirname;

const SKIPPED_DIRS = ['pages/learning/', 'components/learning/', 'lib/learning', 'test/'];
const SKIPPED_FILES = ['App.tsx', 'lib/api.ts'];

/** Files that reach into Learning but need no gate of their own, and why. */
const ALLOWED: Record<string, string> = {
  'components/ProtectedRoute.tsx': 'the route guard: the Learning routes pass it app="learn", checked first',
  'components/notifications/WatchEventsEditor.tsx': 'lists the kinds the API sends, and it sends no Learning kinds',
  'components/reports/EditDefinitionModal.tsx': 'opens a learning_compliance definition only; the API omits it',
  'components/reports/GenerateReportModal.tsx': 'opens a learning_compliance definition only; the API omits it',
  'lib/access.ts': 'defines canManageLearning; shows nothing',
  'lib/godmode.ts': "the nav filter: an app: 'learn' item shows only when appOn says Learning runs",
  'lib/plans/errors.ts': "borrows lib/learningDoc's generic apiErrorText; shows nothing of Learning",
};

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

/** Whether any relative import in `src` resolves into components/learning/
 *  or lib/learning*. */
function importsLearning(file: string, src: string): boolean {
  return [...src.matchAll(/(?:\bfrom|\bimport)\s*\(?\s*['"]([^'"]+)['"]/g)]
    .map((m) => m[1])
    .filter((spec) => spec.startsWith('.'))
    .map((spec) => rel(resolve(dirname(file), spec)))
    .some((r) => r.startsWith('components/learning/') || r.startsWith('lib/learning'));
}

type Source = { path: string; src: string; file: string };

const files: Source[] = walk(SRC)
  .filter((f) => {
    const r = rel(f);
    return !SKIPPED_FILES.includes(r) && !SKIPPED_DIRS.some((d) => r.startsWith(d));
  })
  .map((f) => ({ path: rel(f), src: stripComments(readFileSync(f, 'utf8')), file: f }));

const reachesLearning = (f: Source) =>
  f.src.includes('useLearningAccess(') || f.src.includes('canManageLearning(')
  || importsLearning(f.file, f.src) || f.src.includes("'learning_compliance'")
  || /==\s*'learning'/.test(f.src)
  || (!/^lib\/notification[^/]*\.ts$/.test(f.path)
      && /\b(NOTIFICATION_CATEGORIES|CONFIGURABLE)\b/.test(f.src));
const namesLearningData = (f: Source) =>
  f.src.includes('learning_send_at') || f.src.includes("'learn_sessions'");
const gated = (f: Source) =>
  ['useLearningShown(', "app: 'learn'", 'app="learn"', 'categoriesFor('].some((t) => f.src.includes(t));

const matched = files.filter((f) => reachesLearning(f) || namesLearningData(f));

it('every file that reaches into Learning is gated, or pinned with its reason', () => {
  const missing = matched.filter((f) => !gated(f) && !(f.path in ALLOWED)).map((f) => f.path);
  expect(missing).toEqual([]);
});

it('every pinned file still reaches into Learning, and none is gated after all', () => {
  const stale = Object.keys(ALLOWED).filter((p) => {
    const f = matched.find((m) => m.path === p);
    return !f || gated(f);
  });
  expect(stale).toEqual([]);
});

it('the files reaching into Learning are exactly the known ones', () => {
  expect(matched.map((f) => f.path).sort()).toEqual([
    'components/ProtectedRoute.tsx',
    'components/dev/CleanupTab.tsx',
    'components/notifications/SwitchGrid.tsx',
    'components/notifications/WatchEventsEditor.tsx',
    'components/reports/EditDefinitionModal.tsx',
    'components/reports/GenerateReportModal.tsx',
    'components/workers/CertsPanel.tsx',
    'lib/access.ts',
    'lib/godmode.ts',
    'lib/notificationKinds.ts',
    'lib/plans/errors.ts',
    'pages/InitiativeDetail.tsx',
    'pages/InitiativeTimeline.tsx',
    'pages/Reports.tsx',
    'pages/WorkerDetail.tsx',
  ]);
});
