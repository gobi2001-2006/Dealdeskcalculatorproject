import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { LogOut, User } from 'lucide-react'
import { AdrenalinBrand } from '../../components/brand/AdrenalinBrand'
import { useProposal } from '../../context/ProposalContext'
import { clearSession, currentUser } from '../../auth/session'
import { logout } from '../../api/authApi'
import { getApprovalInbox } from '../../api/approvalsApi'

/**
 * Top navigation with two-tier hierarchy:
 * Main Navigation: Masters, Proposal, Approvals, Admin
 * Secondary Navigation Tabs (displayed when section is active):
 * - Masters: Product Catalog, Pack Builder, Rate Card & Masters
 * - Proposal: Proposal Configurator, Pricing & Discounts, Proposal Summary
 */
export function CatalogueTopNav({ activeSection = 'catalogue', isConnected = null, isDemo = false, awaitingMe = null }) {
  // Keep the open proposal when moving between the proposal pages (survives a browser refresh).
  const { clientInfo } = useProposal()
  const signedIn = currentUser()
  const [loadedCount, setLoadedCount] = useState(0)
  // The Approvals page passes its own count, which changes with each decision.
  const awaitingCount = awaitingMe ?? loadedCount

  useEffect(() => {
    let alive = true
    getApprovalInbox()
      .then((data) => {
        if (alive && data?.counts?.awaiting_me) {
          setLoadedCount(Number(data.counts.awaiting_me))
        } else if (alive) {
          setLoadedCount(0)
        }
      })
      .catch(() => {
        if (alive) setLoadedCount(0)
      })
    return () => {
      alive = false
    }
  }, [])
  // Sign out: tell the server (stateless), drop the session, and reload on the login page so no
  // proposal data stays in memory for the next person.
  const handleSignOut = async () => {
    try {
      await logout()
    } catch {
      /* the session is cleared locally either way */
    }
    clearSession()
    window.location.assign('/login')
  }
  const proposalQuery = clientInfo?.proposalId ? `?proposalId=${clientInfo.proposalId}` : ''

  const isMastersSection = [
    'catalogue',
    'packs',
    'rate-cards',
    'rate-card',
    'masters',
  ].includes(activeSection)

  const isProposalSection = [
    'hubspot',
    'import',
    'calculator',
    'configurator',
    'pricing',
    'discounts',
    'pricing-discounts',
    'content',
    'proposal-content',
    'proposals',
    'proposal-summary',
    'summary',
    'review',
    'review-submit',
    'proposal',
  ].includes(activeSection)

  const isApprovalsSection = ['approvals', 'approval'].includes(activeSection)
  const isAdminSection = ['admin'].includes(activeSection)

  const MASTERS_TABS = [
    {
      label: 'Product Catalog',
      to: '/catalogue',
      isActive: activeSection === 'catalogue',
    },
    {
      label: 'Pack Builder',
      to: '/packs',
      isActive: activeSection === 'packs',
    },
    {
      label: 'Rate Card & Masters',
      to: '/rate-cards',
      isActive: activeSection === 'rate-cards' || activeSection === 'rate-card',
      badge: 'Master',
    },
  ]

  const PROPOSAL_TABS = [
    {
      label: 'Import from HubSpot',
      to: `/proposals/import${proposalQuery}`,
      isActive: activeSection === 'hubspot' || activeSection === 'import',
    },
    {
      label: 'Proposal Configurator',
      to: `/calculator${proposalQuery}`,
      isActive: activeSection === 'calculator' || activeSection === 'configurator',
    },
    {
      label: 'Pricing & Discounts',
      to: `/pricing-discounts${proposalQuery}`,
      isActive:
        activeSection === 'pricing' ||
        activeSection === 'discounts' ||
        activeSection === 'pricing-discounts',
    },
    {
      label: 'Proposal Content',
      to: `/proposals/content${proposalQuery}`,
      isActive: activeSection === 'content' || activeSection === 'proposal-content',
    },
    {
      label: 'Proposal Summary',
      to: `/proposals${proposalQuery}`,
      isActive:
        activeSection === 'proposals' ||
        activeSection === 'proposal-summary' ||
        activeSection === 'summary',
    },
    {
      label: 'Review & Submit',
      to: `/proposals/review${proposalQuery}`,
      isActive: activeSection === 'review' || activeSection === 'review-submit',
    },
  ]

  return (
    <header className="bg-nav text-slate-700 shadow-nav relative z-30 shrink-0">
      <nav aria-label="Catalogue Top Navigation">
        {/* Tier 1: Main Navigation Bar */}
        <div className="px-4 sm:px-6 flex items-center justify-between h-14">
          {/* Brand/Logo Area */}
          <div className="flex items-center gap-6">
            <Link
              to="/catalogue"
              className="flex items-center gap-2.5 text-slate-900 transition-colors group"
              title="Deal Desk Home"
            >
              <AdrenalinBrand height={28} />
              <span className="hidden sm:block h-7 w-px bg-slate-200" aria-hidden="true" />
              <div className="hidden sm:block">
                <div className="text-[14px] font-display font-bold tracking-wider text-slate-900">
                  DEAL DESK
                </div>
                <div className="text-[10px] uppercase tracking-widest text-slate-500 font-medium leading-none">
                  Commercial Engine
                </div>
              </div>
            </Link>

            {/* Main Navigation Menu */}
            <div className="hidden md:flex items-center gap-1.5">
              {/* 1. Masters */}
              <Link
                to="/catalogue"
                className={`px-3.5 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                  isMastersSection
                    ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                    : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                }`}
                aria-current={isMastersSection ? 'page' : undefined}
              >
                <span>Masters</span>
              </Link>

              {/* 2. Proposal */}
              <Link
                to={`/calculator${proposalQuery}`}
                className={`px-3.5 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                  isProposalSection
                    ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                    : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                }`}
                aria-current={isProposalSection ? 'page' : undefined}
              >
                <span>Proposal</span>
              </Link>

              {/* 3. Approvals */}
              <Link
                to="/approvals"
                className={`px-3.5 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                  isApprovalsSection
                    ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                    : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                }`}
                aria-current={isApprovalsSection ? 'page' : undefined}
              >
                <span>Approvals</span>
                {awaitingCount > 0 && (
                  <span className="ml-1 px-1.5 py-0.2 text-[10px] font-bold rounded-full bg-secondary text-slate-900">
                    {awaitingCount}
                  </span>
                )}
              </Link>

              {/* 4. Admin */}
              <Link
                to="/admin"
                className={`px-3.5 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                  isAdminSection
                    ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                    : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                }`}
                aria-current={isAdminSection ? 'page' : undefined}
              >
                <span>Admin</span>
              </Link>
            </div>
          </div>

          {/* Right Section: Connection / DEMO DATA pill & Profile */}
          <div className="flex items-center gap-3">
            {isDemo ? (
              <div
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200"
                title="Sample data"
              >
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-600 animate-pulse" aria-hidden="true"></span>
                <span>DEMO DATA</span>
              </div>
            ) : isConnected === true ? (
              <div
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200"
                title="Connected"
              >
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-600 animate-pulse" aria-hidden="true"></span>
                <span>LIVE</span>
              </div>
            ) : isConnected === false ? (
              <div
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-rose-50 text-rose-700 border border-rose-200"
                title="Service unavailable"
              >
                <span className="w-1.5 h-1.5 rounded-full bg-rose-600" aria-hidden="true"></span>
                <span>OFFLINE / DISCONNECTED</span>
              </div>
            ) : null}

            <div className="flex items-center gap-2 pl-2 border-l border-slate-200 text-[12px] text-slate-700">
              <div className="w-7 h-7 rounded-full bg-slate-100 border border-slate-200 flex items-center justify-center text-primary-600">
                <User className="w-3.5 h-3.5" aria-hidden="true" />
              </div>
              {signedIn ? (
                <>
                  <span className="hidden sm:flex flex-col leading-tight" data-testid="signed-in-user">
                    <span className="font-semibold text-slate-900">{signedIn.full_name}</span>
                    {signedIn.role_labels?.length > 0 && (
                      <span className="text-[10px] text-slate-500">{signedIn.role_labels.join(', ')}</span>
                    )}
                  </span>
                  <button
                    type="button"
                    onClick={handleSignOut}
                    className="ml-1 inline-flex items-center gap-1 px-3 py-1 rounded-full text-[11px] font-bold text-primary-600 border border-primary-600 hover:text-primary-400 hover:border-primary-400"
                    title="Sign out"
                  >
                    <LogOut className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Sign out</span>
                  </button>
                </>
              ) : (
                <span className="hidden sm:inline font-medium">Commercial Ops</span>
              )}
            </div>
          </div>
        </div>

        {/* Tier 2: Secondary Navigation Tabs for Masters */}
        {isMastersSection && (
          <div className="bg-white border-t border-slate-200 px-4 sm:px-6 pt-1 flex items-center justify-between">
            <div className="flex items-center gap-2 overflow-x-auto">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mr-1 hidden sm:inline">
                Masters:
              </span>
              {MASTERS_TABS.map((tab) => (
                <Link
                  key={tab.label}
                  to={tab.to}
                  className={`px-3 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                    tab.isActive
                      ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                      : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                  }`}
                  aria-current={tab.isActive ? 'page' : undefined}
                >
                  <span>{tab.label}</span>
                  {tab.badge && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-500">
                      {tab.badge}
                    </span>
                  )}
                </Link>
              ))}
            </div>
          </div>
        )}

        {/* Tier 2: Secondary Navigation Tabs for Proposal */}
        {isProposalSection && (
          <div className="bg-white border-t border-slate-200 px-4 sm:px-6 pt-1 flex items-center justify-between">
            <div className="flex items-center gap-2 overflow-x-auto">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mr-1 hidden sm:inline">
                Proposal:
              </span>
              {PROPOSAL_TABS.map((tab) => (
                <Link
                  key={tab.label}
                  to={tab.to}
                  className={`px-3 py-1.5 text-[13px] transition-colors flex items-center gap-1.5 whitespace-nowrap ${
                    tab.isActive
                      ? 'text-primary-600 border-b-[3px] border-secondary font-bold'
                      : 'text-slate-700 border-b-[3px] border-transparent hover:text-primary-400'
                  }`}
                  aria-current={tab.isActive ? 'page' : undefined}
                >
                  <span>{tab.label}</span>
                </Link>
              ))}
            </div>
          </div>
        )}
      </nav>
    </header>
  )
}

export default CatalogueTopNav
