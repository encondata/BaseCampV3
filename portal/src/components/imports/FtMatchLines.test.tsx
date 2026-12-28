// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { longDate } from '../../lib/format';
import FtMatchLines from './FtMatchLines';

afterEach(cleanup);

const SAVED_AT = '2026-12-21T15:00:00Z';
const lines = (c: HTMLElement) => [...c.querySelectorAll('p')].map((p) => p.textContent);

describe('FtMatchLines', () => {
  it('says when it was matched the same way, what is not saved, and opens the match step', () => {
    const onChange = vi.fn();
    const { container } = render(<FtMatchLines savedAt={SAVED_AT} notSaved={['DATA 1', 'iDRAC IP']} onChange={onChange} />);
    expect(lines(container)).toEqual([
      `Matched the same way as last time (${longDate(SAVED_AT)})`, 'Not saved: DATA 1, iDRAC IP']);
    fireEvent.click(screen.getByRole('button', { name: 'Change matches' }));
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('has only the lines there is something to say for', () => {
    const { container, rerender } = render(<FtMatchLines savedAt={null} notSaved={['DATA 1']} />);
    expect(lines(container)).toEqual(['Not saved: DATA 1']);
    expect(screen.queryByRole('button')).toBeNull();
    rerender(<FtMatchLines savedAt={null} notSaved={[]} onChange={() => {}} disabled />);
    expect(lines(container)).toEqual([]);
    expect(screen.getByRole<HTMLButtonElement>('button').disabled).toBe(true);
    rerender(<FtMatchLines savedAt={null} notSaved={[]} />);
    expect(container.innerHTML).toBe('');
  });
});
