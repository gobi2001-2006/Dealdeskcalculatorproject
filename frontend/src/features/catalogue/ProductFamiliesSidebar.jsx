import {
  Layers,
  Users,
  Building,
  DollarSign,
  Award,
  Clock,
  Briefcase,
  Sparkles,
  ShieldCheck,
  HeartHandshake,
  Plus,
} from 'lucide-react'

const ICON_MAP = {
  Users,
  Building,
  DollarSign,
  Award,
  Clock,
  Briefcase,
  Sparkles,
  ShieldCheck,
  Layers,
  HeartHandshake,
}

export function ProductFamiliesSidebar({
  families = [],
  products = [],
  selectedFamilyId = 'all',
  onSelectFamily,
  onOpenAddFamily,
}) {
  const totalCount = products.length

  const getFamilyCount = (familyId) => {
    return products.filter((p) => p.familyId === familyId).length
  }

  return (
    <aside
      aria-label="L1 Product Families"
      className="w-72 bg-white border-r border-slate-200 flex flex-col justify-between shrink-0 select-none overflow-hidden"
    >
      {/* Top Section: Header & Family List */}
      <div className="flex-1 flex flex-col min-h-0 overflow-y-auto">
        <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-600">
            L1 PRODUCT FAMILIES
          </span>
          <span className="text-[10px] font-mono text-slate-500 bg-slate-100 px-2 py-0.5 rounded">
            {families.length}
          </span>
        </div>

        <nav aria-label="Product Families List" className="py-2 space-y-1">
          {/* All Products entry */}
          <button
            type="button"
            onClick={() => onSelectFamily('all')}
            className={`w-full flex items-center justify-between px-4 py-2.5 text-[13px] text-left transition-colors cursor-pointer ${
              selectedFamilyId === 'all'
                ? 'bg-primary-100 border-l-4 border-secondary text-primary-600 font-semibold pl-3'
                : 'text-slate-700 hover:text-slate-900 hover:bg-slate-50 border-l-4 border-transparent'
            }`}
          >
            <div className="flex items-center gap-3 min-w-0">
              <Layers
                className={`w-4 h-4 shrink-0 ${
                  selectedFamilyId === 'all' ? 'text-primary-600' : 'text-slate-400'
                }`}
                aria-hidden="true"
              />
              <span className="truncate">All Products</span>
            </div>
            <span
              className={`text-[10px] px-2.5 py-0.5 rounded-full font-mono font-medium ${
                selectedFamilyId === 'all'
                  ? 'bg-primary-100 text-primary-800'
                  : 'bg-slate-100 text-slate-500'
              }`}
            >
              {totalCount}
            </span>
          </button>

          {/* Individual Families */}
          {families.map((family) => {
            const Icon = ICON_MAP[family.iconName] || Layers
            const count = getFamilyCount(family.id)
            const isActive = selectedFamilyId === family.id

            return (
              <button
                key={family.id}
                type="button"
                onClick={() => onSelectFamily(family.id)}
                className={`w-full flex items-center justify-between px-4 py-2.5 text-[13px] text-left transition-colors cursor-pointer ${
                  isActive
                    ? 'bg-primary-100 border-l-4 border-secondary text-primary-600 font-semibold pl-3'
                    : 'text-slate-700 hover:text-slate-900 hover:bg-slate-50 border-l-4 border-transparent'
                }`}
              >
                <div className="flex items-center gap-3 min-w-0">
                  <Icon
                    className={`w-4 h-4 shrink-0 ${
                      isActive ? 'text-primary-600' : 'text-slate-400'
                    }`}
                    aria-hidden="true"
                  />
                  <span className="truncate" title={family.name}>
                    {family.name}
                  </span>
                </div>
                <span
                  className={`text-[10px] px-2.5 py-0.5 rounded-full font-mono font-medium ${
                    isActive
                      ? 'bg-primary-100 text-primary-800'
                      : 'bg-slate-100 text-slate-500'
                  }`}
                >
                  {count}
                </span>
              </button>
            )
          })}
        </nav>
      </div>

      {/* Bottom Pinned: + Add Family Button */}
      <div className="p-3 border-t border-slate-200 bg-slate-50/70 shrink-0">
        <button
          type="button"
          onClick={onOpenAddFamily}
          className="w-full py-2.5 px-3 text-[13px] font-semibold rounded-full border border-primary-600 bg-white text-primary-600 shadow-2xs transition-all flex items-center justify-center gap-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-600 cursor-pointer hover:border-primary-400 hover:text-primary-400"
          aria-label="Add a new product family"
        >
          <Plus className="w-4 h-4 text-slate-600" aria-hidden="true" />
          <span>Add Family</span>
        </button>
      </div>
    </aside>
  )
}

export default ProductFamiliesSidebar
