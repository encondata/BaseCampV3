// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ preferences: { list_prefs: {} }, updatePreferences: vi.fn() }),
}));
const { default: Dev } = await import('./Dev');

afterEach(cleanup);

function Probe() {
  return <div data-testid="loc">{useLocation().pathname}</div>;
}

const renderDev = () => render(
  <MemoryRouter initialEntries={['/dev']}>
    <Routes>
      <Route path="/dev" element={<Dev />} />
      <Route path="/dev/matching-rules" element={<Probe />} />
    </Routes>
  </MemoryRouter>,
);

it('lists Matching rules as a row of the standard list, and the row opens /dev/matching-rules', async () => {
  const user = userEvent.setup();
  renderDev();
  expect(screen.getByRole('heading', { name: 'Developer tools' })).toBeTruthy();
  const row = screen.getByText('Matching rules', { selector: '.cell-primary' }).closest('.dir-row') as HTMLElement;
  expect(row).toBeTruthy();
  expect(within(row).getByText('Edit, test and deploy how a scanned or typed value finds its asset.'))
    .toBeTruthy();
  // no tool names a kind of record, so the Works on column isn't offered
  expect(screen.queryByText('Works on')).toBeNull();
  expect(document.querySelector('.bulk-card')).toBeNull();
  await user.click(row.querySelector('.row-main') as HTMLElement);
  expect(screen.getByTestId('loc').textContent).toBe('/dev/matching-rules');
});

it("the row's Actions menu opens /dev/matching-rules", async () => {
  const user = userEvent.setup();
  renderDev();
  await user.click(screen.getByRole('button', { name: 'Actions' }));
  await user.click(screen.getByRole('menuitem', { name: 'Open' }));
  expect(screen.getByTestId('loc').textContent).toBe('/dev/matching-rules');
});
