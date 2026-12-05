import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Check, Circle, Eye, EyeOff } from 'lucide-react'
import { confirmPasswordReset, verifyPasswordReset } from '../../api/authApi'
import { clearSession } from '../../auth/session'
import { AuthLayout } from './AuthLayout'
import {
  buildPasswordRules,
  readTokenFromHash,
  requestErrorMessage,
  scrubUrlHash,
  validatePasswordInputs,
} from './passwordUtils'
import './ResetPasswordPage.css'

const INVALID_RESET_MESSAGE =
  'This password reset link is invalid or has expired. Please request a new password reset.'

export function ResetPasswordPage() {
  const ids = useId()
  const [token, setToken] = useState(() => readTokenFromHash())

  const [verifying, setVerifying] = useState(Boolean(token))
  const [verified, setVerified] = useState(false)
  const [invalidMessage, setInvalidMessage] = useState(token ? '' : INVALID_RESET_MESSAGE)
  const [successMessage, setSuccessMessage] = useState('')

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
    scrubUrlHash()
    if (!token) {
      setVerifying(false)
      setVerified(false)
      setInvalidMessage(INVALID_RESET_MESSAGE)
      return undefined
    }

    let active = true
    setVerifying(true)
    setInvalidMessage('')
    verifyPasswordReset(token)
      .then((res) => {
        if (!active) return
        if (res?.valid === false) {
          setVerified(false)
          setToken('')
          setInvalidMessage(INVALID_RESET_MESSAGE)
        } else {
          setVerified(true)
          setTimeout(() => passwordRef.current?.focus(), 0)
        }
        setVerifying(false)
      })
      .catch((error) => {
        if (!active) return
        setVerified(false)
        setToken('')
        setVerifying(false)
        setInvalidMessage(
          error?.response?.status === 429
            ? requestErrorMessage(error, INVALID_RESET_MESSAGE)
            : INVALID_RESET_MESSAGE,
        )
      })

    return () => {
      active = false
    }
    // Run verification once for the token extracted on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const rules = useMemo(
    () => buildPasswordRules({ password, confirmPassword }),
    [password, confirmPassword],
  )

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (submittingRef.current || !verified || !token) return
    setFormError('')

    const errors = validatePasswordInputs({ password, confirmPassword })
    setFieldErrors(errors)
    if (Object.keys(errors).length > 0) return

    submittingRef.current = true
    setSubmitting(true)
    try {
      const result = await confirmPasswordReset(token, password)
      clearSession()
      setToken('')
      setPassword('')
      setConfirmPassword('')
      setVerified(false)
      setSuccessMessage(
        result?.message || 'Your password has been reset. Please sign in with your new password.',
      )
    } catch (error) {
      const msg = requestErrorMessage(error, 'Could not reset password. Please try again.')
      if (
        error?.response?.status === 400 &&
        msg.toLowerCase().includes('invalid or has expired')
      ) {
        setToken('')
        setVerified(false)
        setInvalidMessage(INVALID_RESET_MESSAGE)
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
    <AuthLayout>
      {verifying && (
        <div role="status" aria-live="polite">
          <h1 className="login-box__title">Reset password</h1>
          <p className="login-box__sub">Verifying your password reset link…</p>
        </div>
      )}

      {!verifying && invalidMessage && (
        <div>
          <h1 className="login-box__title">Reset link unavailable</h1>
          <p className="login-box__sub">Your password reset link could not be verified.</p>
          <div className="login-alert login-alert--error" role="alert">
            {invalidMessage}
          </div>
          <Link to="/forgot-password" className="login-btn login-btn--primary login-btn-link">
            Request a new reset link
          </Link>
          <div className="login-back-row">
            <Link to="/login" className="login-back-link">
              Back to sign in
            </Link>
          </div>
        </div>
      )}

      {!verifying && !invalidMessage && successMessage && (
        <div>
          <h1 className="login-box__title">Password updated</h1>
          <p className="login-box__sub">You can now sign in with your new password.</p>
          <div className="login-alert login-alert--info" role="status">
            {successMessage}
          </div>
          <Link to="/login" state={{ notice: successMessage }} className="login-btn login-btn--primary login-btn-link">
            Back to sign in
          </Link>
        </div>
      )}

      {!verifying && !invalidMessage && !successMessage && verified && (
        <div>
          <h1 className="login-box__title">Create a new password</h1>
          <p className="login-box__sub">Choose a strong password for your Deal Desk account.</p>

          {formError && (
            <div className="login-alert login-alert--error" role="alert">
              {formError}
            </div>
          )}

          <form onSubmit={handleSubmit} noValidate aria-label="Reset password">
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
                  {rule.met ? <Check size={14} aria-hidden="true" /> : <Circle size={14} aria-hidden="true" />}
                  <span>{rule.label}</span>
                </li>
              ))}
            </ul>

            <button type="submit" className="login-btn login-btn--primary" disabled={submitting} aria-busy={submitting}>
              {submitting ? (
                <>
                  <span className="login-spinner" aria-hidden="true" />
                  Resetting password…
                </>
              ) : (
                'Reset password'
              )}
            </button>

            <div className="login-back-row">
              <Link to="/login" className="login-back-link">
                Back to sign in
              </Link>
            </div>
          </form>
        </div>
      )}
    </AuthLayout>
  )
}

export default ResetPasswordPage
