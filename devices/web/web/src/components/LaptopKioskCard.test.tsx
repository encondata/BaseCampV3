// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import LaptopKioskCard from './LaptopKioskCard';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('LaptopKioskCard', () => {
  it('offers the download and the copy', () => {
    render(<LaptopKioskCard />);
    expect(screen.getByRole('heading', { name: 'Laptop Kiosk' })).toBeTruthy();
    expect(screen.getByText('Ubuntu 22.04 or newer')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Download kiosk-setup.sh' });
    expect(link.getAttribute('href')).toBe('/laptop/kiosk-setup.sh');
    expect(link.hasAttribute('download')).toBe(true);
    expect(screen.getByText('bash ~/Downloads/kiosk-setup.sh')).toBeTruthy();
  });

  it('Copy writes the exact line and shows Copied for about 2 seconds', async () => {
    vi.useFakeTimers();
    const writeText = vi.fn(async () => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    render(<LaptopKioskCard />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copy' })); });
    expect(writeText).toHaveBeenCalledWith('bash ~/Downloads/kiosk-setup.sh');
    expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(screen.getByRole('button', { name: 'Copy' })).toBeTruthy();
  });

  it('fails quietly when the clipboard refuses', async () => {
    vi.stubGlobal('navigator', { clipboard: { writeText: vi.fn(async () => { throw new Error('denied'); }) } });
    render(<LaptopKioskCard />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copy' })); });
    expect(screen.getByRole('button', { name: 'Copy' })).toBeTruthy();
  });
});
