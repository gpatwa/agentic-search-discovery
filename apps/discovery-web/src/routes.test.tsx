import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from './routes';

const at = (path: string) => render(<MemoryRouter initialEntries={[path]}><AppRoutes /></MemoryRouter>);

describe('web app routes', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); window.sessionStorage.clear(); window.history.replaceState({}, '', '/'); });

  it.each(['/', '/somewhere/else'])('shows the storefront at %s', async (path) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('', { status: 404 })));
    at(path);
    expect(await screen.findByRole('heading', { level: 2, name: 'The sample store is not set up yet' })).toBeInTheDocument();
    expect(screen.queryByText('Find your next world.')).not.toBeInTheDocument();
  });

  it('shows the demo at /demo', () => {
    at('/demo');
    expect(screen.getByRole('heading', { level: 1, name: 'Find your next world.' })).toBeInTheDocument();
  });

  it('gives a Microsoft Entra sign-in response at / to the demo, which handles it', () => {
    vi.stubEnv('VITE_ENTRA_CLIENT_ID', 'client');
    vi.stubEnv('VITE_ENTRA_TENANT_ID', 'tenant');
    vi.stubEnv('VITE_ENTRA_API_SCOPE', 'api://client/read');
    window.history.replaceState({}, '', '/#code=abc&state=xyz');
    at('/');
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
