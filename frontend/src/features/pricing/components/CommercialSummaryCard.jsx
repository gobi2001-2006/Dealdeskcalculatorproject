import {
  Clock,
  ArrowLeft,
  ArrowRight,
  Save,
  TrendingUp,
  CheckCircle2,
  RefreshCw,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { formatMoney, readCalculationTotals } from '../../../utils/calculationView'
import { formatContractYears } from '../../../utils/contractDuration'

const APPROVAL_STATUS_LABELS = {
  draft: 'Not submitted',
  submitted: 'In approval',
  approved: 'Approved',
  rejected: 'Returned',
}

export function CommercialSummaryCard({
  clientInfo,
  calculationSnapshot = null,
  isSaving = false,
  isCalculating = false,
  canEdit = true,
  onSavePrototype,
  onRecalculate = null,
}) {
  // Every figure below is read from the backend calculation result.
  const totals = readCalculationTotals(calculationSnapshot)
  const hasCalculation = Boolean(totals?.snapshotId)
  const repCurrency = totals?.currency || clientInfo?.reportingCurrency || ''
  // Only comparable when the CRM amount is in the reporting currency.
  const crm = clientInfo?.hubspot
  const tcvVariance =
    totals?.contractTotal != null && crm?.tcv != null && (!crm.currency || crm.currency === repCurrency)
      ? Number(totals.contractTotal) - Number(crm.tcv)
      : null
  const query = clientInfo?.proposalId ? `?proposalId=${clientInfo.proposalId}` : ''

  return (
    <section
      role="region"
      aria-label="Commercial Summary and Financial Metrics"
      className="bg-primary-600 text-white rounded-xl p-5 border border-white/25 shadow-md space-y-5"
    >
      {/* Header */}
      <div className="flex items-center justify-between pb-3 border-b border-white/25">
        <div>
          <h2 className="text-[16px] font-bold text-white tracking-wide flex items-center gap-2">
            <TrendingUp className="w-5 h-5 text-secondary" aria-hidden="true" />
            <span>Commercial Summary</span>
          </h2>
          <p className="text-[11px] text-white/85 mt-0.5">
            {clientInfo.clientName}
          </p>
        </div>
        <span className="px-2.5 py-0.5 rounded text-[10px] font-mono font-bold bg-white/10 text-secondary border border-white/25">
          {repCurrency}
        </span>
      </div>

      {/* Two-Column Financial Metric Rows */}
      <div className="space-y-3.5 text-[13px]">
        {/* Pricing FCV */}
        <div className="flex items-start justify-between gap-3">
          <span className="text-white/85 font-medium">
            Subscription FCV (Net, {formatContractYears(totals?.termMonths)}):
          </span>
          {hasCalculation ? (
            <span
              className="font-mono text-white font-semibold text-[13px] sm:text-[14px] text-right max-w-[180px] break-words"
              title="Net subscription FCV"
            >
              {formatMoney(totals.subscriptionContract, totals.currency)}
            </span>
          ) : (
            <span
              className="font-mono text-white/85 italic text-[12px] text-right max-w-[180px] break-words"
              title="Awaiting calculation"
            >
              Pending calculation
            </span>
          )}
        </div>

        {/* Service Fees */}
        <div className="flex items-start justify-between gap-3">
          <span className="text-white/85 font-medium">
            Professional Services:
          </span>
          {hasCalculation ? (
            <span
              className="font-mono text-white font-semibold text-[13px] sm:text-[14px] text-right max-w-[180px] break-words"
              title="Professional services total"
            >
              {formatMoney(totals.services, totals.currency)}
            </span>
          ) : (
            <span
              className="font-mono text-white/85 italic text-[12px] text-right max-w-[180px] break-words"
              title="Awaiting calculation"
            >
              Pending calculation
            </span>
          )}
        </div>

        {/* Divider */}
        <div className="border-t border-white/25 my-1" />

        {/* Total Revenue in Reporting Currency */}
        <div className="flex items-start justify-between gap-3 pt-1">
          <div>
            <span className="text-[14px] sm:text-[15px] font-bold text-white block">
              Total Contract Revenue
            </span>
            <span className="text-[10px] text-white/85 font-mono">
              (Consolidated in {repCurrency})
            </span>
          </div>
          {hasCalculation && totals.contractTotal != null ? (
            <span
              className="text-[16px] sm:text-[18px] font-bold text-secondary font-mono text-right max-w-[180px] break-words"
              title="Total contract revenue"
            >
              {formatMoney(totals.contractTotal, totals.currency)}
            </span>
          ) : (
            <span
              className="text-[16px] sm:text-[18px] font-bold text-secondary font-mono text-right max-w-[180px] break-words"
              title="Awaiting calculation"
            >
              Pending calculation
            </span>
          )}
        </div>

        {/* Gross Margin */}
        <div className="flex items-center justify-between gap-3 pt-1">
          <span className="text-white/85 font-medium">
            Gross Margin (%):
          </span>
          <span className="px-2.5 py-0.5 rounded text-[10px] font-mono text-white/85 bg-white/10 border border-white/25">
            Not available
          </span>
        </div>

        {/* Calculation Status */}
        <div className="flex items-center justify-between gap-3 pt-1">
          <span className="text-white/85 font-medium">
            Calculation Status:
          </span>
          {hasCalculation ? (
            <span className="inline-flex items-center gap-1.5 text-[11px] text-secondary font-medium">
              <CheckCircle2 className="w-4 h-4 text-secondary" aria-hidden="true" />
              <span>
                {totals.isStale ? 'Outdated' : 'Calculated'} (Snapshot #{totals.snapshotId})
              </span>
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 text-[11px] text-amber-200 font-medium">
              <Clock className="w-3.5 h-3.5 text-amber-200" aria-hidden="true" />
              <span>Pending calculation</span>
            </span>
          )}
        </div>

        {/* Approval Decision Status */}
        <div className="flex items-center justify-between gap-3 pt-1">
          <span className="text-white/85 font-medium">
            Approval Status:
          </span>
          <span className="px-2.5 py-0.5 rounded text-[10px] font-semibold bg-white/10 text-white/85 border border-white/25">
            {APPROVAL_STATUS_LABELS[clientInfo?.status] || '—'}
          </span>
        </div>
      </div>

      {/* CRM Reference Comparison (when deal is imported from HubSpot) */}
      {clientInfo?.hubspot && (clientInfo.hubspot.tcv != null || clientInfo.hubspot.acv != null) && (
        <div className="pt-3 border-t border-white/25 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-bold text-white/85 uppercase tracking-wider">
              CRM Benchmarks Comparison
            </span>
            <span className="text-[9px] bg-white/10 text-white/85 border border-white/25 px-1.5 py-0.5 rounded">
              Ref Only
            </span>
          </div>
          <div className="space-y-1.5 text-[11px] bg-white/10 p-2.5 rounded-lg border border-white/25 font-mono">
            {clientInfo.hubspot.acv != null && (
              <div className="flex items-center justify-between text-white/85">
                <span className="text-white/85 font-sans">CRM Target ACV:</span>
                <span>{clientInfo.hubspot.currency || repCurrency} {Number(clientInfo.hubspot.acv).toLocaleString()}</span>
              </div>
            )}
            {clientInfo.hubspot.tcv != null && (
              <div className="flex items-center justify-between text-white/85">
                <span className="text-white/85 font-sans">CRM Target TCV:</span>
                <span>{clientInfo.hubspot.currency || repCurrency} {Number(clientInfo.hubspot.tcv).toLocaleString()}</span>
              </div>
            )}
            {hasCalculation && tcvVariance !== null && (
              <div className="flex items-center justify-between pt-1 border-t border-white/25">
                <span className="text-white/85 font-sans">TCV Variance:</span>
                <span className={tcvVariance >= 0 ? 'text-secondary font-semibold' : 'text-amber-200 font-semibold'}>
                  {tcvVariance >= 0 ? '+' : ''}
                  {formatMoney(tcvVariance, repCurrency)}
                </span>
              </div>
            )}
          </div>
          <p className="text-[9px] text-white/75 italic">
            CRM metrics are for comparison only and do not alter calculated proposal prices.
          </p>
        </div>
      )}

      {/* Financial Disclaimer */}
      <p className="text-[10px] text-white/75 italic leading-relaxed pt-2 border-t border-white/25">
        All totals and margins reflect the latest calculated snapshot.
      </p>

      {/* Action Buttons */}
      <div className="space-y-2.5 pt-2 border-t border-white/25">
        {canEdit ? (
          <button
            type="button"
            onClick={onSavePrototype}
            disabled={isSaving || isCalculating}
            className="w-full inline-flex items-center justify-center gap-2 py-2.5 text-[13px] font-semibold rounded-lg bg-white hover:bg-secondary-light disabled:opacity-60 disabled:cursor-not-allowed text-primary-600 shadow-2xs transition-colors focus:outline-none focus:ring-2 focus:ring-primary-500 cursor-pointer"
          >
            {isSaving ? (
              <>
                <RefreshCw className="w-4 h-4 animate-spin" aria-hidden="true" />
                <span>Saving & Calculating...</span>
              </>
            ) : (
              <>
                <Save className="w-4 h-4" aria-hidden="true" />
                <span>Save Discounts &amp; Recalculate</span>
              </>
            )}
          </button>
        ) : (
          <div className="p-2.5 rounded-lg bg-white/10 border border-white/25 text-[11px] text-white/85 text-center">
            Read-only mode: Discount editing is restricted.
          </div>
        )}

        {onRecalculate && canEdit && (
          <button
            type="button"
            onClick={onRecalculate}
            disabled={isSaving || isCalculating}
            className="w-full inline-flex items-center justify-center gap-1.5 py-2 text-[12px] font-semibold rounded-lg bg-white/10 hover:bg-white/20 text-secondary border border-white/25 disabled:opacity-60 disabled:cursor-not-allowed transition-colors cursor-pointer"
          >
            <RefreshCw className={`w-4 h-4 ${isCalculating ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>Recalculate with Discounts</span>
          </button>
        )}

        <div className="grid grid-cols-2 gap-2">
          <Link
            to={`/calculator${query}`}
            className="inline-flex items-center justify-center gap-1 py-2 text-[12px] font-medium rounded-lg bg-white/10 hover:bg-white/20 text-white/85 border border-white/25 transition-colors"
          >
            <ArrowLeft className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Configurator</span>
          </Link>

          <Link
            to={`/proposals${query}`}
            className="inline-flex items-center justify-center gap-1 py-2 text-[12px] font-semibold rounded-lg bg-white/10 hover:bg-white/20 text-secondary border border-white/25 transition-colors"
          >
            <span>Summary</span>
            <ArrowRight className="w-3.5 h-3.5" aria-hidden="true" />
          </Link>
        </div>
      </div>
    </section>
  )
}

export default CommercialSummaryCard
