# Test inbox switch: send all outbound email to one address

Date: 2026-12-28. Harbor Master SS-676. Requested and approved by Jimmy in
chat (he picked "page switch only"). Calls marked **(our call)** were made for
him and shown to him before he approved.

## Why

The dev database holds V2-imported workers with real email addresses. Turning
on a real mail provider (Purelymail) in an environment that has that data
could email those people. Today the only protection is staying on Mailpit.

## What it does

- Developer › System Config (`/dev/system-config`) gets a new **Email** tab with
  one switch, **Send all email to a test inbox**, and a **Test inbox address**.
- Off by default. It cannot be turned on without a valid address.
- While it is on, every outgoing email goes to the test inbox and nobody else:
  password resets, invites, notification email, learning email, and anything
  already waiting in the queue (the switch is read when an email is sent, not
  when it is queued).
- The subject says who it was meant for:
  `[To: jane@example.com] Reset your password`.
- It takes effect on the next email, with no restart.
- Every change is written to the audit log.
- Developers only (`devtools: change`), not the admins who can open
  `/settings`: the test inbox receives everyone's password reset links.
- The Delivery log says when an email went to the test inbox **(our call)**.
- If the setting cannot be read, or it is on with no address, the email is not
  sent to the real person **(our call)**.

## Not included

- No environment setting and no Sirdar field. The switch lives in the
  database, so loading a copy of another database replaces it. Jimmy was told
  this and chose the smaller version.
- No change to push notifications or to who gets an inbox item.
- No change to the email body.

## Approaches

1. **Page switch only (picked).** One database setting. Small, instant, no
   restart. A loaded database copy brings its own setting.
2. Page switch plus an environment lock. Closes that gap, but needs a new
   Sirdar field and a second place to set it.
3. Environment setting only. Needs a restart for every change; dropped.

## How it is built

- A new `email` section in `system_config` (no migration):
  `{"test_inbox_enabled": false, "test_inbox_address": ""}`.
- `mail/test_inbox.py` reads it; `mail/delivery.py` uses it just before sending.
- `email_outbox.to_address` and `subject` keep the real recipient and subject.
- `GET` / `PUT /system/config/email`, beside the logging config routes.
- `EmailTab.tsx`, beside the other System Config tabs.
