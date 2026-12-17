import { lazy, Suspense } from 'react';
import { Route, Routes } from 'react-router';
import App from './App';
import SignupPage from './signup/SignupPage';

// The console is loaded only when /admin is opened, so the demo and sign-up pages do not download it.
const AdminConsole = lazy(() => import('./admin/AdminConsole'));

/** Every page of the web app. /welcome/ is the static landing page, served before this app (nginx and Vite). */
export function AppRoutes() {
  return <Routes>
    <Route path="/signup" element={<SignupPage />} />
    <Route path="/admin/*" element={<Suspense fallback={<p className="admin-loading" role="status">Loading the console…</p>}><AdminConsole /></Suspense>} />
    {/* As before the router: every other path shows the demo. */}
    <Route path="*" element={<App />} />
  </Routes>;
}
