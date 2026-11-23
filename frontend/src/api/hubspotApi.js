import apiClient from './client'

/**
 * HubSpot Integration API Service
 */

export async function getHubspotStatus() {
  const response = await apiClient.get('/integrations/hubspot/status', { timeout: 10000 })
  return response.data
}

export async function searchHubspotDeals(query = '') {
  const response = await apiClient.get('/integrations/hubspot/deals', {
    params: { query },
    timeout: 20000,
  })
  return response.data
}

export async function getHubspotDealDetails(dealId) {
  const response = await apiClient.get(`/integrations/hubspot/deals/${dealId}`, {
    timeout: 25000,
  })
  return response.data
}

/** Country / region / sub-region choices defined on the HubSpot deal properties ({} in mock mode). */
export async function getHubspotFieldOptions() {
  const response = await apiClient.get('/integrations/hubspot/field-options', { timeout: 20000 })
  return response.data?.options || {}
}

export async function importHubspotDeal(payload) {
  const response = await apiClient.post('/integrations/hubspot/import', payload, {
    timeout: 30000,
  })
  return response.data
}

export async function getProposalHubspotStatus(proposalId) {
  if (!proposalId) return { has_imported_deal: false }
  const response = await apiClient.get(`/integrations/hubspot/proposals/${proposalId}`, {
    timeout: 15000,
  })
  return response.data
}

export async function getDealMapping(dealId) {
  if (!dealId) return null
  const response = await apiClient.get(`/integrations/hubspot/deals/${dealId}/mapping`, {
    timeout: 20000,
  })
  return response.data
}

export async function getProposalCrmDimensions(proposalId) {
  if (!proposalId) return null
  const response = await apiClient.get(`/integrations/hubspot/proposals/${proposalId}/crm-dimensions`, {
    timeout: 15000,
  })
  return response.data
}

export async function calculateCrmProposal(proposalId, payload = {}) {
  if (!proposalId) return null
  const response = await apiClient.post(`/integrations/hubspot/proposals/${proposalId}/calculate-crm`, payload, {
    timeout: 30000,
  })
  return response.data
}
