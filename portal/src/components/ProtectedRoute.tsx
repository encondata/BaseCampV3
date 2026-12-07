import type { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';
import { canManageLearning } from '../lib/access';
import { appOn, type PortalApp } from '../lib/systemStatus';
import { useSystemStatus } from '../lib/systemStatusContext';
import ForceChangePassword from './ForceChangePassword';

/** `fallback`: where an account below `minRank` is sent instead of the
 *  No access page (a page it may still read, e.g. the templates list).
 *  `learningManager`: the Learning pages' gate — learning:view or a global
 *  wiki:delete (canManageLearning), not a plain resource check.
 *  `globalOnly`: staff pages a client or partner login must not open by URL
 *  either (the nav already hides them; NavItem's flag of the same name).
 *  `app`: an optional app's pages (NavItem's flag of the same name). While
 *  the environment doesn't run it, nothing renders until the status loads,
 *  then the user is sent home. */
export default function ProtectedRoute({
  children, resource, minRank, fallback, learningManager, globalOnly, app,
}: {
  children: ReactNode; resource?: string; minRank?: number; fallback?: string;
  learningManager?: boolean; globalOnly?: boolean; app?: PortalApp;
}) {
  const { status, mustChangePassword, can, maxRank, scope } = useAuth();
  const { status: system, loaded: systemLoaded } = useSystemStatus();
  const location = useLocation();

  if (app && !appOn(system, app)) {
    return systemLoaded ? <Navigate to="/" replace /> : null;
  }
  if (status === 'loading') {
    return null; // session restore in flight — brief, no flash of login page
  }
  if (status === 'anon') {
    // preserve where the user was headed; Login sends them back after auth
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  if (mustChangePassword) {
    // temp-password accounts set their own password before anything else
    return <ForceChangePassword />;
  }
  if (globalOnly && !(scope?.global ?? true)) {
    return (
      <div className="portal-page">
        <div className="eyebrow">Access control</div>
        <h1 className="page-title">No access</h1>
        <p className="page-hint">You don&apos;t have permission to view this page.</p>
      </div>
    );
  }
  if (learningManager && !canManageLearning({ can, isGlobal: scope?.global ?? true })) {
    return (
      <div className="portal-page">
        <div className="eyebrow">Access control</div>
        <h1 className="page-title">No access</h1>
        <p className="page-hint">You don&apos;t have permission to view this page.</p>
      </div>
    );
  }
  if (resource && !can(resource, 'view')) {
    return (
      <div className="portal-page">
        <div className="eyebrow">Access control</div>
        <h1 className="page-title">No access</h1>
        <p className="page-hint">You don&apos;t have permission to view this page.</p>
      </div>
    );
  }
  if (minRank !== undefined && maxRank < minRank) {
    if (fallback) return <Navigate to={fallback} replace />;
    return (
      <div className="portal-page">
        <div className="eyebrow">Access control</div>
        <h1 className="page-title">No access</h1>
        <p className="page-hint">You don&apos;t have permission to view this page.</p>
      </div>
    );
  }
  return <>{children}</>;
}
