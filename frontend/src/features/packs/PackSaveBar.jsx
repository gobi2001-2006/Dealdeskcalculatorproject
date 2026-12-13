import { Save } from 'lucide-react'

export function PackSaveBar({
  typeCounts = { total: 0, native: 0, aiAgent: 0, partner: 0 },
  onSave,
  onCancel,
  isSaving = false,
}) {
  return (
    <footer
      aria-label="Pack Builder Action Bar"
      className="bg-white text-slate-900 border-t border-slate-200 px-4 sm:px-6 py-2.5 shrink-0 flex items-center justify-between select-none z-20 shadow-md"
    >
      {/* Four Live Counters */}
      <div className="flex items-center gap-4 sm:gap-6 overflow-x-auto py-1 text-[11px]">
        {/* Total Products */}
        <div className="flex items-center gap-2">
          <span className="text-[10px] uppercase font-semibold tracking-wider text-slate-500">
            Products:
          </span>
          <span className="font-mono text-[13px] font-bold text-slate-900 bg-slate-100 px-2.5 py-0.5 rounded border border-slate-200">
            {typeCounts.total}
          </span>
        </div>

        {/* Adrenalin Native */}
        <div className="flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-blue-500 shrink-0" aria-hidden="true" />
          <span className="text-[11px] font-medium text-slate-500">
            Adrenalin:
          </span>
          <span className="font-mono text-[11px] font-semibold text-blue-600">
            {typeCounts.native}
          </span>
        </div>

        {/* AI Agent Module */}
        <div className="flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-purple-500 shrink-0" aria-hidden="true" />
          <span className="text-[11px] font-medium text-slate-500">
            AI Agent:
          </span>
          <span className="font-mono text-[11px] font-semibold text-purple-600">
            {typeCounts.aiAgent}
          </span>
        </div>

        {/* Partner Integrated */}
        <div className="flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-primary-500 shrink-0" aria-hidden="true" />
          <span className="text-[11px] font-medium text-slate-500">
            Partner:
          </span>
          <span className="font-mono text-[11px] font-semibold text-primary-600">
            {typeCounts.partner}
          </span>
        </div>
      </div>

      {/* Save Pack Action Button & Cancel */}
      <div className="flex items-center gap-3 shrink-0 pl-3">
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            className="px-4 py-2 text-[13px] font-semibold rounded-lg text-slate-500 hover:text-primary-600 hover:bg-slate-100 transition-colors cursor-pointer"
          >
            Cancel
          </button>
        )}
        <button
          type="button"
          onClick={onSave}
          disabled={isSaving}
          className="inline-flex items-center gap-2 px-5 py-2.5 text-[13px] font-bold rounded-full bg-primary-600 hover:bg-primary-400 active:bg-primary-700 text-white shadow-xs transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-400 disabled:opacity-50 cursor-pointer"
        >
          <Save className="w-4 h-4" aria-hidden="true" />
          <span>Save Pack</span>
        </button>
      </div>
    </footer>
  )
}

export default PackSaveBar
