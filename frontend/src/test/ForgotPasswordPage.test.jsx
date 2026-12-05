import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import apiClient from '../api/client'
import { ForgotPasswordPage } from '../features/auth/ForgotPasswordPage'
import { LoginPage } from '../features/auth/LoginPage'
import { RequireAuth } from '../features/auth/RequireAuth'
import { clearSession } from '../auth/session'
import { installFakeApi, httpError } from './fixtures/fakeApi'

vi.mock('../api/client')

const GENERIC_MSG = 'If an eligible account exists, password reset instructions will be sent.'

function renderForgotPassword(initialEntry = '/forgot-password') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth />}>
          <Route path="*" element={<div data-testid="protected">protected</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  )
}

const emailInput = () => screen.getByLabelText(/work email/i)
const submitBtn = () => screen.getByRole('button', { name: /send reset link/i })

describe('ForgotPasswordPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearSession()
  })

  it('renders cleanly outside RequireAuth with email field and sign-in link', () => {
    renderForgotPassword()
    expect(screen.getByRole('heading', { name: 'Forgot your password?' })).toBeInTheDocument()
    expect(emailInput()).toBeInTheDocument()
    expect(submitBtn()).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute('href', '/login')
  })

  it('rejects empty and malformed emails before calling the backend', () => {
    const api = installFakeApi(apiClient, {})
    renderForgotPassword()

    fireEvent.click(submitBtn())
    expect(screen.getByText('Enter your work email.')).toBeInTheDocument()

    fireEvent.change(emailInput(), { target: { value: 'invalid-email' } })
    fireEvent.click(submitBtn())
    expect(screen.getByText(/Enter a valid email address/i)).toBeInTheDocument()
    expect(api.calls).toHaveLength(0)
  })

  it('submits valid email, prevents duplicate requests while loading, and shows generic success message', async () => {
    let resolveRequest
    const api = installFakeApi(apiClient, {
      'POST /auth/password-reset/request': (body) => {
        expect(body).toEqual({ email: 'user@myadrenalin.com' })
        return new Promise((res) => {
          resolveRequest = res
        })
      },
    })

    renderForgotPassword()
    fireEvent.change(emailInput(), { target: { value: '  user@myadrenalin.com  ' } })
    fireEvent.click(submitBtn())

    const busyBtn = await screen.findByRole('button', { name: /sending reset link/i })
    expect(busyBtn).toBeDisabled()
    expect(busyBtn).toHaveAttribute('aria-busy', 'true')

    fireEvent.click(busyBtn)
    fireEvent.submit(emailInput().closest('form'))
    expect(api.calls.filter((c) => c.path === '/auth/password-reset/request')).toHaveLength(1)

    resolveRequest({ message: GENERIC_MSG })

    expect(await screen.findByRole('status')).toHaveTextContent(GENERIC_MSG)
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute('href', '/login')
  })

  it('handles server/network failures safely without leaking account existence', async () => {
    installFakeApi(apiClient, {
      'POST /auth/password-reset/request': () => {
        throw httpError(500, 'Internal server error')
      },
    })

    renderForgotPassword()
    fireEvent.change(emailInput(), { target: { value: 'nobody@myadrenalin.com' } })
    fireEvent.click(submitBtn())

    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
    expect(screen.queryByText(/does not exist|not found|unknown/i)).not.toBeInTheDocument()
  })
})
