import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import apiClient from '../api/client'
import { ResetPasswordPage } from '../features/auth/ResetPasswordPage'
import { ForgotPasswordPage } from '../features/auth/ForgotPasswordPage'
import { LoginPage } from '../features/auth/LoginPage'
import { RequireAuth } from '../features/auth/RequireAuth'
import { clearSession, getSession, saveSession } from '../auth/session'
import { installFakeApi, httpError } from './fixtures/fakeApi'

vi.mock('../api/client')

function renderResetPassword(hash = '#token=raw-reset-tok-123') {
  window.history.replaceState(null, '', `/reset-password${hash}`)
  return render(
    <MemoryRouter initialEntries={['/reset-password']}>
      <Routes>
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth />}>
          <Route path="*" element={<div data-testid="protected">protected</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

const newPasswordInput = () => screen.getByLabelText(/^new password$/i)
const confirmPasswordInput = () => screen.getByLabelText(/^confirm password$/i)
const submitBtn = () => screen.getByRole('button', { name: /reset password/i })

describe('ResetPasswordPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearSession()
    window.localStorage.clear()
    window.sessionStorage.clear()
  })

  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it('extracts token from URL hash, scrubs URL immediately, and shows form when valid', async () => {
    const replaceSpy = vi.spyOn(window.history, 'replaceState')
    const api = installFakeApi(apiClient, {
      'POST /auth/password-reset/verify': (body) => {
        expect(body).toEqual({ token: 'secret-reset-xyz' })
        return { valid: true, message: 'Password reset link is valid.' }
      },
    })

    renderResetPassword('#token=secret-reset-xyz')

    expect(await screen.findByRole('heading', { name: 'Create a new password' })).toBeInTheDocument()
    expect(window.location.hash).toBe('')
    expect(replaceSpy).toHaveBeenCalled()
    expect(api.calls).toHaveLength(1)
    expect(newPasswordInput()).toBeInTheDocument()
    expect(confirmPasswordInput()).toBeInTheDocument()
  })

  it('shows invalid/expired error state and hides form for invalid, expired, or missing tokens', async () => {
    installFakeApi(apiClient, {
      'POST /auth/password-reset/verify': () => {
        throw httpError(400, 'This password reset link is invalid or has expired. Please request a new password reset.')
      },
    })

    const first = renderResetPassword('#token=expired-tok')
    expect(await screen.findByRole('heading', { name: 'Reset link unavailable' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/invalid or has expired/i)
    expect(screen.queryByLabelText(/^new password$/i)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /request a new reset link/i })).toHaveAttribute('href', '/forgot-password')
    first.unmount()

    renderResetPassword('')
    expect(await screen.findByRole('heading', { name: 'Reset link unavailable' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/^new password$/i)).not.toBeInTheDocument()
  })

  it('rejects short, blank, >72 UTF-8 byte, and mismatched passwords before calling confirm', async () => {
    const api = installFakeApi(apiClient, {
      'POST /auth/password-reset/verify': () => ({ valid: true, message: 'Password reset link is valid.' }),
    })

    renderResetPassword('#token=policy-tok')
    await screen.findByRole('heading', { name: 'Create a new password' })

    // Blank
    fireEvent.change(newPasswordInput(), { target: { value: '          ' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: '          ' } })
    fireEvent.click(submitBtn())
    expect(screen.getByText('Password cannot be blank.')).toBeInTheDocument()

    // Minimum length < 10
    fireEvent.change(newPasswordInput(), { target: { value: 'short123' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'short123' } })
    fireEvent.click(submitBtn())
    expect(screen.getByText('Password must be at least 10 characters long.')).toBeInTheDocument()

    // > 72 UTF-8 bytes using multi-byte characters (20 emojis = 80 bytes, length 20)
    const multiByte = '🔒'.repeat(20)
    fireEvent.change(newPasswordInput(), { target: { value: multiByte } })
    fireEvent.change(confirmPasswordInput(), { target: { value: multiByte } })
    fireEvent.click(submitBtn())
    expect(screen.getByText('Password must not exceed 72 UTF-8 bytes.')).toBeInTheDocument()

    // Mismatch
    fireEvent.change(newPasswordInput(), { target: { value: 'Strong-Reset-Pass-1' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'Different-Reset-Pass-1' } })
    fireEvent.click(submitBtn())
    expect(screen.getByText('Passwords do not match.')).toBeInTheDocument()

    expect(api.calls.filter((c) => c.path === '/auth/password-reset/confirm')).toHaveLength(0)
  })

  it('resets password cleanly, prevents duplicate submits, clears existing session, and does not auto-login', async () => {
    // Seed an active pre-reset session to prove clearSession() clears it upon password reset
    saveSession(
      {
        access_token: 'stale-jwt-before-reset',
        token_type: 'bearer',
        expires_in: 3600,
        user: { id: 4, full_name: 'Existing User', email: 'user@myadrenalin.com', permissions: ['proposal.view'] },
      },
      true,
    )
    expect(getSession()).not.toBeNull()

    let resolveConfirm
    const api = installFakeApi(apiClient, {
      'POST /auth/password-reset/verify': () => ({ valid: true, message: 'Password reset link is valid.' }),
      'POST /auth/password-reset/confirm': (body) => {
        expect(body).toEqual({ token: 'valid-reset-tok', password: 'Fresh-Strong-Password-2026!' })
        return new Promise((res) => {
          resolveConfirm = res
        })
      },
    })

    renderResetPassword('#token=valid-reset-tok')
    await screen.findByRole('heading', { name: 'Create a new password' })

    fireEvent.change(newPasswordInput(), { target: { value: 'Fresh-Strong-Password-2026!' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'Fresh-Strong-Password-2026!' } })
    fireEvent.click(submitBtn())

    const busyBtn = await screen.findByRole('button', { name: /resetting password/i })
    expect(busyBtn).toBeDisabled()
    fireEvent.click(busyBtn)
    fireEvent.submit(newPasswordInput().closest('form'))
    expect(api.calls.filter((c) => c.path === '/auth/password-reset/confirm')).toHaveLength(1)

    resolveConfirm({ message: 'Your password has been reset. Please sign in with your new password.' })

    expect(await screen.findByRole('heading', { name: 'Password updated' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(/password has been reset/i)
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute('href', '/login')
    expect(getSession()).toBeNull()
    expect(window.localStorage.getItem('dealdesk.session')).toBeNull()
    expect(window.sessionStorage.getItem('dealdesk.session')).toBeNull()
    expect(screen.queryByLabelText(/^new password$/i)).not.toBeInTheDocument()
  })
})
