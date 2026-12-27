// Counts describe the physical contents of this bin, not available-to-sell.
// A missing or unproven occupancy must never be displayed as an empty bin.
export function inventoryLocationLabel(location) {
  const name = location.name || location.display_code || location.code || location.id;
  const base = [location.warehouse_name, name].filter(Boolean).join(' · ');
  if (location.occupancy_known === undefined) return base;
  if (location.occupancy_known !== true ||
      !Number.isSafeInteger(location.distinct_product_count) || location.distinct_product_count < 0 ||
      !Number.isSafeInteger(location.product_piece_count) || location.product_piece_count < 0) {
    return base + ' · الإشغال غير مثبت';
  }
  return base + ' · المنتجات: ' + location.distinct_product_count + ' · القطع: ' + location.product_piece_count;
}
