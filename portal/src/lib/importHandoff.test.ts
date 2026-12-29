/**
 * importHandoff — the in-memory handoff, from Convert Raw F-T to a move's
 * From-To import page, of a cleaned file and what to send with it.
 */
import { afterEach, describe, expect, it } from 'vitest';

import type { FtUpload } from './api';
import { clearHandedOffImportFile, handOffImportFile, peekHandedOffImportFile } from './importHandoff';

const f = (name: string) => new File(['x'], name);
const FT: FtUpload = { header_row: 3, names: { 'Asset Name': 'Hostname', 'Serial Number': null }, matches: null };

afterEach(() => { clearHandedOffImportFile('m1'); clearHandedOffImportFile('m2'); });

describe('importHandoff', () => {
  it('peek returns nothing before a handoff', () => {
    expect(peekHandedOffImportFile('m1')).toBeNull();
  });

  it('peek returns the file and its ft for its initiative, without consuming them', () => {
    const file = f('a.xlsx');
    handOffImportFile('m1', file, FT);
    const handed = peekHandedOffImportFile('m1');
    expect(handed?.file).toBe(file);
    expect(handed?.ft).toBe(FT);
    expect(peekHandedOffImportFile('m1')).toBe(handed);      // the same object: a useState initializer runs twice
  });

  it('peek returns nothing for another initiative or an undefined id', () => {
    handOffImportFile('m1', f('a.xlsx'), null);
    expect(peekHandedOffImportFile('m2')).toBeNull();
    expect(peekHandedOffImportFile(undefined)).toBeNull();
  });

  it('clear removes the file for its initiative', () => {
    handOffImportFile('m1', f('a.xlsx'), null);
    clearHandedOffImportFile('m1');
    expect(peekHandedOffImportFile('m1')).toBeNull();
  });

  it('clear for another initiative or undefined leaves the file', () => {
    const file = f('a.xlsx');
    handOffImportFile('m1', file, null);
    clearHandedOffImportFile('m2');
    clearHandedOffImportFile(undefined);
    expect(peekHandedOffImportFile('m1')?.file).toBe(file);
  });

  it('a newer handoff replaces the earlier one', () => {
    handOffImportFile('m1', f('a.xlsx'), null);
    const b = f('b.xlsx');
    handOffImportFile('m2', b, null);
    expect(peekHandedOffImportFile('m1')).toBeNull();
    expect(peekHandedOffImportFile('m2')?.file).toBe(b);
  });
});
