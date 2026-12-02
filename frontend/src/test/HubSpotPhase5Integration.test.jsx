import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { ProposalProvider } from '../context/ProposalContext'
import { HubSpotImportPage } from '../features/proposals/HubSpotImportPage'
import { CalculatorPage } from '../features/calculator/CalculatorPage'
import * as hubspotApi from '../api/hubspotApi'
import * as catalogueApi from '../api/catalogueApi'
import * as proposalsApi from '../api/proposalsApi'
import * as ratesApi from '../api/ratesApi'

vi.mock('../api/catalogueApi', () => ({
  getCatalogueFamilies: vi.fn(),
  getCatalogueProducts: vi.fn(),
  getCatalogueFeatures: vi.fn(),
}))

vi.mock('../api/hubspotApi', () => ({
  getHubspotStatus: vi.fn(),
  searchHubspotDeals: vi.fn(),
  getHubspotDealDetails: vi.fn(),
  importHubspotDeal: vi.fn(),
  getHubspotFieldOptions: vi.fn().mockResolvedValue({}),
  getProposalHubspotStatus: vi.fn(),
}))

vi.mock('../api/ratesApi', () => ({
  getCountries: vi.fn(),
  getCurrencies: vi.fn(),
  getCustomerTiers: vi.fn(),
  getDeploymentModels: vi.fn(),
  getDeploymentPricingOptions: vi.fn(),
  getPricingModels: vi.fn(),
  getServiceRates: vi.fn(),
}))

vi.mock('../api/proposalsApi', () => ({
  getProposal: vi.fn(),
  getLatestCalculation: vi.fn(),
  getCustomers: vi.fn(),
  calculateBasePricing: vi.fn(),
  proposalTermMonths: vi.fn(() => 36),
  describeApiError: vi.fn((err) => err?.message || 'Error'),
}))

const mockLiveDeals = [
  {
    hubspot_deal_id: '348515403454',
    deal_name: 'test',
    company_name: 'Chatgpt',
    pipeline: 'Net New Pipeline',
    stage: 'P3 - Commercials (Internal Approval)',
    country: 'India',
    region: 'APAC',
    sub_region: 'South',
    currency: 'USD',
    amount: 2500000.0,
    close_date: '2026-11-20T17:15:28.000Z',
    deal_owner: 'Natrajan',
    deal_type: 'New Business',
    is_p3_eligible: true,
    p3_stage_name: 'P3 - Commercials (Internal Approval)',
    hosting_model: 'Public Cloud',
    company_headcount_segment: null,
    productsolutions: 'Talent Operations',
  },
  {
    hubspot_deal_id: '999123456',
    deal_name: 'Early Stage Deal',
    company_name: 'Acme Corp',
    pipeline: 'Net New Pipeline',
    stage: 'Qualified',
    country: 'United States',
    region: 'Americas',
    sub_region: 'North America',
    currency: 'USD',
    amount: 100000.0,
    close_date: '2027-01-15T00:00:00.000Z',
    deal_owner: 'Sales Rep',
    deal_type: 'New Business',
    is_p3_eligible: false,
    p3_stage_name: 'P3 - Commercials (Internal Approval)',
  },
]

const mockLiveDealDetailsP3 = {
  hubspot_deal_id: '348515403454',
  deal_name: 'test',
  company_name: 'Chatgpt',
  country: 'India',
  region: 'APAC',
  sub_region: 'South',
  currency: 'USD',
  amount: 2500000,
  deal_owner: 'Natrajan',
  close_date: '2026-11-20',
  deal_type: 'New Business',
  is_p3_eligible: true,
  hosting_model: 'Public Cloud',
  company_headcount_segment: null,
  productsolutions: 'Talent Operations',
  product_family_ids: [],
  products: ['Talent Operations'],
  company: { name: 'Chatgpt', industry: 'AI', employees: null, country: 'India' },
  contacts: [
    { id: 22, name: 'Test Openai', email: 'test@openai.com', role_title: 'Stakeholder', phone: '', is_primary: true, is_included: true },
  ],
}

const mockLiveDealDetailsNonP3 = {
  hubspot_deal_id: '999123456',
  deal_name: 'Early Stage Deal',
  company_name: 'Acme Corp',
  country: 'United States',
  region: 'Americas',
  sub_region: 'North America',
  currency: 'USD',
  amount: 100000,
  deal_owner: 'Sales Rep',
  close_date: '2027-01-15',
  deal_type: 'New Business',
  is_p3_eligible: false,
  stage: 'Qualified',
  products: [],
  contacts: [
    { id: 91, name: 'Alice Smith', email: 'alice@acme.com', role_title: 'Buyer', phone: '', is_primary: true, is_included: true },
  ],
}

describe('Phase 5: Replace Sample CRM Data with Persisted Live HubSpot Data', () => {
  beforeEach(() => {
    vi.clearAllMocks()

    hubspotApi.getHubspotStatus.mockResolvedValue({
      configured: true,
      is_mock: false,
      mode: 'real',
      message: 'HubSpot CRM integration is active with live CRM credentials.',
    })

    hubspotApi.searchHubspotDeals.mockResolvedValue({
      configured: true,
      is_mock: false,
      mode: 'real',
      deals: mockLiveDeals,
      count: 2,
    })

    hubspotApi.getHubspotDealDetails.mockImplementation((id) => {
      if (String(id) === '348515403454') return Promise.resolve(mockLiveDealDetailsP3)
      return Promise.resolve(mockLiveDealDetailsNonP3)
    })

    hubspotApi.getProposalHubspotStatus.mockResolvedValue({ has_imported_deal: false })

    catalogueApi.getCatalogueFamilies.mockResolvedValue([
      { id: 1, code: 'TALENT_OPS', name: 'Talent Operations', status: 'active' },
    ])
    catalogueApi.getCatalogueProducts.mockResolvedValue([])
    catalogueApi.getCatalogueFeatures.mockResolvedValue([])

    ratesApi.getCountries.mockResolvedValue([
      { id: 1, name: 'India', currency: { code: 'USD', symbol: '$' } },
      { id: 2, name: 'United States', currency: { code: 'USD', symbol: '$' } },
    ])
    ratesApi.getCurrencies.mockResolvedValue([
      { id: 1, code: 'USD', symbol: '$', name: 'US Dollar' },
      { id: 2, code: 'INR', symbol: '₹', name: 'Indian Rupee' },
    ])
    ratesApi.getCustomerTiers.mockResolvedValue([])
    ratesApi.getDeploymentModels.mockResolvedValue([])
    ratesApi.getDeploymentPricingOptions.mockResolvedValue([])
    ratesApi.getPricingModels.mockResolvedValue([])
    ratesApi.getServiceRates.mockResolvedValue([])

    proposalsApi.getCustomers.mockResolvedValue([])
  })

  it('searches real HubSpot deals and displays P3 vs Non-P3 eligibility badges', async () => {
    render(
      <MemoryRouter>
        <ProposalProvider>
          <HubSpotImportPage />
        </ProposalProvider>
      </MemoryRouter>
    )

    // Verify deals from authenticated live search appear
    await waitFor(() => {
      expect(screen.getByText('test')).toBeInTheDocument()
      expect(screen.getByText('Early Stage Deal')).toBeInTheDocument()
    })

    // Verify P3 Eligible badge is rendered for P3 deal
    expect(screen.getByText('P3 Eligible')).toBeInTheDocument()

    // Verify Non-P3 badge is rendered for non-P3 deal
    expect(screen.getByText('Non-P3')).toBeInTheDocument()
  })

  async function openDeal(details) {
    hubspotApi.getHubspotFieldOptions.mockResolvedValue({
      region_adr: [{ value: 'MEA', label: 'MEA' }],
      sub_region_adr: [{ value: 'UAE', label: 'UAE' }],
      regions: [{ name: 'India', sub_regions: ['North', 'South'] }, { name: 'Middle East', sub_regions: ['GCC'] }],
    })
    hubspotApi.getHubspotDealDetails.mockResolvedValue({ ...mockLiveDealDetailsP3, ...details })
    render(
      <MemoryRouter>
        <ProposalProvider>
          <HubSpotImportPage />
        </ProposalProvider>
      </MemoryRouter>
    )
    fireEvent.click(await screen.findByText('test'))
    await screen.findByText('country_adr')
  }
  const options = (code) => [...screen.getByText(code).closest('div').parentElement.querySelectorAll('option')].map((o) => o.textContent)

  it('says when HubSpot has no country, region or sub-region, and offers the Admin regions', async () => {
    await openDeal({ country: null, region: null, sub_region: null, company: { name: 'Chatgpt', country: null } })
    await waitFor(() => expect(screen.getAllByText(/Not filled in on the HubSpot deal/)).toHaveLength(3))
    expect(options('region_adr')).toEqual(['Select region…', 'India', 'Middle East'])
    fireEvent.change(screen.getByText('region_adr').closest('div').parentElement.querySelector('select'), { target: { value: 'India' } })
    expect(options('sub_region_adr')).toEqual(['Select sub region…', 'North', 'South'])
    expect(screen.getAllByText(/Not filled in on the HubSpot deal/)).toHaveLength(2)
  })

  it('names the HubSpot values that do not match the app', async () => {
    await openDeal({ country: 'United Arab Emirates', region: 'MEA' })
    expect(await screen.findByText(/HubSpot has "United Arab Emirates", which is not in your country list/)).toBeInTheDocument()
    expect(screen.getByText(/"MEA" is not an active region on Admin/)).toBeInTheDocument()
  })

  it('blocks non-P3 deal from commercial import and displays clear ineligibility notice', async () => {
    render(
      <MemoryRouter>
        <ProposalProvider>
          <HubSpotImportPage />
        </ProposalProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Early Stage Deal')).toBeInTheDocument()
    })

    // Click on the non-P3 deal
    fireEvent.click(screen.getByText('Early Stage Deal'))

    // Verify clear ineligibility warning alert appears
    await waitFor(() => {
      expect(screen.getByText('Ineligible for Commercial Proposal Import')).toBeInTheDocument()
      expect(screen.getByText(/Only deals at P3 stage \(Commercial Approval\) can be imported/i)).toBeInTheDocument()
    })

    // Verify the Confirm button is disabled
    const confirmBtn = screen.getByRole('button', { name: /Confirm & Populate Proposal/i })
    expect(confirmBtn).toBeDisabled()
  })

  it('allows importing P3 deal, calls backend import API, and navigates to Configurator', async () => {
    hubspotApi.importHubspotDeal.mockResolvedValueOnce({
      success: true,
      customer_id: 33,
      customer_name: 'Chatgpt',
      deal_id: 54,
      deal_code: 'DEAL-HS-348515403454',
      proposal_id: 69,
      proposal_code: 'PROP-HS-348515403454',
      imported_at: '20 Nov 2026, 23:51',
      imported_by: 'Natrajan',
      product_family_ids: [1],
      message: 'HubSpot deal imported successfully.',
    })

    render(
      <MemoryRouter initialEntries={['/proposals/import']}>
        <ProposalProvider>
          <HubSpotImportPage />
        </ProposalProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('test')).toBeInTheDocument()
    })

    // Click on the P3 deal
    fireEvent.click(screen.getByText('test'))

    // Confirm button should be enabled
    await waitFor(() => {
      const confirmBtn = screen.getByRole('button', { name: /Confirm & Populate Proposal/i })
      expect(confirmBtn).not.toBeDisabled()
    })

    fireEvent.click(screen.getByRole('button', { name: /Confirm & Populate Proposal/i }))

    // Verify importHubspotDeal called with live deal properties
    await waitFor(() => {
      expect(hubspotApi.importHubspotDeal).toHaveBeenCalledWith(
        expect.objectContaining({
          hubspot_deal_id: '348515403454',
          deal_name: 'test',
          currency: 'USD',
          country: 'India',
        })
      )
    })
  })

  it('renders CRM-sourced parameters badge and metadata in ClientConfigCard on Configurator', async () => {
    const mockProposalData = {
      id: 69,
      code: 'PROP-HS-348515403454',
      customer_id: 33,
      deal_id: 54,
      currency_id: 1,
      status: 'draft',
      customer: { id: 33, name: 'Chatgpt', code: 'CUST-33' },
      deal: { id: 54, name: 'test', code: 'DEAL-HS-348515403454' },
      currency: { id: 1, code: 'USD', symbol: '$' },
      countries: [
        {
          id: 101,
          country_id: 1,
          is_primary_deployment: true,
          user_headcount: null,
          contract_term_months: 36,
        },
      ],
      versions: [],
    }

    proposalsApi.getProposal.mockResolvedValue(mockProposalData)
    hubspotApi.getProposalHubspotStatus.mockResolvedValue({
      has_imported_deal: true,
      proposal_id: 69,
      hubspot_deal_id: '348515403454',
      deal_name: 'test',
      company_name: 'Chatgpt',
      country: 'India',
      currency: 'USD',
      stage: 'P3 - Commercials (Internal Approval)',
      pipeline: 'Net New Pipeline',
      hosting_model: 'Public Cloud',
      productsolutions: 'Talent Operations',
      company_headcount_segment: null,
      imported_at: '20 Nov 2026, 23:51',
      imported_by: 'Natrajan',
      contacts: [
        { id: 22, name: 'Test Openai', email: 'test@openai.com', is_primary: true },
      ],
    })

    render(
      <MemoryRouter initialEntries={['/calculator?proposalId=69']}>
        <ProposalProvider>
          <CalculatorPage />
        </ProposalProvider>
      </MemoryRouter>
    )

    // Wait for the Configurator to load proposal 69
    await waitFor(() => {
      expect(screen.getByText(/HubSpot CRM Synchronized Deal #348515403454/i)).toBeInTheDocument()
    })

    // Verify CRM Sourced badge
    expect(screen.getByText('CRM Sourced')).toBeInTheDocument()

    // Verify Hosting model from CRM
    expect(screen.getByText('Public Cloud')).toBeInTheDocument()

    // Verify Product Solutions from CRM
    expect(screen.getByText('Talent Operations')).toBeInTheDocument()

    // Verify CRM Contact
    expect(screen.getByText('Test Openai')).toBeInTheDocument()

    // Verify notice for missing CRM headcount segment
    expect(screen.getByText(/Headcount segment was not specified in HubSpot deal properties/i)).toBeInTheDocument()
  })
})
