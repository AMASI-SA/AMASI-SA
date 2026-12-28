import { inventoryLocationLabel } from './inventoryLocationLabel';

const bin = {id:'bin-211',name:'211',warehouse_name:'بيت العود'};

test('shows distinct products and pieces, not the number of lots or a mixed-unit total',()=>{
  expect(inventoryLocationLabel({...bin,occupancy_known:true,distinct_product_count:2,product_piece_count:86,total_quantity:91})).toBe('بيت العود · 211 · المنتجات: 2 · القطع: 86');
});
test('a proven empty bin displays zeroes, but unknown or malformed occupancy does not',()=>{
  expect(inventoryLocationLabel({...bin,occupancy_known:true,distinct_product_count:0,product_piece_count:0})).toContain('المنتجات: 0 · القطع: 0');
  expect(inventoryLocationLabel({...bin,occupancy_known:false,distinct_product_count:0,product_piece_count:0})).toContain('الإشغال غير مثبت');
  expect(inventoryLocationLabel({...bin,occupancy_known:true,distinct_product_count:1,product_piece_count:null})).toContain('الإشغال غير مثبت');
});
test('legacy response without occupancy remains readable without inventing a balance',()=>{
  expect(inventoryLocationLabel(bin)).toBe('بيت العود · 211');
});
