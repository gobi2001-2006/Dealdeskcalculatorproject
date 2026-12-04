import { useEffect, useState } from 'react'
import { Link, Navigate, Outlet, useLocation } from 'react-router-dom'
import { ShieldAlert, ArrowLeft, LogOut } from 'lucide-react'
import { getCurrentUser } from '../../api/authApi'
import { clearSession, currentUser, getSession, landingPathFor, updateSessionUser, userPermissions } from '../../auth/session'

const ROUTE_PERMISSIONS = [
  { prefix: '/admin', permissions: ['admin.users', 'admin.roles', 'admin.workflow', 'admin.notifications'], label: 'Administration' },
  { prefix: '/proposals/import', permissions: ['proposal.view', 'proposal.import_hubspot'], label: 'HubSpot Deal Import' },
  { prefix: '/catalogue', permissions: ['proposal.view', 'admin.masters'], label: 'Product Catalogue' },
  { prefix: '/packs', permissions: ['proposal.view', 'admin.masters'], label: 'Pack Builder' },
  { prefix: '/rate-cards', permissions: ['proposal.view', 'admin.masters'], label: 'Rate Cards & Masters' },
  { prefix: '/rate-card', permissions: ['proposal.view', 'admin.masters'], label: 'Rate Cards & Masters' },
  { prefix: '/calculator', permissions: ['proposal.view'], label: 'Proposal Calculator' },
  { prefix: '/pricing-discounts', permissions: ['proposal.view'], label: 'Pricing & Discounts' },
  { prefix: '/pricing', permissions: ['proposal.view'], label: 'Pricing & Discounts' },
  { prefix: '/proposals/content', permissions: ['proposal.view'], label: 'Proposal Content' },
  { prefix: '/proposals/review', permissions: ['proposal.view'], label: 'Review & Submit' },
  { prefix: '/proposals', permissions: ['proposal.view'], label: 'Proposals' },
  { prefix: '/proposal-summary', permissions: ['proposal.view'], label: 'Proposal Summary' },
  { prefix: '/approvals', permissions: ['proposal.view', 'approval.line_discount', 'approval.proposal_discount', 'approval.final_l1', 'approval.final_l2_legal', 'approval.final_l2_cfo', 'approval.view_history'], label: 'Approvals & Governance' },
]

function AccessRestricted({ user, message, requiredPermissions }) {
  const homePath = landingPathFor(user)
  const canReturnHome = homePath !== '/unauthorized'
  const roleDisplay = user?.role_labels?.join(', ') || user?.roles?.join(', ') || 'No Assigned Role'

  return (
    <div className="min-h-screen bg-white flex items-center justify-center p-4">
      <div className="max-w-md w-full bg-slate-100 border border-slate-200 rounded-xl p-6 sm:p-8 text-center shadow-xl">
        <div className="w-14 h-14 mx-auto rounded-full bg-amber-500/10 border border-amber-500/30 flex items-center justify-center text-amber-600 mb-4">
          <ShieldAlert className="w-7 h-7" aria-hidden="true" />
        </div>
        <h1 className="text-xl font-bold text-slate-900 mb-2">Access Restricted (403)</h1>
        <p className="text-slate-500 text-sm mb-4">{message}</p>
        <div className="bg-slate-50 rounded-lg p-3 text-xs text-left mb-6 border border-slate-200 space-y-1">
          <div><span className="text-slate-500">User:</span> <span className="text-slate-900 font-medium">{user?.full_name || user?.email}</span></div>
          <div><span className="text-slate-500">Current Role:</span> <span className="text-emerald-600 font-semibold">{roleDisplay}</span></div>
          {requiredPermissions?.length > 0 && (
            <div><span className="text-slate-500">Required:</span> <span className="text-slate-500 font-mono">{requiredPermissions.join(' or ')}</span></div>
          )}
        </div>
        <div className="flex flex-col sm:flex-row gap-3 justify-center">
          {canReturnHome && (
            <Link
              to={homePath}
              className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-full bg-primary-600 hover:bg-primary-400 text-white font-bold text-xs transition-colors"
            >
              <ArrowLeft className="w-4 h-4" />
              Return to My Workspace
            </Link>
          )}
          <button
            type="button"
            onClick={() => {
              clearSession()
              window.location.href = '/login'
            }}
            className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-slate-100 hover:bg-slate-100 text-slate-500 text-xs transition-colors"
          >
            <LogOut className="w-4 h-4" />
            Sign Out
          </button>
        </div>
      </div>
    </div>
  )
}

/**
 * Route guard for every application page.
 *  - Signed in (valid token): checks route permissions.
 *  - Lacks required permission: displays clean 403 Access Denied.
 *  - Root path ('/'): redirects directly to landing page or /login.
 *  - Unauthenticated: redirects to /login?from=..., preserving return path.
 */
export function RequireAuth() {
  const location = useLocation()
  const session = getSession()
  const token = session?.token
  const [, setRefreshed] = useState(0)

  // The stored permissions date from sign-in; an Admin may have changed the role since.
  useEffect(() => {
    if (!token) return undefined
    let alive = true
    getCurrentUser()
      .then((user) => {
        if (!alive || !Array.isArray(user?.permissions)) return
        updateSessionUser(user)
        setRefreshed((n) => n + 1)
      })
      .catch(() => {
        /* keep the stored permissions; the server checks every call anyway */
      })
    return () => {
      alive = false
    }
  }, [token])

  if (!session) {
    if (location.pathname === '/') {
      return <Navigate to="/login" replace />
    }
    const from = `${location.pathname}${location.search}`
    return <Navigate to={`/login?from=${encodeURIComponent(from)}`} replace />
  }

  const user = currentUser()
  const perms = userPermissions()
  const homePath = landingPathFor(user)

  if (location.pathname === '/') {
    return <Navigate to={homePath} replace />
  }

  if (perms.size === 0 || location.pathname === '/unauthorized') {
    return (
      <AccessRestricted
        user={user}
        message="Your account does not currently have any workspace permissions assigned. Contact an administrator or sign out."
      />
    )
  }

  // Match current route against permission rules
  const matchedRule = ROUTE_PERMISSIONS.find((r) => location.pathname === r.prefix || location.pathname.startsWith(`${r.prefix}/`))
  if (matchedRule) {
    const hasRequired = matchedRule.permissions.some((p) => perms.has(p))
    if (!hasRequired) {
      return (
        <AccessRestricted
          user={user}
          message={<>Your assigned role does not permit access to <strong>{matchedRule.label}</strong>.</>}
          requiredPermissions={matchedRule.permissions}
        />
      )
    }
  }

  // Pages read the permissions while rendering, so a change must mount them again.
  return <Outlet key={[...perms].sort().join()} />
}

export default RequireAuth
