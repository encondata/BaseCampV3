/**
 * Which spreadsheet columns we never store: switch ports (DATA), management
 * ports (MGMT) and IP addresses.
 *
 * sensitiveKind judges a column by its header alone, the way the server does
 * (api/src/serversherpa/imports/sensitive.py); both are held to
 * fixtures/sensitiveHeaders.json. mostlyIps judges one by its values, which
 * only the browser does: the server never sees the client's own file.
 */
const IP = /^ip(s|v4|v6)?\d*$/;
const CONTROLLERS = /^(idrac|ilo|ipmi|bmc)/;           // out-of-band management cards
const DATA = /^data\d*$/;
const CENTER = /^(center|centre)\d*$/;

/** Every sensitive word has one of these in it. A quick no matters because a
 *  sheet's cells are checked too, not only its headers. */
const HINT = /ip|idrac|ilo|bmc|data|mgmt|management/i;

const words = (header: string): string[] =>
  header.toLowerCase().replace(/[^a-z0-9]+/g, ' ').split(' ').filter(Boolean);

/** HostIP -> Host IP */
const splitCamel = (header: string): string => header.replace(/([a-z0-9])(?=[A-Z])/g, '$1 ');

const isIp = (word: string): boolean =>
  IP.test(word) || CONTROLLERS.test(word) || word.startsWith('ipaddr');

const isData = (list: string[]): boolean => list.some((w, i) =>
  w.startsWith('dataport') || (DATA.test(w) && !CENTER.test(list[i + 1] ?? '')));

export function sensitiveKind(header: string): 'ip' | 'data' | 'mgmt' | null {
  if (!HINT.test(header)) return null;
  // judged as written and with run-together names split: splitting alone
  // would break iDRAC and iLO
  const forms = [words(header), words(splitCamel(header))];
  // IP first, so that "MGMT IP" and "DATA 1 IP" are IP columns
  if (forms.flat().some(isIp)) return 'ip';
  if (forms.some(isData)) return 'data';
  if (forms.flat().some((w) => w.startsWith('mgmt') || w.startsWith('management'))) return 'mgmt';
  return null;
}

const BARE_WORD =
  /^(\d+|ports?|network|cables?|cabling|connections?|switch(es)?|address(es)?|interfaces?|nics?|info|details|side|oob|[a-z])$/;

/** Sensitive text that names only the kind of column ("MGMT", "Data Ports"),
 *  as a group's title does, and nothing else ("IP Migration 2026"). */
export function isBareSensitiveLabel(text: string): boolean {
  return sensitiveKind(text) !== null && [words(text), words(splitCamel(text))].some((form) =>
    form.every((w) => BARE_WORD.test(w) || sensitiveKind(w) !== null));
}

const OCTET = '(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)';
/** An IPv4 address anywhere in the text (a URL, a /24), but not as part of a
 *  longer number: rack 7.00.60.00 and version 1.2.3.4.5 are not addresses. */
const IPV4 = new RegExp(`(^|[^\\d.])(${OCTET}\\.){3}${OCTET}(?![\\d.])`);

function isIpv6(value: string): boolean {
  const halves = value.replace(/\/\d{1,3}$/, '').split('::');
  const groups = halves.flatMap((h) => (h ? h.split(':') : []));
  return groups.every((g) => /^[0-9a-f]{1,4}$/i.test(g))
    && (halves.length === 1 ? groups.length === 8 : halves.length === 2 && groups.length < 8);
}

/** The value is an IPv6 address, or has an IPv4 one in it. */
export const hasIp = (value: string): boolean => IPV4.test(value) || isIpv6(value);

/** What people type for "no address": one of these, or no letter or digit at all. */
export const isPlaceholder = (value: string): boolean =>
  /^(n\/a|na|none|null|tbd|unknown|dhcp)$/i.test(value.trim()) || !/[\p{L}\p{N}]/u.test(value);

/** More than half of the filled values are an IP address. A placeholder does
 *  not count as filled. */
export function mostlyIps(values: string[]): boolean {
  const filled = values.filter((v) => !isPlaceholder(v));
  return filled.filter(hasIp).length * 2 > filled.length;
}
