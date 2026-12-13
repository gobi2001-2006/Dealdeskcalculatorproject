/**
 * Shared password policy, URL-fragment token extraction, and error formatting
 * helpers for SetPasswordPage, ForgotPasswordPage, and ResetPasswordPage.
 */

export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/

export function readTokenFromHash() {
  if (typeof window === 'undefined') return ''
  const raw = window.location.hash || ''
  if (!raw || raw === '#') return ''
  const params = new URLSearchParams(raw.replace(/^#/, ''))
  return (params.get('token') || '').trim()
}

export function scrubUrlHash() {
  if (typeof window !== 'undefined' && window.location.hash) {
    window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
  }
}

export function utf8ByteLength(value) {
  return new TextEncoder().encode(value).length
}

export function requestErrorMessage(error, fallback) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (!error?.response) return 'Cannot reach the Deal Desk server. Check your connection and try again.'
  return fallback
}

export function buildPasswordRules({ password, confirmPassword, email = '' }) {
  const emailNorm = (email || '').trim().toLowerCase()
  const trimmed = password.trim()
  const bytes = utf8ByteLength(password)
  const rules = [
    { key: 'minLength', label: 'Minimum 10 characters', met: password.length >= 10 },
    { key: 'maxBytes', label: 'Maximum 72 UTF-8 bytes', met: password.length > 0 && bytes <= 72 },
    { key: 'notBlank', label: 'Password cannot be blank', met: trimmed.length > 0 },
  ]
  if (emailNorm) {
    rules.push({
      key: 'notEmail',
      label: 'Password cannot be the same as the email address',
      met: password.length > 0 && trimmed.toLowerCase() !== emailNorm,
    })
  }
  rules.push({
    key: 'matches',
    label: 'Both password fields must match',
    met: password.length > 0 && confirmPassword.length > 0 && password === confirmPassword,
  })
  return rules
}

export function validatePasswordInputs({ password, confirmPassword, email = '' }) {
  const errors = {}
  const bytes = utf8ByteLength(password)
  const emailNorm = (email || '').trim().toLowerCase()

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

  return errors
}
