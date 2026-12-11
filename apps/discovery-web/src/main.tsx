import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { authConfigFromEnv, isMsalSilentFrame } from './api/auth';
import SignupPage from './signup/SignupPage';
import { isSignupPath } from './signup/config';

const root = () => createRoot(document.getElementById('root')!);

if (isSignupPath(window.location.pathname)) {
  root().render(<StrictMode><SignupPage /></StrictMode>);
} else if (!(authConfigFromEnv(import.meta.env) && isMsalSilentFrame())) {
  // MSAL's hidden sign-in frame loads this page with the response in its hash; it must not run the app or it would consume that hash.
  root().render(<StrictMode><App /></StrictMode>);
}
