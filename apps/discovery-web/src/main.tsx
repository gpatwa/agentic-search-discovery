import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { authConfigFromEnv, isMsalSilentFrame } from './api/auth';
import { AppRoutes } from './routes';
import { isSignupPath } from './signup/config';

// MSAL's hidden sign-in frame loads this page with the response in its hash; it must not run the app or it would consume
// that hash. The sign-up page never runs MSAL, so it renders even then, as before the router.
const msalFrame = !isSignupPath(window.location.pathname) && Boolean(authConfigFromEnv(import.meta.env)) && isMsalSilentFrame();

if (!msalFrame) {
  createRoot(document.getElementById('root')!).render(<StrictMode><BrowserRouter><AppRoutes /></BrowserRouter></StrictMode>);
}
