/**
 * importHandoff — carries one cleaned file, and what to send with it, from
 * Bulk Actions › Convert Raw F-T to a move's From-To import page across the
 * in-app navigation. Memory only: a reload loses it, like any file someone
 * picked but hadn't imported yet.
 * Spec: docs/superpowers/specs/2026-10-06-raw-ft-import-handoff-design.md
 */
import type { FtUpload } from './api';

interface HandedOffFile { file: File; ft: FtUpload | null }

let pending: { initiativeId: string; handedOff: HandedOffFile } | null = null;

export function handOffImportFile(initiativeId: string, file: File, ft: FtUpload | null): void {
  pending = { initiativeId, handedOff: { file, ft } };
}

/** What was handed off for this initiative, without consuming it: the same
 *  object each time (safe in a lazy useState initializer, which StrictMode
 *  calls twice). */
export function peekHandedOffImportFile(initiativeId: string | undefined): HandedOffFile | null {
  return pending && initiativeId && pending.initiativeId === initiativeId ? pending.handedOff : null;
}

export function clearHandedOffImportFile(initiativeId: string | undefined): void {
  if (pending && pending.initiativeId === initiativeId) pending = null;
}
