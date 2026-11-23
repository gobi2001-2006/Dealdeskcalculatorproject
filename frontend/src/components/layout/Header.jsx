import { useLocation, Link, useNavigate } from 'react-router-dom'
import { Menu, Plus, User, LogOut } from 'lucide-react'
import { canEditConfigurator, clearSession, currentUser } from '../../auth/session'

const ROUTE_TITLES = {
  '/': 'Product Catalogue',
  '/dashboard': 'Product Catalogue',
  '/masters': 'Product Catalogue',
  '/masters/catalogue': 'Product Catalogue',
  '/catalogue': 'Product Catalogue',
  '/packs': 'Pack Builder',
  '/masters/packs': 'Pack Builder',
  '/rate-cards': 'Rate Card & Masters',
  '/rate-card': 'Rate Card & Masters',
  '/masters/rate-cards': 'Rate Card & Masters',
  '/proposals/import': 'Import from HubSpot',
  '/calculator': 'Proposal Calculator',
  '/pricing-discounts': 'Pricing & Discounts',
  '/pricing': 'Pricing & Discounts',
  '/proposals/content': 'Proposal Content',
  '/proposals': 'Proposal Summary',
  '/proposal-summary': 'Proposal Summary',
  '/proposals/review': 'Review & Submit',
  '/proposals/review-submit': 'Review & Submit',
  '/approvals': 'Approvals & Governance',
  '/admin': 'Administration',
}

export function Header({ onMenuClick }) {
  const location = useLocation()
  const navigate = useNavigate()
  const currentTitle = ROUTE_TITLES[location.pathname] || 'Deal Desk'
  const user = currentUser()
  const roleDisplay = user?.role_labels?.join(', ') || user?.roles?.join(', ') || 'Guest'

  const handleLogout = () => {
    clearSession()
    navigate('/login')
  }

  return (
    <header className="h-16 bg-white border-b border-slate-200 px-4 sm:px-6 flex items-center justify-between sticky top-0 z-30">
      {/* Left section: mobile hamburger & breadcrumbs */}
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onMenuClick}
          className="lg:hidden p-2 rounded-lg text-slate-600 hover:text-slate-900 hover:bg-slate-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-600"
          aria-label="Open navigation sidebar"
        >
          <Menu className="w-5 h-5" aria-hidden="true" />
        </button>

        <div className="flex items-center gap-2">
          <span className="text-[11px] font-medium text-slate-500 hidden sm:inline">
            Deal Desk
          </span>
          <span className="text-slate-300 hidden sm:inline">/</span>
          <span className="text-[13px] font-semibold text-slate-900">
            {currentTitle}
          </span>
        </div>
      </div>

      {/* Right section: CTA, user avatar, logout */}
      <div className="flex items-center gap-3 sm:gap-4">
        {canEditConfigurator() && (
          <Link
            to="/proposals/import"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-medium bg-emerald-700 hover:bg-emerald-800 text-white transition-colors shadow-2xs focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-600"
          >
            <Plus className="w-3.5 h-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">New Proposal</span>
          </Link>
        )}

        <div className="flex items-center gap-2 pl-2 border-l border-slate-200">
          <div className="w-8 h-8 rounded-full bg-slate-100 border border-slate-200 flex items-center justify-center text-slate-600">
            <User className="w-4 h-4" aria-hidden="true" />
          </div>
          <div className="hidden md:block text-left">
            <div className="text-[11px] font-medium text-slate-800 leading-tight">
              {user?.full_name || user?.email || 'Logged In'}
            </div>
            <div className="text-[10px] text-slate-500 leading-tight">
              {roleDisplay}
            </div>
          </div>
          <button
            type="button"
            onClick={handleLogout}
            title="Sign Out"
            className="ml-2 p-1.5 text-slate-400 hover:text-rose-600 hover:bg-slate-100 rounded-lg transition-colors"
            aria-label="Sign Out"
          >
            <LogOut className="w-4 h-4" />
          </button>
        </div>
      </div>
    </header>
  )
}

export default Header
