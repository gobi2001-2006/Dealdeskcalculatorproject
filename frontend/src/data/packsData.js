/**
 * PACK BUILDER UI CONSTANTS AND HELPERS
 *
 * Colour presets and a display helper only. Packs always come from the backend
 * (/api/packs/); no demo packs are shipped with the app.
 */

export const PRESET_COLORS = [
  { name: 'Primary blue', hex: '#2C6691' },
  { name: 'Light blue', hex: '#64A0CC' },
  { name: 'Success green', hex: '#509625' },
  { name: 'Leave purple', hex: '#A220F6' },
  { name: 'Error red', hex: '#E86161' },
  { name: 'Secondary green', hex: '#C6CF58' },
  { name: 'Revision amber', hex: '#F0B46D' },
]

/**
 * Calculates counts of products by product type for a given list of product IDs.
 */
export function calculatePackTypeCounts(productIds = [], allProducts = []) {
  const selectedProducts = allProducts.filter((p) => productIds.includes(p.id))

  let nativeCount = 0
  let aiAgentCount = 0
  let partnerCount = 0

  for (const prod of selectedProducts) {
    if (prod.type === 'Adrenalin Native') {
      nativeCount++
    } else if (prod.type === 'AI Agent Module') {
      aiAgentCount++
    } else if (prod.type === 'Partner Integrated') {
      partnerCount++
    }
  }

  return {
    total: selectedProducts.length,
    native: nativeCount,
    aiAgent: aiAgentCount,
    partner: partnerCount,
  }
}
