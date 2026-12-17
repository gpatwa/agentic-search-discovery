import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from './routes';

const at = (path: string) => render(<MemoryRouter initialEntries={[path]}><AppRoutes /></MemoryRouter>);

describe('web app routes', () => {
  afterEach(() => { vi.unstubAllGlobals(); window.sessionStorage.clear(); });

  it('shows the demo at /', () => {
    at('/');
    expect(screen.getByRole('heading', { level: 1, name: 'Find your next world.' })).toBeInTheDocument();
  });

  it('shows the demo for any other unknown path, as before the router', () => {
    at('/somewhere/else');
    expect(screen.getByRole('heading', { level: 1, name: 'Find your next world.' })).toBeInTheDocument();
  });

  it.each(['/signup', '/signup/'])('shows the sign-up page at %s', (path) => {
    at(path);
    expect(screen.getByRole('heading', { level: 1, name: /sign up|create.*account/i })).toBeInTheDocument();
    expect(screen.queryByText('Find your next world.')).not.toBeInTheDocument();
  });

  it.each(['/admin', '/admin/', '/admin/rules', '/admin/keys'])('loads the console sign-in at %s when no key is held', async (path) => {
    vi.stubGlobal('fetch', vi.fn());
    at(path);
    expect(await screen.findByLabelText('Secret API key')).toBeInTheDocument();
    expect(screen.queryByText('Find your next world.')).not.toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });
});
