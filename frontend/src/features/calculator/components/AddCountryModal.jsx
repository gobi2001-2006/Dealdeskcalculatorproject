import { useState, useEffect } from 'react'
import { Globe, X } from 'lucide-react'
import { validateContractTerm, countryCurrencyCode as getCountryCurrencyCode } from '../calculatorData'
import { getCurrencySymbol } from '../../ratecard/rateCardFormatters'

function getCountryCurrencySymbol(country, currencyCode = null) {
  const code = currencyCode || getCountryCurrencyCode(country)
  if (!code) return ''
  return country?.currency?.symbol || getCurrencySymbol(country, code) || getCurrencySymbol(code) || ''
}

export function AddCountryModal({
  isOpen,
  existingCountryIds = [],
  onClose,
  onAddCountry,
  masters = null,
}) {
  // Only saved master records; nothing is invented when the backend returns none.
  const countryList = masters?.countries || []
  const tierList = masters?.tiers || []
  const deploymentList = masters?.deployments || []
  const pricingModelList = masters?.pricingModels || []

  const availableCountries = countryList.filter(
    (c) => !existingCountryIds.map(String).includes(String(c.id))
  )

  const [selectedCountryId, setSelectedCountryId] = useState('')
  const [selectedTierId, setSelectedTierId] = useState('')
  const [selectedDeploymentId, setSelectedDeploymentId] = useState('')
  const [selectedPricingModelId, setSelectedPricingModelId] = useState('')
  const [contractYears, setContractYears] = useState('')
  const [headcount, setHeadcount] = useState('')
  const [formError, setFormError] = useState('')
  const [termError, setTermError] = useState('')

  const getFilteredPricingModels = (depId) => {
    if (!depId) return []
    const allowedIds = (masters?.deploymentPricingOptions || [])
      .filter((opt) => String(opt.deployment_model_id) === String(depId))
      .map((opt) => String(opt.pricing_model_id))
    return pricingModelList.filter((pm) => allowedIds.includes(String(pm.id)))
  }
  const filteredPricingModels = getFilteredPricingModels(selectedDeploymentId)

  // Reset the form each time the dialog opens.
  useEffect(() => {
    if (isOpen) {
      setSelectedCountryId('') // eslint-disable-line react-hooks/set-state-in-effect
      setSelectedTierId('')
      setSelectedDeploymentId('')
      setSelectedPricingModelId('')
      setContractYears('')
      setHeadcount('')
      setFormError('')
      setTermError('')
    }
  }, [isOpen])

  const handleDeploymentChange = (newDepId) => {
    setSelectedDeploymentId(newDepId)
    if (!getFilteredPricingModels(newDepId).some((pm) => String(pm.id) === String(selectedPricingModelId))) {
      setSelectedPricingModelId('')
    }
  }

  if (!isOpen) return null

  const handleSubmit = (e) => {
    e.preventDefault()
    const err = validateContractTerm(contractYears)
    if (err) {
      setTermError(err)
      return
    }
    const qty = Number(headcount)
    if (!selectedCountryId || !selectedTierId || !selectedDeploymentId || !selectedPricingModelId) {
      setFormError('Select a country, customer tier, deployment model and pricing model.')
      return
    }
    if (!Number.isInteger(qty) || qty <= 0) {
      setFormError('Headcount must be a positive whole number.')
      return
    }

    const countryMaster = countryList.find((c) => String(c.id) === String(selectedCountryId))
    const currencyCode = getCountryCurrencyCode(countryMaster)

    onAddCountry({
      id: `cfg-country-${Date.now()}`,
      countryId: Number(countryMaster.id),
      countryName: countryMaster.name,
      currency: currencyCode,
      currencySymbol: getCountryCurrencySymbol(countryMaster, currencyCode),
      pricingTierId: Number(selectedTierId),
      deploymentModelId: Number(selectedDeploymentId),
      pricingModelId: Number(selectedPricingModelId),
      contractYears: Number(contractYears),
      headcount: qty,
      families: [],
      serviceLines: [],
    })
    onClose()
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/80 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="add-country-title"
    >
      <div className="bg-white rounded-xl shadow-xl border border-slate-200 max-w-lg w-full overflow-hidden animate-in fade-in zoom-in-95 duration-150">
        {/* Header */}
        <div className="bg-white text-slate-900 px-6 py-4 flex items-center justify-between border-b border-slate-200">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-slate-100 border border-slate-200 flex items-center justify-center text-primary-600">
              <Globe className="w-4 h-4" aria-hidden="true" />
            </div>
            <div>
              <h2 id="add-country-title" className="text-[16px] font-bold text-slate-900 tracking-wide">
                Add Regional Country Deployment
              </h2>
              <p className="text-[11px] text-slate-500">
                Configure regional pricing tier, deployment infrastructure, and contract term.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-500 hover:text-primary-600 hover:bg-slate-100 cursor-pointer"
            aria-label="Close dialog"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        {/* Form Body */}
        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div>
            <label
              htmlFor="modal-country-select"
              className="block text-[13px] font-semibold text-slate-700 mb-1"
            >
              Select Country Entity <span className="text-rose-500">*</span>
            </label>
            <select
              id="modal-country-select"
              value={selectedCountryId}
              onChange={(e) => setSelectedCountryId(e.target.value)}
              className="w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border border-slate-300 bg-white text-slate-900 focus:outline-none focus:border-primary-500 font-medium"
            >
              <option value="">{availableCountries.length ? '-- Select country --' : '-- No countries available --'}</option>
              {availableCountries.map((c) => {
                const currencyCode = getCountryCurrencyCode(c)
                return (
                  <option key={c.id} value={c.id}>
                    {c.name} {currencyCode ? `(${currencyCode})` : ''}
                  </option>
                )
              })}
            </select>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label
                htmlFor="modal-tier-select"
                className="block text-[13px] font-semibold text-slate-700 mb-1"
              >
                Pricing Tier
              </label>
              <select
                id="modal-tier-select"
                value={selectedTierId}
                onChange={(e) => setSelectedTierId(e.target.value)}
                className="w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border border-slate-300 bg-white text-slate-900 focus:outline-none focus:border-primary-500"
              >
                <option value="">-- Select tier --</option>
                {tierList.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label
                htmlFor="modal-deployment-select"
                className="block text-[13px] font-semibold text-slate-700 mb-1"
              >
                Deployment Model
              </label>
              <select
                id="modal-deployment-select"
                value={selectedDeploymentId}
                onChange={(e) => handleDeploymentChange(e.target.value)}
                className="w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border border-slate-300 bg-white text-slate-900 focus:outline-none focus:border-primary-500"
              >
                <option value="">-- Select deployment --</option>
                {deploymentList.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label
                htmlFor="modal-pricing-model-select"
                className="block text-[13px] font-semibold text-slate-700 mb-1"
              >
                Pricing Architecture
              </label>
              <select
                id="modal-pricing-model-select"
                value={selectedPricingModelId}
                onChange={(e) => setSelectedPricingModelId(e.target.value)}
                className="w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border border-slate-300 bg-white text-slate-900 focus:outline-none focus:border-primary-500"
              >
                <option value="">{selectedDeploymentId ? '-- Select pricing model --' : '-- Choose deployment first --'}</option>
                {filteredPricingModels.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label
                htmlFor="modal-term-input"
                className="block text-[13px] font-semibold text-slate-700 mb-1"
              >
                Contract Duration (Years) <span className="text-rose-500">*</span>
              </label>
              <input
                id="modal-term-input"
                type="number"
                min="1"
                step="1"
                value={contractYears}
                onChange={(e) => {
                  setContractYears(e.target.value)
                  setTermError('')
                }}
                className={`w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border ${
                  termError ? 'border-rose-400' : 'border-slate-300'
                } bg-white text-slate-900 focus:outline-none focus:border-primary-500 font-mono`}
              />
              {termError && (
                <p className="mt-1 text-[11px] text-rose-600 font-medium">{termError}</p>
              )}
            </div>
          </div>

          <div>
            <label htmlFor="modal-headcount-input" className="block text-[13px] font-semibold text-slate-700 mb-1">
              Headcount / quantity <span className="text-rose-500">*</span>
            </label>
            <input
              id="modal-headcount-input"
              type="number"
              min="1"
              value={headcount}
              onChange={(e) => {
                setHeadcount(e.target.value)
                setFormError('')
              }}
              className="w-full px-3.5 py-2 min-h-[40px] text-[14px] rounded-lg border border-slate-300 bg-white text-slate-900 focus:outline-none focus:border-primary-500 font-mono"
            />
          </div>

          {formError && (
            <p role="alert" className="text-[11px] text-rose-600 font-medium">{formError}</p>
          )}

          <div className="flex items-center justify-end gap-2.5 pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 text-[13px] font-medium rounded-lg text-slate-600 hover:bg-slate-100 transition-colors cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="px-4 py-2 text-[13px] font-bold rounded-full bg-primary-600 hover:bg-primary-400 text-white shadow-2xs transition-colors cursor-pointer"
            >
              Add Country
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}

export default AddCountryModal
