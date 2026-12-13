import { Building, Globe2, AlertCircle, CheckCircle2 } from 'lucide-react'

export function ClientConfigCard({
  clientInfo,
  onChangeClientInfo,
  errors = {},
  customers = [],
  currencies = [],
  onSelectCustomerTier = null,
  readOnly = false,
}) {
  // Only saved currency records; nothing is pre-selected on the user's behalf.
  const currencyList = currencies
  const selectedCurrencyObj =
    currencyList.find(
      (c) => clientInfo.reportingCurrencyId && Number(c.id) === Number(clientInfo.reportingCurrencyId)
    ) || null

  const handleCurrencySelect = (currencyVal) => {
    const found = currencyList.find(
      (c) => String(c.id) === String(currencyVal) || c.code === currencyVal
    )
    onChangeClientInfo('reportingCurrencyId', found ? Number(found.id) : null)
    onChangeClientInfo('reportingCurrency', found ? found.code : '')
  }

  const handleCustomerSelect = (selectedCustomerId) => {
    if (!selectedCustomerId) {
      onChangeClientInfo('customerId', null)
      return
    }
    const found = customers.find((c) => String(c.id) === String(selectedCustomerId))
    if (found) {
      onChangeClientInfo('customerId', found.id)
      onChangeClientInfo('dealId', null)
      onChangeClientInfo('clientName', found.name)
      if (found.customer_tier_id && onSelectCustomerTier) {
        onSelectCustomerTier(found.customer_tier_id)
      }
    }
  }

  return (
    <section
      aria-label="Client and Reporting Currency Configuration"
      className="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden"
    >
      {/* Header */}
      <div className="px-5 py-3.5 border-b border-slate-100 flex items-center justify-between bg-slate-50/70">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-primary-50 border border-primary-200 flex items-center justify-center text-primary-600 shrink-0">
            <Building className="w-4 h-4" aria-hidden="true" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-[16px] font-bold text-slate-900 tracking-tight">
                Client & Commercial Specifications
              </h2>
              {clientInfo.proposalId && (
                <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded text-[10px] font-mono font-bold bg-blue-50 text-blue-700 border border-blue-200">
                  <CheckCircle2 className="w-3.5 h-3.5 text-blue-600" aria-hidden="true" />
                  <span>ID: {clientInfo.proposalId} ({clientInfo.proposalCode || 'DRAFT'})</span>
                </span>
              )}
            </div>
            <p className="text-[11px] text-slate-500">
              Customer entity, deal code, and consolidation currency.
            </p>
          </div>
        </div>
      </div>

      {/* Form Fields */}
      <div className="p-5 space-y-4">
        {customers.length > 0 ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-12 gap-4 items-start">
            {/* Existing Customer Dropdown */}
            <div className="lg:col-span-4">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="client-select"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Customer Record
                </label>
                <span className="text-[10px] text-slate-400">
                  {customers.length} records
                </span>
              </div>
              <select
                id="client-select"
                aria-label="Select Existing Customer"
                value={clientInfo.customerId || ''}
                onChange={(e) => handleCustomerSelect(e.target.value)}
                disabled={readOnly}
                className="w-full h-10 px-3.5 text-[14px] rounded-lg border border-slate-300 bg-slate-50 text-slate-800 disabled:text-slate-500 disabled:cursor-not-allowed focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100 font-medium transition-colors"
              >
                <option value="">-- Choose Existing or Enter Name --</option>
                {customers.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name} ({c.code})
                  </option>
                ))}
              </select>
            </div>

            {/* Client / Customer Name Input */}
            <div className="lg:col-span-3">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="client-name-input"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Client / Customer Name <span className="text-rose-500">*</span>
                </label>
              </div>
              <input
                id="client-name-input"
                type="text"
                value={clientInfo.clientName}
                onChange={(e) => {
                  onChangeClientInfo('clientName', e.target.value)
                  onChangeClientInfo('customerId', null)
                  onChangeClientInfo('dealId', null)
                }}
                disabled={readOnly}
                placeholder="Enter client name"
                className={`w-full h-10 px-3.5 text-[14px] rounded-lg border transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 focus:outline-none focus:ring-2 ${
                  errors.clientName
                    ? 'border-rose-400 focus:ring-rose-200'
                    : 'border-slate-300 focus:border-primary-500 focus:ring-primary-100'
                }`}
                aria-invalid={Boolean(errors.clientName)}
                aria-describedby={errors.clientName ? 'client-name-error' : undefined}
              />
              {errors.clientName && (
                <p
                  id="client-name-error"
                  className="mt-1 text-[11px] text-rose-600 flex items-center gap-1 font-medium"
                >
                  <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  <span>{errors.clientName}</span>
                </p>
              )}
            </div>

            {/* Deal Reference / Code */}
            <div className="lg:col-span-2">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="deal-code-input"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Deal Reference Code
                </label>
              </div>
              <input
                id="deal-code-input"
                type="text"
                value={clientInfo.dealCode}
                onChange={(e) => onChangeClientInfo('dealCode', e.target.value)}
                disabled={readOnly}
                placeholder="Enter deal code"
                className="w-full h-10 px-3.5 text-[14px] rounded-lg border border-slate-300 transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 font-mono focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100"
              />
            </div>

            {/* Reporting (Consolidation) Currency */}
            <div className="lg:col-span-3">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="reporting-currency-select"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Reporting Currency <span className="text-rose-500">*</span>
                </label>
              </div>
              <select
                id="reporting-currency-select"
                value={selectedCurrencyObj?.id || ''}
                onChange={(e) => handleCurrencySelect(e.target.value)}
                disabled={readOnly}
                className="w-full h-10 px-3.5 text-[14px] rounded-lg border border-slate-300 transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100 font-medium"
              >
                <option value="">
                  {currencyList.length === 0 ? '-- No currencies loaded --' : '-- Select currency --'}
                </option>
                {currencyList.map((currency) => (
                  <option key={currency.id} value={currency.id}>
                    {currency.code} — {currency.name}
                  </option>
                ))}
              </select>
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-12 gap-4 items-start">
            {/* Client / Customer Name Input */}
            <div className="lg:col-span-5">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="client-name-input"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Client / Customer Name <span className="text-rose-500">*</span>
                </label>
              </div>
              <input
                id="client-name-input"
                type="text"
                value={clientInfo.clientName}
                onChange={(e) => onChangeClientInfo('clientName', e.target.value)}
                disabled={readOnly}
                placeholder="Enter client name"
                className={`w-full h-10 px-3.5 text-[14px] rounded-lg border transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 focus:outline-none focus:ring-2 ${
                  errors.clientName
                    ? 'border-rose-400 focus:ring-rose-200'
                    : 'border-slate-300 focus:border-primary-500 focus:ring-primary-100'
                }`}
                aria-invalid={Boolean(errors.clientName)}
                aria-describedby={errors.clientName ? 'client-name-error' : undefined}
              />
              {errors.clientName && (
                <p
                  id="client-name-error"
                  className="mt-1 text-[11px] text-rose-600 flex items-center gap-1 font-medium"
                >
                  <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  <span>{errors.clientName}</span>
                </p>
              )}
            </div>

            {/* Deal Reference / Code */}
            <div className="lg:col-span-3">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="deal-code-input"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Deal Reference Code
                </label>
              </div>
              <input
                id="deal-code-input"
                type="text"
                value={clientInfo.dealCode}
                onChange={(e) => onChangeClientInfo('dealCode', e.target.value)}
                disabled={readOnly}
                placeholder="Enter deal code"
                className="w-full h-10 px-3.5 text-[14px] rounded-lg border border-slate-300 transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 font-mono focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100"
              />
            </div>

            {/* Reporting (Consolidation) Currency */}
            <div className="lg:col-span-4">
              <div className="flex items-center justify-between mb-1.5 h-5">
                <label
                  htmlFor="reporting-currency-select"
                  className="block text-[13px] font-semibold text-slate-700"
                >
                  Reporting Currency <span className="text-rose-500">*</span>
                </label>
              </div>
              <select
                id="reporting-currency-select"
                value={selectedCurrencyObj?.id || ''}
                onChange={(e) => handleCurrencySelect(e.target.value)}
                disabled={readOnly}
                className="w-full h-10 px-3.5 text-[14px] rounded-lg border border-slate-300 transition-colors bg-white disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed text-slate-900 focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100 font-medium"
              >
                <option value="">
                  {currencyList.length === 0 ? '-- No currencies loaded --' : '-- Select currency --'}
                </option>
                {currencyList.map((currency) => (
                  <option key={currency.id} value={currency.id}>
                    {currency.code} — {currency.name}
                  </option>
                ))}
              </select>
            </div>
          </div>
        )}

        {/* Clear indicator showing selected consolidation currency */}
        <div
          className="p-3.5 rounded-lg bg-primary-50/60 border border-primary-200/70 flex items-start gap-3"
          role="status"
          aria-live="polite"
        >
          <Globe2 className="w-4 h-4 text-primary-600 shrink-0 mt-0.5" aria-hidden="true" />
          <div className="text-[11px] text-slate-700 space-y-1">
            {selectedCurrencyObj ? (
              <>
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-semibold text-slate-900">
                    Consolidation Currency:
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-primary-600 text-white font-mono shadow-2xs">
                    {selectedCurrencyObj.code}{selectedCurrencyObj.symbol ? ` (${selectedCurrencyObj.symbol})` : ''}
                  </span>
                  <span className="text-[10px] text-slate-500">
                    ({selectedCurrencyObj.name})
                  </span>
                </div>
                <p className="text-[11px] text-slate-600 leading-relaxed">
                  Rate cards stay in their native currencies. Consolidated totals convert to{' '}
                  <strong className="text-slate-900">{selectedCurrencyObj.code}</strong> using FX rates from Rate Card &amp; Masters.
                </p>
              </>
            ) : (
              <p className="text-[11px] text-slate-600 leading-relaxed">
                {currencyList.length === 0
                  ? 'No currencies available. Add currencies on the Rate Card & Masters page.'
                  : 'Select the reporting currency for consolidated proposal totals.'}
              </p>
            )}
          </div>
        </div>

        {/* HubSpot CRM Synchronized Parameters */}
        {clientInfo.hubspot && (
          <div className="bg-slate-50 border border-slate-200 rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <div className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
                <span className="text-[12px] font-bold text-slate-900">
                  HubSpot CRM Synchronized Deal #{clientInfo.hubspot.hubspot_deal_id}
                </span>
                <span className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800 text-[10px] font-bold uppercase tracking-wider">
                  CRM Sourced
                </span>
              </div>
              {clientInfo.hubspot.imported_at && (
                <span className="text-[11px] text-slate-500">
                  Imported {clientInfo.hubspot.imported_at} {clientInfo.hubspot.imported_by ? `by ${clientInfo.hubspot.imported_by}` : ''}
                </span>
              )}
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-[12px]">
              <div>
                <span className="text-slate-400 text-[11px] block">Pipeline &amp; Stage</span>
                <span className="font-semibold text-slate-800">
                  {clientInfo.hubspot.stage || clientInfo.hubspot.pipeline || '—'}
                </span>
              </div>
              <div>
                <span className="text-slate-400 text-[11px] block">Hosting Model</span>
                <span className="font-semibold text-slate-800">
                  {clientInfo.hubspot.hosting_model || '—'}
                </span>
              </div>
              <div>
                <span className="text-slate-400 text-[11px] block">Product Solutions</span>
                <span className="font-semibold text-slate-800">
                  {clientInfo.hubspot.productsolutions || '—'}
                </span>
              </div>
              <div>
                <span className="text-slate-400 text-[11px] block">CRM Deal Currency</span>
                <span className="font-mono font-semibold text-slate-800">
                  {clientInfo.hubspot.currency || '—'}
                </span>
              </div>
            </div>

            {/* CRM Commercial Reference Benchmarks */}
            {(clientInfo.hubspot.tcv != null || clientInfo.hubspot.acv != null || clientInfo.hubspot.arr != null) && (
              <div className="p-3 bg-white rounded-lg border border-slate-200 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] font-bold uppercase tracking-wider text-slate-600">
                    CRM Commercial Reference Benchmarks
                  </span>
                  <span className="text-[10px] bg-slate-100 text-slate-600 px-2 py-0.5 rounded font-medium">
                    Reference Only — Pricing is Engine-Calculated
                  </span>
                </div>
                <div className="grid grid-cols-3 gap-2 text-[12px]">
                  <div className="bg-slate-50 p-2 rounded border border-slate-100">
                    <span className="text-slate-400 text-[10px] block font-semibold uppercase">CRM Target TCV</span>
                    <span className="font-mono font-bold text-slate-800 text-[13px]">
                      {clientInfo.hubspot.tcv != null ? `${clientInfo.hubspot.currency || ''} ${Number(clientInfo.hubspot.tcv).toLocaleString()}` : '—'}
                    </span>
                  </div>
                  <div className="bg-slate-50 p-2 rounded border border-slate-100">
                    <span className="text-slate-400 text-[10px] block font-semibold uppercase">CRM Target ACV</span>
                    <span className="font-mono font-bold text-slate-800 text-[13px]">
                      {clientInfo.hubspot.acv != null ? `${clientInfo.hubspot.currency || ''} ${Number(clientInfo.hubspot.acv).toLocaleString()}` : '—'}
                    </span>
                  </div>
                  <div className="bg-slate-50 p-2 rounded border border-slate-100">
                    <span className="text-slate-400 text-[10px] block font-semibold uppercase">CRM ARR</span>
                    <span className="font-mono font-bold text-slate-800 text-[13px]">
                      {clientInfo.hubspot.arr != null ? `${clientInfo.hubspot.currency || ''} ${Number(clientInfo.hubspot.arr).toLocaleString()}` : '—'}
                    </span>
                  </div>
                </div>
              </div>
            )}

            {/* Validation Notice if CRM Record is Missing Headcount */}
            {!clientInfo.hubspot.company_headcount_segment && !clientInfo.hubspot.headcount && (
              <div className="flex items-center gap-2 text-[11px] text-amber-800 bg-amber-50/80 border border-amber-200/80 rounded px-2.5 py-1.5">
                <AlertCircle className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                <span>
                  <strong>CRM Data Notice:</strong> Headcount segment was not specified in HubSpot deal properties. Please verify and enter target deployment volume below.
                </span>
              </div>
            )}

            {/* Notice if CRM Product Solution Requires Catalogue Mapping */}
            {clientInfo.hubspot.productsolutions && !clientInfo.hubspot.product_families?.length && (
              <div className="flex items-center gap-2 text-[11px] text-blue-800 bg-blue-50/80 border border-blue-200/80 rounded px-2.5 py-1.5">
                <AlertCircle className="w-3.5 h-3.5 text-blue-600 shrink-0" />
                <span>
                  <strong>Catalogue Assignment:</strong> CRM Solution '{clientInfo.hubspot.productsolutions}' is not directly mapped to a Deal Desk package. Select product lines in the configurator below.
                </span>
              </div>
            )}

            {clientInfo.hubspot.contacts && clientInfo.hubspot.contacts.length > 0 && (
              <div className="pt-2 border-t border-slate-200/60 flex items-center gap-2 flex-wrap text-[11px]">
                <span className="text-slate-500 font-medium">CRM Associated Contacts:</span>
                {clientInfo.hubspot.contacts.map((c, idx) => (
                  <span key={c.id || idx} className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white border border-slate-200 text-slate-700">
                    <strong>{c.name}</strong>
                    {c.email && <span className="text-slate-400">({c.email})</span>}
                    {c.is_primary && <span className="text-primary-600 font-bold ml-0.5 text-[9px] uppercase">Primary</span>}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Internal Deal Notes */}
        <div>
          <label
            htmlFor="client-notes-input"
            className="block text-[13px] font-semibold text-slate-700 mb-1.5"
          >
            Internal Deal Notes & Commercial Terms
            <span className="ml-1 font-normal text-slate-400 text-[11px]">(session only — not saved)</span>
          </label>
          <textarea
            id="client-notes-input"
            rows={2}
            value={clientInfo.notes || ''}
            onChange={(e) => onChangeClientInfo('notes', e.target.value)}
            placeholder="Add internal deal desk notes, scope restrictions, or contract requirements..."
            className="w-full px-3.5 py-2 text-[14px] rounded-lg border border-slate-300 transition-colors bg-white text-slate-900 focus:outline-none focus:border-primary-500 focus:ring-2 focus:ring-primary-100 resize-none leading-relaxed"
          />
        </div>
      </div>
    </section>
  )
}

export default ClientConfigCard
