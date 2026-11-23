import { Link, Navigate, Outlet, useLocation } from 'react-router-dom'
import { ShieldAlert, ArrowLeft, LogOut } from 'lucide-react'
import { clearSession, currentUser, getSession, landingPathFor, userPermissions } from '../../auth/session'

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

  if (!session) {
    if (location.pathname === '/') {
      return <Navigate to="/login" replace />
    }
    const from = `${location.pathname}${location.search}`
    return <Navigate to={`/login?from=${encodeURIComponent(from)}`} replace />
  }

  const user = currentUser()
  const perms = userPermissions()

  // Match current route against permission rules
  const matchedRule = ROUTE_PERMISSIONS.find((r) => location.pathname === r.prefix || location.pathname.startsWith(`${r.prefix}/`))
  if (matchedRule) {
    const hasRequired = matchedRule.permissions.some((p) => perms.has(p))
    if (!hasRequired) {
      const homePath = landingPathFor(user)
      const roleDisplay = user?.role_labels?.join(', ') || user?.roles?.join(', ') || 'No Assigned Role'
      return (
        <div className="min-h-screen bg-slate-900 flex items-center justify-center p-4">
          <div className="max-w-md w-full bg-slate-800 border border-slate-700 rounded-xl p-6 sm:p-8 text-center shadow-xl">
            <div className="w-14 h-14 mx-auto rounded-full bg-amber-500/10 border border-amber-500/30 flex items-center justify-center text-amber-400 mb-4">
              <ShieldAlert className="w-7 h-7" aria-hidden="true" />
            </div>
            <h1 className="text-xl font-bold text-white mb-2">Access Restricted (403)</h1>
            <p className="text-slate-300 text-sm mb-4">
              Your assigned role does not permit access to <strong>{matchedRule.label}</strong>.
            </p>
            <div className="bg-slate-900/80 rounded-lg p-3 text-xs text-left mb-6 border border-slate-800 space-y-1">
              <div><span className="text-slate-400">User:</span> <span className="text-white font-medium">{user?.full_name || user?.email}</span></div>
              <div><span className="text-slate-400">Current Role:</span> <span className="text-emerald-400 font-semibold">{roleDisplay}</span></div>
              <div><span className="text-slate-400">Required:</span> <span className="text-slate-300 font-mono">{matchedRule.permissions.join(' or ')}</span></div>
            </div>
            <div className="flex flex-col sm:flex-row gap-3 justify-center">
              <Link
                to={homePath}
                className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium text-xs transition-colors"
              >
                <ArrowLeft className="w-4 h-4" />
                Return to My Workspace
              </Link>
              <button
                type="button"
                onClick={() => {
                  clearSession()
                  window.location.href = '/login'
                }}
                className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-slate-700 hover:bg-slate-600 text-slate-200 text-xs transition-colors"
              >
                <LogOut className="w-4 h-4" />
                Sign Out
              </button>
            </div>
          </div>
        </div>
      )
    }
  }

  return <Outlet />
}

export default RequireAuth
