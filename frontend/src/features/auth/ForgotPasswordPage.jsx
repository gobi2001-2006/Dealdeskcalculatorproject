import { useEffect, useId, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { requestPasswordReset } from '../../api/authApi'
import { AuthLayout } from './AuthLayout'
import { EMAIL_PATTERN, requestErrorMessage } from './passwordUtils'
import './ForgotPasswordPage.css'

const GENERIC_SUCCESS_MESSAGE =
  'If an eligible account exists, password reset instructions will be sent.'

export function ForgotPasswordPage() {
  const location = useLocation()
  const prefill = typeof location.state?.prefillEmail === 'string' ? location.state.prefillEmail : ''

  const [email, setEmail] = useState(prefill)
  const [fieldError, setFieldError] = useState('')
  const [formError, setFormError] = useState('')
  const [successMessage, setSuccessMessage] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)
  const emailRef = useRef(null)
  const ids = useId()

  useEffect(() => {
    emailRef.current?.focus()
  }, [])

  const validate = () => {
    const trimmed = email.trim()
    if (!trimmed) {
      setFieldError('Enter your work email.')
      return false
    }
    if (!EMAIL_PATTERN.test(trimmed)) {
      setFieldError('Enter a valid email address, e.g. name@myadrenalin.com.')
      return false
    }
    setFieldError('')
    return true
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (submittingRef.current) return
    setFormError('')
    if (!validate()) return

    submittingRef.current = true
    setSubmitting(true)
    try {
      const result = await requestPasswordReset(email.trim())
      setSuccessMessage(result?.message || GENERIC_SUCCESS_MESSAGE)
    } catch (error) {
      setFormError(requestErrorMessage(error, 'Could not process your request right now. Please try again.'))
    } finally {
      submittingRef.current = false
      setSubmitting(false)
    }
  }

  const emailErrorId = `${ids}-email-error`

  return (
    <AuthLayout>
      <h1 className="login-box__title">Forgot your password?</h1>
      <p className="login-box__sub">
        Enter your work email and we will send password reset instructions if an eligible account exists.
      </p>

      {formError && (
        <div className="login-alert login-alert--error" role="alert">
          {formError}
        </div>
      )}

      {successMessage ? (
        <div>
          <div className="login-alert login-alert--info" role="status">
            {successMessage}
          </div>
          <Link to="/login" className="login-btn login-btn--primary login-btn-link">
            Back to sign in
          </Link>
        </div>
      ) : (
        <form onSubmit={handleSubmit} noValidate aria-label="Forgot password">
          <div className="login-field">
            <label htmlFor={`${ids}-email`}>Work email</label>
            <input
              ref={emailRef}
              id={`${ids}-email`}
              type="email"
              name="email"
              autoComplete="email"
              inputMode="email"
              placeholder="name@myadrenalin.com"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value)
                if (fieldError) setFieldError('')
              }}
              aria-invalid={Boolean(fieldError)}
              aria-describedby={fieldError ? emailErrorId : undefined}
              required
              disabled={submitting}
            />
            {fieldError && (
              <span className="login-field__error" id={emailErrorId}>
                {fieldError}
              </span>
            )}
          </div>

          <button type="submit" className="login-btn login-btn--primary" disabled={submitting} aria-busy={submitting}>
            {submitting ? (
              <>
                <span className="login-spinner" aria-hidden="true" />
                Sending reset link…
              </>
            ) : (
              'Send reset link'
            )}
          </button>

          <div className="login-back-row">
            <Link to="/login" className="login-back-link">
              Back to sign in
            </Link>
          </div>
        </form>
      )}
    </AuthLayout>
  )
}

export default ForgotPasswordPage
