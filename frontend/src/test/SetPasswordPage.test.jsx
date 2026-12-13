import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import apiClient from '../api/client'
import { SetPasswordPage } from '../features/auth/SetPasswordPage'
import { LoginPage } from '../features/auth/LoginPage'
import { RequireAuth } from '../features/auth/RequireAuth'
import { clearSession, getSession } from '../auth/session'
import { installFakeApi, httpError } from './fixtures/fakeApi'

vi.mock('../api/client')

const CONFIG_OFF = {
  password_login: true,
  demo_login_enabled: false,
  demo_roles: [],
  microsoft_sso_enabled: false,
  password_reset_enabled: false,
}

const INVALID_MSG =
  'This invitation link is invalid or has expired. Please contact your administrator and request a new invitation.'

function renderSetPassword(hash = '#token=valid-invite-token-123') {
  window.history.replaceState(null, '', `/set-password${hash}`)
  return render(
    <MemoryRouter initialEntries={['/set-password']}>
      <Routes>
        <Route path="/set-password" element={<SetPasswordPage />} />
        <Route path="/login" element={<LoginPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

const newPasswordInput = () => screen.getByLabelText(/^new password$/i)
const confirmPasswordInput = () => screen.getByLabelText(/^confirm password$/i)
const submitBtn = () => screen.getByRole('button', { name: /create password/i })

describe('SetPasswordPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearSession()
    window.localStorage.clear()
    window.sessionStorage.clear()
  })

  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it('verifies valid token, displays read-only user name and email, and removes token from address bar and storage', async () => {
    const replaceSpy = vi.spyOn(window.history, 'replaceState')
    const api = installFakeApi(apiClient, {
      'POST /auth/invitation/verify': (body) => {
        expect(body).toEqual({ token: 'secret-tok-xyz' })
        return { full_name: 'Priya Sharma', email: 'priya@gmail.com' }
      },
    })

    renderSetPassword('#token=secret-tok-xyz')

    expect(await screen.findByText('Priya Sharma')).toBeInTheDocument()
    const emailField = screen.getByLabelText(/registered email/i)
    expect(emailField).toHaveValue('priya@gmail.com')
    expect(emailField).toHaveAttribute('readonly')

    // Token removed from address bar and never placed in storage
    expect(window.location.hash).toBe('')
    expect(replaceSpy).toHaveBeenCalled()
    expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toContain('secret-tok-xyz')
    expect(api.calls.find((c) => c.path === '/auth/invitation/verify').body).toEqual({ token: 'secret-tok-xyz' })
  })

  it('shows safe error message for missing, invalid, or expired invitations', async () => {
    // Missing token
    installFakeApi(apiClient, {})
    renderSetPassword('')
    expect(await screen.findByRole('alert')).toHaveTextContent(INVALID_MSG)
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute('href', '/login')

    // Invalid / expired server rejection
    installFakeApi(apiClient, {
      'POST /auth/invitation/verify': () => {
        throw httpError(400, INVALID_MSG)
      },
    })
    renderSetPassword('#token=expired-or-invalid')
    const alerts = await screen.findAllByRole('alert')
    expect(alerts.at(-1)).toHaveTextContent(INVALID_MSG)
  })

  it('validates weak passwords, email match, 72-byte limit, and password mismatch before submitting', async () => {
    const api = installFakeApi(apiClient, {
      'POST /auth/invitation/verify': () => ({ full_name: 'Priya Sharma', email: 'priya@gmail.com' }),
    })
    renderSetPassword('#token=tok-policy')
    await screen.findByText('Priya Sharma')

    // Weak (< 10 chars)
    fireEvent.change(newPasswordInput(), { target: { value: 'short123' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'short123' } })
    fireEvent.click(submitBtn())
    expect(await screen.findByText(/at least 10 characters/i)).toBeInTheDocument()

    // Matches email
    fireEvent.change(newPasswordInput(), { target: { value: 'PRIYA@gmail.com' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'PRIYA@gmail.com' } })
    fireEvent.click(submitBtn())
    expect(await screen.findByText(/cannot be the same as your email/i)).toBeInTheDocument()

    // Exceeds 72 UTF-8 bytes
    fireEvent.change(newPasswordInput(), { target: { value: 'A'.repeat(73) } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'A'.repeat(73) } })
    fireEvent.click(submitBtn())
    expect(await screen.findByText(/not exceed 72 UTF-8 bytes/i)).toBeInTheDocument()

    // Mismatch
    fireEvent.change(newPasswordInput(), { target: { value: 'Valid-Pass-2026!' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'Different-Pass-2026!' } })
    fireEvent.click(submitBtn())
    expect(await screen.findByText(/passwords do not match/i)).toBeInTheDocument()

    expect(api.calls.filter((c) => c.path === '/auth/invitation/accept')).toEqual([])
  })

  it('toggles password visibility for both password inputs', async () => {
    installFakeApi(apiClient, {
      'POST /auth/invitation/verify': () => ({ full_name: 'Priya Sharma', email: 'priya@gmail.com' }),
    })
    renderSetPassword('#token=tok-toggle')
    await screen.findByText('Priya Sharma')

    expect(newPasswordInput()).toHaveAttribute('type', 'password')
    expect(confirmPasswordInput()).toHaveAttribute('type', 'password')

    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(newPasswordInput()).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Hide password' }))
    expect(newPasswordInput()).toHaveAttribute('type', 'password')

    fireEvent.click(screen.getByRole('button', { name: 'Show confirm password' }))
    expect(confirmPasswordInput()).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Hide confirm password' }))
    expect(confirmPasswordInput()).toHaveAttribute('type', 'password')
  })

  it('redirects to /login with prefilled email and success notice without auto-signing in', async () => {
    const api = installFakeApi(apiClient, {
      'POST /auth/invitation/verify': () => ({ full_name: 'Priya Sharma', email: 'priya@gmail.com' }),
      'POST /auth/invitation/accept': (body) => {
        expect(body).toEqual({ token: 'tok-success', password: 'Strong-Password-2026!' })
        return { message: 'Password created. Please sign in.', email: 'priya@gmail.com' }
      },
      'GET /auth/config': () => CONFIG_OFF,
    })

    renderSetPassword('#token=tok-success')
    await screen.findByText('Priya Sharma')

    fireEvent.change(newPasswordInput(), { target: { value: 'Strong-Password-2026!' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'Strong-Password-2026!' } })
    fireEvent.click(submitBtn())

    await waitFor(() => expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument())
    expect(screen.getByRole('status')).toHaveTextContent('Password created. Please sign in.')
    expect(screen.getByLabelText(/work email/i)).toHaveValue('priya@gmail.com')
    expect(screen.getByLabelText(/^password$/i)).toHaveValue('')
    expect(getSession()).toBeNull()
    expect(api.calls.filter((c) => c.path === '/auth/invitation/accept')).toHaveLength(1)
  })

  it('allows unauthenticated access to /set-password outside RequireAuth and completes sign-in to protected route', async () => {
    window.history.replaceState(null, '', '/set-password#token=e2e-tok')
    installFakeApi(apiClient, {
      'POST /auth/invitation/verify': () => ({ full_name: 'Priya Sharma', email: 'priya@gmail.com' }),
      'POST /auth/invitation/accept': () => ({ message: 'Password created. Please sign in.', email: 'priya@gmail.com' }),
      'GET /auth/config': () => CONFIG_OFF,
      'POST /auth/login': () => ({
        access_token: 'jwt-priya',
        token_type: 'bearer',
        expires_in: 3600,
        user: {
          id: 9,
          full_name: 'Priya Sharma',
          email: 'priya@gmail.com',
          roles: ['sales_lead'],
          role_labels: ['Sales'],
          permissions: ['proposal.view', 'proposal.import_hubspot'],
        },
      }),
    })

    render(
      <MemoryRouter initialEntries={['/set-password']}>
        <Routes>
          <Route path="/set-password" element={<SetPasswordPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route element={<RequireAuth />}>
            <Route path="/proposals/import" element={<div data-testid="sales-landing">Import Screen</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    )

    await screen.findByText('Priya Sharma')
    expect(window.location.hash).toBe('')

    fireEvent.change(newPasswordInput(), { target: { value: 'Strong-Password-2026!' } })
    fireEvent.change(confirmPasswordInput(), { target: { value: 'Strong-Password-2026!' } })
    fireEvent.click(submitBtn())

    await waitFor(() => expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument())
    expect(screen.getByLabelText(/work email/i)).toHaveValue('priya@gmail.com')

    fireEvent.change(screen.getByLabelText(/^password$/i), { target: { value: 'Strong-Password-2026!' } })
    fireEvent.click(screen.getByRole('button', { name: /^sign in$/i }))

    expect(await screen.findByTestId('sales-landing')).toBeInTheDocument()
    expect(getSession()?.token).toBe('jwt-priya')
  })
})
