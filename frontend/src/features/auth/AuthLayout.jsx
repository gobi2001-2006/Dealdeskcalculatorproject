import { AdrenalinLogo } from './AdrenalinLogo'
import { BRAND_RING } from '../../components/brand/brandColors'
import './LoginPage.css'

/**
 * Shared split-panel auth layout matching LoginPage and SetPasswordPage.
 */
export function AuthLayout({ children }) {
  return (
    <div className="login-page">
      <aside className="login-art" aria-hidden="false">
        <svg className="login-art__bg" viewBox="0 0 600 800" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
          <g fill="none" strokeWidth="34" opacity="0.32">
            <path d="M247 347 A250 250 0 0 1 601 347" stroke={BRAND_RING.top} />
            <path d="M601 347 A250 250 0 0 1 601 701" stroke={BRAND_RING.right} />
            <path d="M601 701 A250 250 0 0 1 247 701" stroke={BRAND_RING.bottom} />
            <path d="M247 701 A250 250 0 0 1 247 347" stroke={BRAND_RING.left} />
          </g>
          <g stroke="#1e293b" strokeWidth="1" fill="none">
            <path d="M0 200 H600" />
            <path d="M0 260 H600" />
            <path d="M0 320 H600" />
          </g>
        </svg>
        <span className="login-art__spectrum" aria-hidden="true" />
        <AdrenalinLogo onDark height={28} className="login-art__logo" />
        <div className="login-art__copy">
          <h2>
            One desk for every deal —<br />
            from HubSpot to signed proposal.
          </h2>
          <p>
            Configure pricing across countries, build the proposal narrative, and route discount and final approvals
            to the right Business Head, Legal and CFO — with every decision on record.
          </p>
        </div>
        <div className="login-art__foot">Internal use only · Adrenalin Deal Desk</div>
      </aside>

      <main className="login-form-panel">
        <div className="login-box">
          <AdrenalinLogo height={34} className="login-box__logo" />
          {children}
        </div>
      </main>
    </div>
  )
}
