import { lazy, Suspense } from 'react';
import { Route, Routes } from 'react-router';
import App from './App';
import { authConfigFromEnv } from './api/auth';
import SignupPage from './signup/SignupPage';
import Storefront from './storefront/Storefront';

// The console is loaded only when /admin is opened, so the demo and sign-up pages do not download it.
const AdminConsole = lazy(() => import('./admin/AdminConsole'));

/**
 * The storefront, except when Microsoft Entra is returning from a sign-in: its registered redirect address is `/`, and
 * only the demo (which started the sign-in) handles the response and goes back to the page that asked.
 */
function Home() {
  const signInResponse = /[#&](code|error)=/.test(window.location.hash) && authConfigFromEnv(import.meta.env) !== null;
  return signInResponse ? <App /> : <Storefront />;
}

/** Every page of the web app. /welcome/ is the static landing page, served before this app (nginx and Vite). */
export function AppRoutes() {
  return <Routes>
    <Route path="/signup" element={<SignupPage />} />
    <Route path="/admin/*" element={<Suspense fallback={<p className="admin-loading" role="status">Loading the console…</p>}><AdminConsole /></Suspense>} />
    <Route path="/demo" element={<App />} />
    {/* `/` and every unknown path show the sample storefront. */}
    <Route path="*" element={<Home />} />
  </Routes>;
}
