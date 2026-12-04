import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Check, Circle, Eye, EyeOff } from 'lucide-react'
import { AdrenalinLogo } from './AdrenalinLogo'
import { BRAND_RING } from '../../components/brand/brandColors'
import { acceptInvitation, verifyInvitation } from '../../api/authApi'
import './LoginPage.css'

const INVALID_INVITE_MESSAGE =
  'This invitation link is invalid or has expired. Please contact your administrator and request a new invitation.'

function readTokenFromHash() {
  if (typeof window === 'undefined') return ''
  const raw = window.location.hash || ''
  if (!raw || raw === '#') return ''
  const params = new URLSearchParams(raw.replace(/^#/, ''))
  return (params.get('token') || '').trim()
}

function utf8ByteLength(value) {
  return new TextEncoder().encode(value).length
}

function requestErrorMessage(error, fallback) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (!error?.response) return 'Cannot reach the Deal Desk server. Check your connection and try again.'
  return fallback
}

export function SetPasswordPage() {
  const navigate = useNavigate()
  const ids = useId()
  const [token] = useState(() => readTokenFromHash())

  const [verifying, setVerifying] = useState(Boolean(token))
  const [invitee, setInvitee] = useState(null)
  const [invalidMessage, setInvalidMessage] = useState(token ? '' : INVALID_INVITE_MESSAGE)

  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirm, setShowConfirm] = useState(false)
  const [fieldErrors, setFieldErrors] = useState({})
  const [formError, setFormError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)
  const passwordRef = useRef(null)

  useEffect(() => {
    if (typeof window !== 'undefined' && window.location.hash) {
      window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
    }
    if (!token) {
      setVerifying(false)
      setInvalidMessage(INVALID_INVITE_MESSAGE)
      return undefined
    }

    let active = true
    setVerifying(true)
    setInvalidMessage('')
    verifyInvitation(token)
      .then((data) => {
        if (!active) return
        setInvitee(data)
        setVerifying(false)
        setTimeout(() => passwordRef.current?.focus(), 0)
      })
      .catch((error) => {
        if (!active) return
        setVerifying(false)
        setInvalidMessage(
          error?.response?.status === 429
            ? requestErrorMessage(error, INVALID_INVITE_MESSAGE)
            : INVALID_INVITE_MESSAGE,
        )
      })

    return () => {
      active = false
    }
  }, [token])

  const rules = useMemo(() => {
    const emailNorm = (invitee?.email || '').trim().toLowerCase()
    const trimmed = password.trim()
    const bytes = utf8ByteLength(password)
    return [
      { key: 'minLength', label: 'Minimum 10 characters', met: password.length >= 10 },
      { key: 'maxBytes', label: 'Maximum 72 UTF-8 bytes', met: password.length > 0 && bytes <= 72 },
      { key: 'notBlank', label: 'Password cannot be blank', met: trimmed.length > 0 },
      {
        key: 'notEmail',
        label: 'Password cannot be the same as the email address',
        met: password.length > 0 && (!emailNorm || trimmed.toLowerCase() !== emailNorm),
      },
      {
        key: 'matches',
        label: 'Both password fields must match',
        met: password.length > 0 && confirmPassword.length > 0 && password === confirmPassword,
      },
    ]
  }, [password, confirmPassword, invitee])

  const validate = () => {
    const errors = {}
    const bytes = utf8ByteLength(password)
    const emailNorm = (invitee?.email || '').trim().toLowerCase()

    if (!password || !password.trim()) {
      errors.password = 'Password cannot be blank.'
    } else if (password.length < 10) {
      errors.password = 'Password must be at least 10 characters long.'
    } else if (bytes > 72) {
      errors.password = 'Password must not exceed 72 UTF-8 bytes.'
    } else if (emailNorm && password.trim().toLowerCase() === emailNorm) {
      errors.password = 'Password cannot be the same as your email address.'
    }

    if (!confirmPassword) {
      errors.confirmPassword = 'Confirm your password.'
    } else if (password !== confirmPassword) {
      errors.confirmPassword = 'Passwords do not match.'
    }

    setFieldErrors(errors)
    return Object.keys(errors).length === 0
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (submittingRef.current || !invitee) return
    setFormError('')
    if (!validate()) return

    submittingRef.current = true
    setSubmitting(true)
    try {
      const result = await acceptInvitation({ token, password })
      const targetEmail = result?.email || invitee.email
      const successNotice = result?.message || 'Password created. Please sign in.'
      setPassword('')
      setConfirmPassword('')
      navigate('/login', {
        replace: true,
        state: {
          prefillEmail: targetEmail,
          notice: successNotice,
        },
      })
    } catch (error) {
      const msg = requestErrorMessage(error, 'Could not create password. Please try again.')
      if (msg === INVALID_INVITE_MESSAGE) {
        setInvalidMessage(INVALID_INVITE_MESSAGE)
        setInvitee(null)
      } else {
        setFormError(msg)
      }
      setPassword('')
      setConfirmPassword('')
    } finally {
      submittingRef.current = false
      setSubmitting(false)
    }
  }

  const passwordErrorId = `${ids}-password-error`
  const confirmErrorId = `${ids}-confirm-error`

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

          {verifying && (
            <div role="status" aria-live="polite">
              <h1 className="login-box__title">Welcome to Deal Desk</h1>
              <p className="login-box__sub">Verifying your invitation…</p>
            </div>
          )}

          {!verifying && invalidMessage && (
            <div>
              <h1 className="login-box__title">Invitation unavailable</h1>
              <p className="login-box__sub">Your account setup link could not be verified.</p>
              <div className="login-alert login-alert--error" role="alert">
                {invalidMessage}
              </div>
              <Link to="/login" className="login-btn login-btn--primary login-btn-link">
                Back to sign in
              </Link>
            </div>
          )}

          {!verifying && !invalidMessage && invitee && (
            <div>
              <h1 className="login-box__title">Welcome to Adrenalin Deal Desk</h1>
              <p className="login-box__sub">Create a password to finish setting up your account.</p>

              {formError && (
                <div className="login-alert login-alert--error" role="alert">
                  {formError}
                </div>
              )}

              <div className="login-readonly" aria-label="Invited account details">
                <div className="login-readonly__row">
                  <span className="login-readonly__label">Name</span>
                  <span className="login-readonly__value">{invitee.full_name}</span>
                </div>
                <div className="login-readonly__row">
                  <label htmlFor={`${ids}-email`} className="login-readonly__label">Registered email</label>
                  <input
                    id={`${ids}-email`}
                    type="email"
                    readOnly
                    aria-readonly="true"
                    value={invitee.email}
                    className="login-readonly__input"
                  />
                </div>
              </div>

              <form onSubmit={handleSubmit} noValidate aria-label="Set up password">
                <div className="login-field">
                  <label htmlFor={`${ids}-password`}>New password</label>
                  <div className="login-password">
                    <input
                      ref={passwordRef}
                      id={`${ids}-password`}
                      type={showPassword ? 'text' : 'password'}
                      name="password"
                      autoComplete="new-password"
                      placeholder="Create a strong password"
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value)
                        if (fieldErrors.password) setFieldErrors((prev) => ({ ...prev, password: undefined }))
                      }}
                      aria-invalid={Boolean(fieldErrors.password)}
                      aria-describedby={fieldErrors.password ? passwordErrorId : undefined}
                      required
                      disabled={submitting}
                    />
                    <button
                      type="button"
                      className="login-password__toggle"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                      aria-pressed={showPassword}
                      disabled={submitting}
                    >
                      {showPassword ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
                    </button>
                  </div>
                  {fieldErrors.password && (
                    <span className="login-field__error" id={passwordErrorId}>
                      {fieldErrors.password}
                    </span>
                  )}
                </div>

                <div className="login-field">
                  <label htmlFor={`${ids}-confirm`}>Confirm password</label>
                  <div className="login-password">
                    <input
                      id={`${ids}-confirm`}
                      type={showConfirm ? 'text' : 'password'}
                      name="confirmPassword"
                      autoComplete="new-password"
                      placeholder="Re-enter your password"
                      value={confirmPassword}
                      onChange={(e) => {
                        setConfirmPassword(e.target.value)
                        if (fieldErrors.confirmPassword) {
                          setFieldErrors((prev) => ({ ...prev, confirmPassword: undefined }))
                        }
                      }}
                      aria-invalid={Boolean(fieldErrors.confirmPassword)}
                      aria-describedby={fieldErrors.confirmPassword ? confirmErrorId : undefined}
                      required
                      disabled={submitting}
                    />
                    <button
                      type="button"
                      className="login-password__toggle"
                      onClick={() => setShowConfirm((v) => !v)}
                      aria-label={showConfirm ? 'Hide confirm password' : 'Show confirm password'}
                      aria-pressed={showConfirm}
                      disabled={submitting}
                    >
                      {showConfirm ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
                    </button>
                  </div>
                  {fieldErrors.confirmPassword && (
                    <span className="login-field__error" id={confirmErrorId}>
                      {fieldErrors.confirmPassword}
                    </span>
                  )}
                </div>

                <ul className="login-reqs" aria-label="Password requirements">
                  {rules.map((rule) => (
                    <li key={rule.key} className={`login-req ${rule.met ? 'login-req--met' : ''}`}>
                      {rule.met ? (
                        <Check size={14} aria-hidden="true" />
                      ) : (
                        <Circle size={14} aria-hidden="true" />
                      )}
                      <span>{rule.label}</span>
                    </li>
                  ))}
                </ul>

                <button type="submit" className="login-btn login-btn--primary" disabled={submitting} aria-busy={submitting}>
                  {submitting ? (
                    <>
                      <span className="login-spinner" aria-hidden="true" />
                      Creating password…
                    </>
                  ) : (
                    'Create password'
                  )}
                </button>
              </form>
            </div>
          )}
        </div>
      </main>
    </div>
  )
}

export default SetPasswordPage
