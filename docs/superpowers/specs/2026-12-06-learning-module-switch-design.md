# Learning as a module you can leave out — design

Date: 2026-12-06 · Status: draft for Jimmy's review. Approach 1 was picked
by Jimmy on 2026-12-06. Calls Claude made are listed under "Decisions
Claude made for Jimmy".

## Intent

Some clients won't want Learning. When we deploy their environment with
Sirdar we leave Learning out, and from then on it must not show up
anywhere: no menu, page, tab, panel, report, setting, permission, kiosk
warning or email. Jimmy: "when we deploy a client might not want it to
exist and we shouldn't show it anywhere", and "I would hate for emails to
be sent when there isn't a learning page". Hiding it from every view is
the minimum bar. Learning is decided when the environment is deployed;
it is not a setting a client can change.

## How it works today

- Sirdar already has a **Learning** switch (Environment › Settings › Apps
  & mail, and the Extras step of New deployment). It is the `learn` key
  in `STACK_APPS`, which `ss-stack` validates (`OPTIONAL_APPS`,
  `deploy/stack/ss-stack:90`) and refuses without `wiki` (`:110-112`).
- With it off, Sirdar and `ss-stack` drop only the learner site: the
  `learn` container is scaled to 0, and its hostname, DNS record, proxy
  host, certificate name, smoke test and status-page card go. The first
  deploy's seed skips `--learning`.
- `STACK_APPS` reaches the API and every worker as `SS_APPS` through the
  shared env block (`deploy/stack/api/compose.yml:60`).
  `Settings.app_on()` (`api/src/serversherpa/config.py:227`) is true for
  every app when `SS_APPS` is empty. Its only caller is `GET
  /system/status` (`api/routes/system.py:120`), which reports
  `apps.learn`.
- Nothing else reads it. With Learning off, all of this keeps working:
  - the portal's Learning menu, pages and initiative tab
  - every `/learning` and `/learn` route (`api/app.py:167,169`)
  - the Learning sweep inside notification-worker
    (`notifications/worker.py:299-301`), which sends invites, reminders
    and overdue notices
  - Learning assignments made when people are added to an initiative
    (`learning/assign.py:331` `assign_on_add`, called from
    `routes/initiatives.py:604`, `people/team_bulk.py:259`,
    `people/assign_bulk.py:767`)
  - the kiosk time clock's training warning (`routes/kiosk.py:2676-2692`
    and four learning-link/override routes at `:2955-3116`)
- Learning can't be left out of the build. Core modules import the
  `serversherpa.learning` package when they load: plans, kiosk,
  initiatives, people bulk tools, reports, `api/schemas.py:25` and
  `db/models.py:2883`. The kiosk laptop image and the Android and iOS apps
  are also one build shared by every environment. So the switch has to
  work at runtime.

## Goals

- With Learning off, no screen in the portal, kiosk or learner site shows
  Learning, and no route answers for it.
- With Learning off, nothing Learning-related is ever sent: no email, inbox
  notice or phone push.
- Learning is chosen at deploy: on, or off with the option of turning it on
  later. Once an environment has been deployed with Learning on, it can't
  be turned off.
- With Learning on, nothing changes from today.

## Not in this change

- Removing the Learning code from the build, or its tables from the
  database. Both stay, unseen and empty.
- Hiding Learning records after Learning was in use. The lock (section 9)
  keeps that case from happening, and data copied in from another
  environment is deleted (section 10).
- A replacement email for the time-clock QR code. Today the Learning
  "all done" email is the only email that carries it. Without Learning,
  workers still get a badge printed at the kiosk on their first clock-in,
  and signed-in users see their QR code on their profile (`BadgeQr`).
- A central "modules" registry (approach 2 below).
- Changes to the Android or iOS apps. They have no Learning code.

## What would make this a failure

- Any Learning email or notice reaching anyone in an environment without
  Learning.
- The word "Learning" (or a Learning control) visible anywhere a client's
  people look: menus, tabs, panels, settings, role editor, reports,
  filters, kiosk.
- An environment with Learning on losing any of today's behavior.
- An environment that used Learning ending up with it off and its records
  left showing.
- An environment that used Learning losing its Learning records to the
  strip in section 10.
- A copy of another environment starting with any of that environment's
  Learning data still in it.

## Constraints

- The switch is read once per process (`get_settings()` is cached), so a
  change applies at the next Sirdar Update. That is the same as the other
  apps, and it fits "decided at deploy".
- Learning still needs the wiki: documents are wiki pages, rendered by the
  wiki container. The existing rule stays.
- The database schema stays the same in every environment. Migrations
  0109 and 0122 always run, and the Learning tables simply stay empty.
- An empty `SS_APPS` (dev, tests, older `.env` files) means every app is
  on, Learning included.

## Approaches

1. **One switch, checked wherever Learning appears (picked).** Reuse
   Sirdar's existing `learn` switch. Each place that shows or runs Learning
   checks it, leaning on labels Learning already has: the `learning`
   notification category, the `learning` permission, `learning_*` email
   templates and the `learning_compliance` report type. A "Learning off"
   test sweeps the API and portal so a future Learning feature can't slip
   through unhidden. The checks are spread over about a dozen places, but
   each is a line or two.
2. **A central list of what belongs to Learning.** A modules registry names
   Learning's routes, jobs, notification types, permissions, roles, report
   types and screens, and shared code asks it. It's tidier and ready for
   more modules, but it reshapes notifications, permissions, reports and
   the menu, all of which work today. That's more change and more risk for
   the same result now.
3. **Ruled out:**
   - Leaving Learning out of the build for some clients. Core code imports
     it, and the kiosk and phone builds are shared.
   - A switch in the portal's own settings. A client admin could flip it,
     which works against deciding at deploy.

Jimmy picked 1. If more optional modules come later, the checks can move
into a central list then.

## Design

### 1. The switch

- Keep the `learn` key everywhere: `ss-stack`, Sirdar and `SS_APPS`. Its
  meaning widens from "the learner site" to "the Learning module". No
  rename, so none of Sirdar's playbook greps or drift tests change.
- Add one API helper, `learning_on()` = `get_settings().app_on("learn")`,
  and use it at every check below.
- The portal already has `appOn(status, 'learn')` from `GET
  /system/status`. Widen the nav and god-mode app types (`NavItem.app`,
  `lib/godmode.ts:17,26`) to include `learn`.

### 2. API routes

When Learning is off, every Learning route answers exactly like a route
that doesn't exist: FastAPI's plain `404 {"detail": "Not Found"}`. The
check runs before authentication, rate limits and admin checks, so it
reveals nothing.

- A router-level dependency on the `/learning` router
  (`routes/learning/__init__.py`) and the `/learn` router
  (`routes/learn/__init__.py`).
- The same dependency on single routes inside routers that stay on:
  - `GET`/`PUT /system/learning` (`routes/system.py:248-281`)
  - the four kiosk routes: `POST /kiosk/station/timeclock/learning-link`,
    `/kiosk/station/timeclock/learning-override`,
    `/kiosk/timeclock/learning-link` and `/kiosk/timeclock/learning-override`
    (`routes/kiosk.py:2955-3116`)
- The API reads the switch once per process, so with Learning off
  `create_app()` leaves these routers out entirely. The single routes above
  move onto small routers of their own to make that possible.
  - Routing answers some requests before any dependency runs: a wrong
    method gets 405, a trailing slash gets a redirect, and a broken body
    gets 422. With the routers left out, every Learning path answers
    exactly like an unknown path of the same shape.
  - `/docs`, served outside production, then lists no Learning route.
  - The dependency stays as a second stop.
- `POST /reports/runs` for `learning_compliance` answers like an unknown
  definition id, `404 {"detail":{"code":"definition_not_found"}}`, since
  that's what a definition that doesn't exist answers there. Clone, edit
  and delete of it answer the same way, and runs of that type are left out
  of run lists.

### 3. Shared code that runs Learning

With Learning off these do nothing:

- `assign_on_add` returns at once. That one check covers single add, team
  import and assign-from-template.
- `cancel_for_removed` and `codes.refresh_expiry` still run, whatever the
  switch says. They only keep existing codes in step: someone who leaves a
  move still has their code revoked, and a new end day still re-stamps
  the codes' expiry. Neither sends anything.
- `send_markers` returns `{}`, so initiatives and the timeline get
  `learning_send_at: null`.
- The kiosk time clock status returns no `learning` block (`_learning_out`
  returns `None`), and clock-in ignores `learning_override_id`. The web and
  laptop kiosk then never enter their training step (`kiosk/src/timeclock/flow.ts:87-90`).
  No kiosk code changes.
- notification-worker skips the Learning sweep (`worker.py:299-301`).

### 4. Notifications and email

Learning sends nothing when off, through two stops:

- **At the source.** The sweep, `assign_on_add`, the kiosk link route and
  sign-off completion are the only things that start Learning emails or
  notices, and all of them are off (sections 2 and 3).
- **A last check before sending.**
  - Queuing an email from a Learning template (`learning_invite`,
    `learning_reminder`, `learning_link`, `learning_new_version`,
    `learning_complete`) is refused, so no row is created.
  - The email delivery worker also skips any queued row from those
    templates and marks it so it's never retried.
  - The shared function that creates notifications refuses any kind in the
    `learning` category (`learning_complete`, `learning_overdue`,
    `learning_quiz_locked`). So no inbox item, email or phone push is made
    from one.

What people see with Learning off:

- `GET /notifications/kinds`, personal notification preferences and
  company defaults leave out the `learning` category and its kinds.
  - Saving company defaults that name `learning` is refused.
  - A personal `learning` switch is dropped silently, the same way an
    unknown category is today.
  - Notification groups have no categories since migration 0113, and the
    Learning kinds can't be watched, so groups need no change.
- In the portal, the Learning row is gone from My preferences ›
  Notifications and from System › Notifications › Defaults
  (`SwitchGrid`). The Learning option is also gone from the inbox and
  delivery-log filters. The Defaults note stops naming "Quiz locked".

### 5. Permissions and roles

- The access catalog the API returns (`routes/access.py`, from
  `access/resources.py`) leaves out the `learning` resource. Every role
  editor, the Access matrix and permission pickers therefore show no
  Learning row.
- The `learning_admin` role (seeded by migration 0109 in every
  environment) is left out of role lists and pickers, and can't be
  assigned. That includes:
  - the roles shown for each person (user list, user detail, profile, the
    session's roles)
  - the wiki's role picker
- The stored grants stay in the database untouched. They are only hidden.
  - Every save that replaces a whole set keeps the hidden entries it can't
    see. That covers a role's matrix, a person's overrides, a person's
    roles, Copy access, and wiki space and page grants. A person who holds
    `learning_admin` can still have their other roles changed.
  - Saving a person's roles with a hidden role's name in the list is
    refused (`unknown_role`), whether they hold it or not, so the answer
    never tells who does.
  - Demote to worker still removes every role, `learning_admin` included,
    and its audit row records every removal.
  - Cloning a role copies its hidden grants with the rest, so a role cloned
    while Learning is off keeps the source's hidden Learning grants.
- A hidden role is inert everywhere while Learning is off: holding
  `learning_admin` gives nothing. The permission resolver, the wiki grant
  matcher, wiki review approvers, the 2FA policy and its recipients,
  approver lists, plan staff, badges and the workers export all leave it
  out. `perms.learning` is left out of sign-in and `/auth/me`.
- The audit views (the audit log and a person's activity) hide the hidden
  names while Learning is off: rows about the hidden role, its name in role
  lists, and the hidden resource's cells. The stored rows don't change.

### 6. Reports

- `GET /reports/definitions` leaves out `learning_compliance`, the seeded
  system definition and any clone of it.
- Creating a run for it gets the 404 from section 2. The portal's Reports
  page follows the API, so no Learning row appears.

### 7. Portal

In the portal, Learning counts as on only once `/system/status` says
`apps.learn: true`. So nothing about Learning flashes before the status
arrives, and if the status can't be fetched, Learning stays hidden. Wiki,
Kiosk and Devices keep today's rule.

When Learning isn't on:

- **Menu:** the five Learning items (`navSections.tsx:338-414`) get
  `app: 'learn'`, so the whole section disappears.
- **Pages:** the six `/learning` routes (`App.tsx:181-198`) get an app
  guard. While the status loads they render nothing. Once it's known
  Learning is off, they behave like an unknown URL and go to the home page,
  as the catch-all does.
- **Initiative detail:** no Learning tab (`InitiativeDetail.tsx:331-335`).
  A `?tab=learning` link falls back to Overview, as it already does.
- **Worker detail:** no Learning history panel, and no request for it
  (`WorkerDetail.tsx:363`). This needs its own check, because the panel is
  shown to anyone with `workers:view`, not only Learning managers.
- **Worker certifications:** no "Learning" chip and no Certificate button
  (`CertsPanel.tsx`). No Learning-made certifications exist when Learning
  was never on, and the strip deletes a copy's.
- **Timeline:** no invite marker (`InitiativeTimeline.tsx:820,897`).
- **Reports:** the Learning compliance row is gone, as section 6 says.
- **Notification settings and filters:** covered by section 4.
- **Access and roles:** covered by section 5.
- **Developer › Database › Cleanup:** no "learn sessions" row
  (`CleanupTab.tsx:68`).

Each place outside the Learning pages checks the switch itself. The check
isn't folded into `useLearningAccess`, which the Learning pages also use.
A guard test lists every portal file outside the Learning pages that uses
Learning, and fails if one doesn't check.

### 8. Learner site, status page and seeding

- Already handled: the learner site container, hostname, DNS, proxy,
  certificate, smoke test and status card.
- `ss-stack seed --learning` and the `serversherpa learning-seed` CLI
  refuse when Learning is off, so a hand run can't create the wiki
  Learning space in an environment without Learning.

### 9. Sirdar

- **Copy.** The Learning switch's label hint and the related messages
  (Apps & mail, New deployment › Extras, the needs-wiki error)
  say it covers all of Learning: the portal pages, the learner site, the
  emails and the kiosk warning. `ss-stack`'s needs-wiki message is reworded
  to match. Update the exact-string tests that pin those messages.
- **Lock.**
  - Sirdar marks the environment the first time a deploy gets through
    Start services (step 10) with Learning on. That covers every plan with
    that step: Update (DigitalOcean and Blue/Green included, and the
    automatic other-side Update), Reset, Restore backup and Roll back.
    Adopt sets the mark too, because the adopted `.env` already runs
    Learning.
  - Activate and Restore VM snapshot don't run Start services. They bring
    back a state that already did, so they need no mark of their own.
  - The mark is set even if a later step, such as the seed, fails, because
    Learning is already live by then.
  - Cleanup, which returns an environment to never-deployed, clears the
    mark: the database that ran Learning is gone.
  - After that, the API refuses an apps change that turns Learning off,
    with a new error code. The Learning switch shows as on and can't be
    changed, with a one-line note saying why.
  - Turning the wiki off forces Learning off, so the wiki switch is locked
    on too.
  - Until that mark is set, Learning can be switched on and off freely.
- **Existing environments.** A Sirdar migration sets the mark for every
  environment that has `learn` in its apps and has deployed: `current_sha`
  is set, or a Start services step has succeeded. Sirdar migration 0015 gave every wiki environment `learn`, so this
  locks all of today's environments on. They are all ours (demo, rc1 and
  the others); no client environment exists yet.
- **Turning it on later.** The Update that runs with Learning newly on
  (mark not set, `learn` in the apps) offers the same "Seed starter
  content" choice a first deploy has. Only then does the plan include step
  20 with `--learning`. The operator decides at that moment, because the
  starter content includes the "Everyone" rule, which gives the sample
  training to everyone added to an initiative from then on.
  - The choice starts unticked, for the same reason.
  - Step 20 runs the whole seed, so it also reloads the label builder's
    stock fonts and templates, putting back any that were deleted. The
    hint says so.
  - The seed matches pages by title and never edits an existing packet, so
    running it on an environment with other data is safe.
  - If Learning first goes live through another deploy kind, such as Roll
    back or Restore backup, no starter content is offered. Learning starts
    with an empty library.
- **Older code.** With Learning off, Render config (step 4) refuses a
  checkout whose code predates this change. Such code would bring the
  Learning screens and emails back. Sirdar detects it the same way it does
  for the learner site and Devices: by grepping a marker line in the
  checkout's `ss-stack`. The refusal says to deploy a newer commit. The
  grep gets drift tests like the existing ones.
  - Every deploy kind that runs Render config gets this check. So with
    Learning off, an environment still on a commit from before this change
    can't Restore backup or Roll back until it Updates to a newer one.
  - Activate runs no Render config, so the slot smoke test (step 13) asks
    the same question of the slot's checkout. With Learning off it refuses
    a slot running older code.
- **Retry.** A Retry that starts after Render config is refused
  (`learning_changed`) when Learning was turned on or off since the deploy
  started, because it would run the old setting. A Retry from Render config,
  or a new deploy, renders the new one.

### 10. Learning data in an environment without Learning

A snapshot restore (New environment › Data, Reset or Restore backup) can
bring Learning data into an environment that runs without Learning, for
example a copy of demo. So can an environment that runs with `learn` off
today, whose portal still shows Learning. The lock can't prevent this.

**Jimmy's answer (2026-12-06): strip it out.** An environment without
Learning has its Learning data deleted before it starts, so it can be built
from a copy of one of ours.

**When it runs.** `ss-stack up` runs a new strip command in the API
container after `migrate` and before any app container starts, whenever
`learn` is off. Every Sirdar deploy kind runs `ss-stack up` at Start
services, after any restore, so this one place covers a new environment,
Reset, Restore backup, Roll back and a hand-run `ss-stack up`.

- With no Learning data it does nothing, so it runs on every such `up`.
- It prints what it deleted, table by table. Sirdar's `up.yml` prints
  `ss-stack up`'s output, so the Start services log shows it.
- Activate and Restore VM snapshot don't run `ss-stack up`. Neither
  brings in another environment's database.
- If it fails, `up` stops before the app starts and the deploy fails.
  Nothing starts with Learning data showing.
- It runs in one database transaction, so a failure leaves nothing
  half-deleted.

**What it deletes:**

- Every row in the 15 `learning_*` tables: documents, versions,
  translations, quiz questions and attempts, packets, rules, codes, learn
  sessions, assignments, sign-offs, invite schedules, the email log and
  kiosk overrides.
- The wiki space with key `learning` and everything in it: pages,
  versions, files, page images, comments, reviews, grants, favorites, share
  links, help links, page views and wiki jobs.
- Certifications made by Learning (`worker_certifications.source =
  'learning'`).
- Inbox notices of the `learning` kinds, wiki notices about pages in the
  Learning space, and report notices for the runs below.
- Learning email, sent or not:
  - Outbox rows from the five Learning templates, or from a Learning
    notification kind.
  - Their Delivery log rows. The Delivery log is the `notification_log`
    table, so these are deleted separately.
  - Held summary items in the `learning` category.
  - Summary emails not yet sent that bundle Learning items. Sent ones
    stay.
- Watches on the Learning space and its pages, and each person's
  `learning` notification switch.
- Runs of `learning_compliance` and of its clones, with their report-inbox
  items, and the clones themselves.
- The `system_config` `learning` section (Learning's policy and email
  text, copied from the other environment). The code defaults apply.
- Audit rows about any of the above. Clock-in audit rows stay, but lose
  their Learning override keys.

**Stored files.** The strip doesn't reach object storage itself; on a
brand-new environment, storage isn't reachable at Start services yet.
- In the same transaction as the deletes, it queues one wiki `purge` job
  with every key it collected: wiki files, previews, page images, export
  files and report files.
- The wiki worker deletes them once the app runs. It deletes only keys no
  remaining row uses.
- With the wiki off, the job waits and the files stay. With their rows
  gone, nothing can reach them.

**What it keeps.** Things every environment gets from migrations stay, and
section 5 hides them: the `learning_admin` role and its permissions, the
seeded `learning_compliance` definition, the Learning notification
category and the Learning settings defaults. People keep any
`learning_admin` role they were given, hidden. Taking it away could leave
someone with no role, since it also grants wiki view.

It also keeps a few things it can't tie to Learning, or that the API
already hides:
- company notification defaults
- a sent summary email that bundled Learning items with others
- wiki search history
- process logs
- audit rows for Learning pages purged before the copy was taken

If a Learning page has a child page in another space, the strip stops and
deletes nothing, rather than delete content outside Learning.

**Two guards:**

- **The `learning` wiki key is reserved while Learning is off.** Creating a
  wiki space with key `learning` is refused with a plain "this key is
  reserved" message that doesn't name Learning. Otherwise a client's own
  space with that key would be deleted at the next deploy.
- **It never deletes Learning from an environment that used it.** When the
  API starts with Learning on, and on each Learning sweep, it records in
  the database that this environment ran Learning, using its own address
  (`api_base_url`). The
  strip refuses, and `up` stops, if that record names the environment it's
  running in. A copy of demo carries demo's record, not this
  environment's, so the copy is stripped. Sirdar's lock already stops
  Learning from being turned off once it's live. This guard catches the
  same mistake made by hand-editing the `.env`.

**Today's environments.** Any of ours that runs with Learning off today
has no record yet, so its Learning data would be deleted at its next
Update. To keep that data, turn Learning on before that Update.

## Decisions Claude made for Jimmy

- Reuse Sirdar's existing `learn` switch rather than adding a new one.
- New environments still default to Learning on, as today.
- Learning can be turned on later but never off once deployed with it on.
  Jimmy passed over the question, so this was Claude's pick.
- The lock stays after a Reset: a restored snapshot could bring Learning
  data back. Removing Learning from an environment that had it means
  creating a new environment.
- Any deploy kind that starts the services with Learning on sets the lock,
  even if a later step fails.
- Existing deployed environments with Learning on are locked by the
  migration. That is all of today's environments, and all are ours. Jimmy
  was asked and didn't name any to leave without Learning.
- Starter content when Learning is turned on later is the operator's choice
  on that Update, as on a first deploy, rather than automatic.
- Sirdar refuses older code for an environment without Learning (step 4).
- Jimmy chose to strip Learning data from an environment without Learning
  (section 10). How it's done was Claude's call:
  - It runs inside `ss-stack up`, after `migrate`, on every `up` with
    Learning off, instead of in Sirdar's restore steps. Only after
    `migrate` is the schema current, and every path goes through `up`.
  - Learning-made certifications are deleted, not kept as manual ones.
    Keeping them would misstate where they came from.
  - Audit rows about deleted Learning records are deleted with them.
  - Sent Learning emails go from the outbox too, so the delivery log shows
    none.
  - People keep a hidden `learning_admin` role.
  - The `learning` wiki key is reserved while Learning is off.
  - A record of the environment that ran Learning stops the strip from
    deleting Learning data from that same environment.
- Learning routes answer like an unknown route, not with a "module off"
  code, so nothing tells a client Learning exists.
- `/learning` URLs in the portal go to the home page, like any unknown
  URL, rather than showing a "not turned on" page.
- Two stops for email: at the source and before sending, including
  dropping queued Learning emails.
- In an environment that never had Learning, the permission grants, the
  `learning_admin` role row, the report definition row and the empty
  Learning tables stay in the database, hidden. Nothing is deleted.
- Calls made while planning (2026-12-06, after reading the code) are
  listed in the plan, `docs/superpowers/plans/2026-12-06-learning-module-switch.md`,
  under "Calls made while planning". This document was updated to match.
- No replacement time-clock QR email.
- The `learn` image is still built for every environment. Skipping it only
  saves build time.

## Accepted limits

- The Learning code ships in every build, and its empty tables exist in
  every database. No client view shows them.
- `GET /system/status` (public, JSON) reports `apps.learn: false`. It's a
  field, not a view.
- `SS_LEARN_ORIGIN`, the learn CORS origin, the `@learn` proxy route and
  the `extra_hosts` entries stay in the stack config. They are harmless
  with nothing sending links.
- A change to the switch applies at the next Sirdar Update.
- After the strip, links in other wiki pages to Learning pages lead
  nowhere, as links to any deleted page do. Their text stays.
- A stored file the strip couldn't delete stays in the bucket, reachable
  from nothing.
- Restore VM snapshot brings back the snapshot's own commit and `.env`.
- Developer › Database › Health lists the `learning_*` table names, and the
  non-production `/docs` still names Learning fields.
- A database copied into an environment at the same address that ran
  Learning can't be stripped there. Restore it into an environment with a
  different address.
- A role cloned while Learning is off keeps the source's hidden Learning
  grants.

## Tests the build must have

Each "Learning off" test runs with `SS_APPS` set without `learn`, clearing
the settings cache as `tests/test_apps_setting.py` does. The existing tests
keep covering "Learning on".

**API**

- **Routes:** every route under `/learning` and `/learn`, both `/system/learning`
  methods, the four kiosk learning routes and a `learning_compliance` run
  answer the same body and status as an unknown path. Check this with and
  without credentials.
- **Lists:** the notification kinds, preferences, company defaults, the
  access catalog, role lists and report definitions contain nothing
  Learning-related. Saving company defaults with `learning` is refused, a
  personal `learning` switch is dropped without an error, and assigning
  `learning_admin` is refused. Saving the matrix, an override, a person's
  roles or a role copy keeps the hidden Learning entries as they were.
- **Hooks:** adding people (single add, team import and assign-from-template)
  creates no Learning assignments and sends no invite, even when Learning
  rules exist in the database.
- **Worker:** a notification-worker cycle doesn't call the Learning sweep.
- **Email:** queuing any `learning_*` template is refused. A
  `learning_*` row already in the outbox is never delivered and never
  retried.
- **Notices:** creating a notification of any `learning` kind makes no row,
  email or push.
- **Kiosk:** time-clock status (session and station) has no `learning`
  block, and clock-in ignores `learning_override_id`.
- **Initiatives:** the initiatives list and timeline return `learning_send_at: null`.
- **Seeding:** `learning-seed` refuses.
- **Strip:**
  - Load a database with Learning data in every place section 10 lists
    and run the strip. Each listed record is gone, and everything else is
    untouched: other wiki spaces, manual certifications, other notices,
    outbox rows and audit rows, other report runs, people and their roles.
  - A second run deletes nothing.
  - A forced failure part-way leaves every row in place.
  - The strip refuses when the database's record names this environment,
    and runs when it names another one or there is none.
  - Creating a wiki space with key `learning` is refused with Learning off
    and allowed with it on.
- **Sweep:** a guard test lists every API route whose path contains
  `learn` and fails if one isn't gated. That catches a future Learning
  route added without the check.

**Portal** (`apps.learn: false`)

- No Learning section in the menu.
- Each `/learning` URL goes to home.
- No Learning tab on initiative detail.
- No Learning history panel on worker detail, and no request for it.
- No Certificate button.
- No timeline marker.
- No Learning row in `SwitchGrid` or the inbox and delivery-log filters.
- No Learning row on the Cleanup tab.
- With `apps.learn` true, all of these show as today. With `apps` missing
  or the status not loaded yet, Learning stays hidden.
- A guard test fails if a file that renders a Learning surface doesn't
  check the switch.

**Sirdar and `ss-stack`**

- The PATCH refuses turning Learning off, and turning the wiki off, once
  the mark is set. Both are allowed before it.
- The mark is set when any deploy kind gets through Start services with
  Learning on, including when a later step fails. It isn't set when
  Learning is off.
- The migration backfills the mark.
- The Update that runs with Learning newly on offers the seed choice, and
  its plan has step 20 with `--learning` only when the choice is taken.
  Other deploy kinds never add it.
- Render config refuses a checkout without the marker when Learning is
  off, and accepts it when Learning is on. Drift tests pin the marker grep.
- `ss-stack up` runs the strip after `migrate` and before the app
  containers when `learn` is off, never when it's on. A failing strip
  stops `up` before any app container starts.
- The web switch shows as locked with its note.
- `ss-stack seed --learning` refuses with Learning off.

## Proof on a real environment

Deploy a throwaway environment with Learning off and check:

- **Portal:** sign in as an admin and as a worker manager. There's no
  Learning menu, tab, panel, report, notification row, filter, role or
  permission, and `/learning` goes home.
- **Kiosk:** clocking in on a web kiosk shows no training step.
- **Email:** add people to an initiative and wait past a notification-worker
  cycle; Mailpit receives no Learning email.

Then turn Learning on in Sirdar and Update. Learning appears with its
starter content, and the switch is locked.

Last, build a second throwaway environment with Learning off from a
snapshot of demo:

- The Start services log lists what the strip deleted.
- The wiki has no Learning space.
- No worker shows a Learning certification.
- The inbox, delivery log, audit log and Reports show nothing from
  Learning.
- Mailpit receives no Learning email.

## Left to the builder

The plan (`docs/superpowers/plans/2026-12-06-learning-module-switch.md`)
settles each of these.

- Names: the helper, the dependency, the Sirdar column and the error code.
- Where the email check lives (`mail/outbox.enqueue` or the Learning
  wrapper) and how a dropped outbox row is marked, provided no Learning row
  is ever delivered or retried.
- Whether the portal's notification category lists filter on the client or
  follow an API that already leaves `learning` out. The result must be the
  same.
- The exact wording of the Sirdar copy and the locked-switch note, and
  whether the pages lazy-load.
- How the Sirdar Update plan learns it's the first deploy with Learning on
  (the mark is unset and `learn` is in the apps).
- The marker line for "this checkout hides Learning when it's off".
- The strip command's name, the order it deletes in, and where the "this
  environment ran Learning" record is kept and written. The outcomes in
  section 10 are fixed.
- Which audit rows count as "about" the deleted records: match them on
  entity type and id. The audit log must show nothing from Learning
  afterward.
