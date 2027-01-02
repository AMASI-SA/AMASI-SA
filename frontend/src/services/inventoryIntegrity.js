import api from '../lib/api';

const base='/inventory-v2/integrity';
export const loadInventoryIntegrityContext=(config={})=>api.get(base+'/context',config).then(response=>response.data);
export const loadInventoryIntegrity=(params={},config={})=>api.get(base,{...config,params}).then(response=>response.data);
