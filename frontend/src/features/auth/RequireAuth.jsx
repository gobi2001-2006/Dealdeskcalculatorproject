import { useEffect, useState } from 'react'
import { Link, Navigate, Outlet, useLocation } from 'react-router-dom'
import { ShieldAlert, ArrowLeft, LogOut, Copy, Check, Lock, Mail, Send } from 'lucide-react'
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

// Readable names for permission codes (display only; the server still checks the codes).
const PERMISSION_LABELS = {
  'proposal.view': 'View proposals & pricing',
  'proposal.import_hubspot': 'Import deal from HubSpot',
  'admin.users': 'Manage users',
  'admin.roles': 'Manage roles & permissions',
  'admin.workflow': 'Manage approval workflow',
  'admin.notifications': 'Manage email notifications',
  'admin.masters': 'Manage masters & configuration',
  'approval.line_discount': 'Approve line-level discount breach',
  'approval.proposal_discount': 'Approve proposal-level discount breach',
  'approval.final_l1': 'Final approval — Level 1',
  'approval.final_l2_legal': 'Final approval — Level 2 (Legal)',
  'approval.final_l2_cfo': 'Final approval — Level 2 (CFO)',
  'approval.view_history': 'View approval history',
}

/** Areas of the app the user CAN open, derived from the same route rules (one link per area). */
function accessibleAreas(perms) {
  const seen = new Set()
  return ROUTE_PERMISSIONS.filter((r) => {
    if (seen.has(r.label) || !r.permissions.some((p) => perms.has(p))) return false
    seen.add(r.label)
    return true
  })
}

// Section each area belongs to (matches the top navigation groups).
function areaGroup(prefix) {
  if (['/catalogue', '/packs', '/rate-cards', '/rate-card'].includes(prefix)) return 'Masters'
  if (prefix === '/approvals') return 'Approvals'
  if (prefix === '/admin') return 'Admin'
  return 'Proposal'
}

function initialsOf(user) {
  return (user?.full_name || user?.email || '?').split(/\s+/).map((p) => p[0]).slice(0, 2).join('').toUpperCase()
}

function AccessRestricted({ user, message, requiredPermissions, areaLabel }) {
  const homePath = landingPathFor(user)
  const canReturnHome = homePath !== '/unauthorized'
  const roleDisplay = user?.role_labels?.join(', ') || user?.roles?.join(', ') || 'No Assigned Role'
  const areas = accessibleAreas(userPermissions())
  const groups = ['Masters', 'Proposal', 'Approvals', 'Admin']
    .map((g) => ({ name: g, items: areas.filter((a) => areaGroup(a.prefix) === g) }))
    .filter((g) => g.items.length > 0)
  const [showRequest, setShowRequest] = useState(false)
  const [reason, setReason] = useState('')
  const [copied, setCopied] = useState(false)
  const page = window.location.pathname

  const subject = `Deal Desk access request${areaLabel ? ` — ${areaLabel}` : ''}`
  const requestText = [
    'Hello Admin,',
    '',
    `Please review my access${areaLabel ? ` to ${areaLabel}` : ''} in Deal Desk.`,
    '',
    `User: ${user?.full_name || ''} (${user?.email || ''})`,
    `Current role: ${roleDisplay}`,
    `Page: ${page}`,
    requiredPermissions?.length ? `Needs one of: ${requiredPermissions.map((p) => PERMISSION_LABELS[p] || p).join(', ')}` : '',
    reason.trim() ? `\nReason: ${reason.trim()}` : '',
    '',
    'Thank you.',
  ].filter((l, i, arr) => l !== '' || arr[i - 1] !== '').join('\n')

  async function copyRequest() {
    try {
      await navigator.clipboard.writeText(requestText)
      setCopied(true)
      setTimeout(() => setCopied(false), 2500)
    } catch {
      setCopied(false)
    }
  }

  const mailto = `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(requestText)}`

  return (
    <div className="min-h-screen bg-slate-100 flex items-center justify-center p-4">
      <div className="w-full max-w-5xl grid md:grid-cols-[2fr_3fr] rounded-2xl overflow-hidden shadow-2xl border border-slate-200 bg-white">
        {/* Left: visual and context */}
        <div className="relative bg-[#0B1528] text-white p-8 flex flex-col justify-between gap-8 overflow-hidden">
          <div className="absolute -right-16 -top-16 w-56 h-56 rounded-full bg-amber-500/10" aria-hidden="true" />
          <div className="absolute -left-10 -bottom-10 w-40 h-40 rounded-full bg-primary-600/20" aria-hidden="true" />
          <div className="relative">
            <div className="w-16 h-16 rounded-2xl bg-amber-500/15 border border-amber-400/40 flex items-center justify-center text-amber-300">
              <ShieldAlert className="w-8 h-8" aria-hidden="true" />
            </div>
            <div className="mt-6 text-6xl font-black tracking-tight text-white/90">403</div>
            <div className="mt-1 text-[11px] uppercase tracking-[0.2em] text-slate-400">Restricted area</div>
          </div>

          <div className="relative space-y-3">
            {areaLabel && (
              <div className="rounded-xl bg-white/5 border border-white/10 p-4 text-xs">
                <div className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">You tried to open</div>
                <div className="flex items-center gap-2 text-white font-semibold">
                  <Lock className="w-3.5 h-3.5 text-amber-300" aria-hidden="true" />
                  {areaLabel}
                </div>
                <div className="font-mono text-[10px] text-slate-500 mt-0.5">{page}</div>
              </div>
            )}
            <div className="rounded-xl bg-white/5 border border-white/10 p-4 text-xs flex items-center gap-3">
              <span className="w-9 h-9 rounded-full bg-white/10 flex items-center justify-center font-bold">{initialsOf(user)}</span>
              <div className="min-w-0">
                <div className="font-semibold text-white truncate">{user?.full_name || user?.email}</div>
                <div className="text-emerald-300">{roleDisplay}</div>
              </div>
            </div>
          </div>
        </div>

        {/* Right: explanation and next steps */}
        <div className="p-6 sm:p-8 flex flex-col gap-5">
          <div>
            <h1 className="text-2xl font-bold text-slate-900">Access Restricted (403)</h1>
            <p className="text-slate-500 text-sm mt-2">{message}</p>
          </div>

          {requiredPermissions?.length > 0 && (
            <div>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">Any one of these permissions opens it</div>
              <ul className="grid sm:grid-cols-2 gap-2">
                {requiredPermissions.map((p) => (
                  <li key={p} className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                    <div className="text-slate-800 font-medium">{PERMISSION_LABELS[p] || p}</div>
                    <div className="font-mono text-[10px] text-slate-400">{p}</div>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {groups.length > 0 && (
            <div>
              <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">Areas you can open</div>
              <div className="space-y-2">
                {groups.map((g) => (
                  <div key={g.name} className="flex flex-wrap items-center gap-2">
                    <span className="w-20 shrink-0 text-[11px] font-semibold text-slate-400">{g.name}</span>
                    {g.items.map((a) => (
                      <Link key={a.prefix} to={a.prefix} className="px-3 py-1 rounded-full border border-slate-200 text-xs text-slate-700 hover:border-primary-400 hover:text-primary-700 hover:bg-primary-50 transition-colors">
                        {a.label}
                      </Link>
                    ))}
                  </div>
                ))}
              </div>
            </div>
          )}

          {showRequest && (
            <div className="rounded-xl border border-primary-200 bg-primary-50/40 p-4 space-y-3" aria-label="Access request">
              <label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                Why do you need access? <span className="normal-case font-normal">(optional)</span>
                <textarea
                  rows={2}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="e.g. I review regional approvals and need to see the workflow settings."
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs normal-case tracking-normal font-normal text-slate-800 focus:outline-none focus:ring-2 focus:ring-primary-500/40"
                />
              </label>
              <div>
                <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1">Message preview</div>
                <pre className="whitespace-pre-wrap rounded-lg bg-white border border-slate-200 p-3 text-[11px] text-slate-700 font-sans max-h-40 overflow-auto">{requestText}</pre>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={copyRequest}
                  className="inline-flex items-center gap-2 px-3.5 py-2 rounded-full bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs font-semibold"
                >
                  {copied ? <Check className="w-4 h-4 text-emerald-600" /> : <Copy className="w-4 h-4" />}
                  {copied ? 'Copied' : 'Copy message'}
                </button>
                <a
                  href={mailto}
                  className="inline-flex items-center gap-2 px-3.5 py-2 rounded-full bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs font-semibold"
                >
                  <Mail className="w-4 h-4" />
                  Open in email
                </a>
              </div>
              <p className="text-[11px] text-slate-500">Send it to your Deal Desk Admin. Access changes apply the next time this page loads.</p>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3 pt-1 mt-auto">
            {canReturnHome && (
              <Link
                to={homePath}
                className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-full bg-primary-600 hover:bg-primary-700 text-white font-bold text-xs transition-colors"
              >
                <ArrowLeft className="w-4 h-4" />
                Return to My Workspace
              </Link>
            )}
            <button
              type="button"
              aria-expanded={showRequest}
              onClick={() => setShowRequest((v) => !v)}
              className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-full border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs font-semibold transition-colors"
            >
              <Send className="w-4 h-4" />
              {showRequest ? 'Hide request' : 'Request access'}
            </button>
            <button
              type="button"
              onClick={() => {
                clearSession()
                window.location.href = '/login'
              }}
              className="ml-auto inline-flex items-center justify-center gap-2 px-3 py-2.5 rounded-full text-slate-500 hover:text-slate-800 text-xs transition-colors"
            >
              <LogOut className="w-4 h-4" />
              Sign Out
            </button>
          </div>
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
          areaLabel={matchedRule.label}
        />
      )
    }
  }

  // Pages read the permissions while rendering, so a change must mount them again.
  return <Outlet key={[...perms].sort().join()} />
}

export default RequireAuth
