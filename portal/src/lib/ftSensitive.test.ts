import { describe, expect, it } from 'vitest';

import cases from './fixtures/sensitiveHeaders.json';
import { isBareSensitiveLabel, mostlyIps, sensitiveKind } from './ftSensitive';

describe('sensitiveKind', () => {
  // shared with the server's own check, so the two rules cannot drift
  it.each(cases)('$header -> $kind', ({ header, kind }) => {
    expect(sensitiveKind(header)).toBe(kind);
  });
});

describe('isBareSensitiveLabel', () => {
  it.each(['MGMT', 'DATA 1', 'Data Ports', 'MGMT / DATA', 'Network Data Cabling', 'iDRAC IP Addresses',
    'Management Switch Info', 'DataSwitch', 'mgmt_nic', 'MGMT side A', 'DATA B', 'OOB IP', 'OOB MGMT'])('%s names only the kind of column', (text) => {
    expect(isBareSensitiveLabel(text)).toBe(true);
  });
  it.each(['IP Migration 2026', 'Acme DATA', 'Data Move Details', 'Network', 'Switch 2', 'OOB', ''])('%s does not', (text) => {
    expect(isBareSensitiveLabel(text)).toBe(false);
  });
});

describe('mostlyIps', () => {
  it.each([
    '10.0.0.1', '10.0.0.1/24', 'https://10.0.0.1/ui', '10.0.0.1:443', 'mgmt 255.255.255.255 (old)',
    '2001:db8::1', '2001:DB8:0:0:0:0:0:1', 'fe80::1/64', '::1', '::ffff:10.0.0.1',
  ])('%s is an address', (value) => {
    expect(mostlyIps([value])).toBe(true);
  });

  it.each([
    'web-01', '7.00.60.00', '11.01.01.01A.02', '10.0.0.256', '1.2.3', '1.2.3.4.5', '110.0.0.1234',
    '12:30', '12:30:45', 'aa:bb:cc:dd:ee:ff', '1::2::3', '1:2:3:4:5:6:7:8:9', 'https://[::1]/ui', 'abc',
  ])('%s is not', (value) => {
    expect(mostlyIps([value])).toBe(false);
  });

  it('needs more than half of the filled values', () => {
    expect(mostlyIps(['10.0.0.1', 'spare'])).toBe(false);
    expect(mostlyIps(['10.0.0.1', '10.0.0.2', 'spare'])).toBe(true);
    expect(mostlyIps(['10.0.0.1', '', '', ''])).toBe(true);
    expect(mostlyIps(['', ''])).toBe(false);
    expect(mostlyIps([])).toBe(false);
  });

  it('does not count a placeholder as filled', () => {
    const placeholders = ['N/A', 'na', 'None', 'NULL', ' tbd ', 'Unknown', 'DHCP', '-', '—', '???'];
    expect(mostlyIps(['10.0.0.1', '10.0.0.2', ...placeholders])).toBe(true);
    expect(mostlyIps(placeholders)).toBe(false);
    // a word or a number of its own is a value
    expect(mostlyIps(['10.0.0.1', 'none left'])).toBe(false);
    expect(mostlyIps(['10.0.0.1', '0'])).toBe(false);
    expect(mostlyIps(['10.0.0.1', '名称'])).toBe(false);
  });
});
