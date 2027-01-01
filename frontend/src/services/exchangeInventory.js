import api from '../lib/api';

const resource=caseId=>'/inventory-v2/exchanges/'+encodeURIComponent(String(caseId));
export const loadExchangeInventoryContext=(caseId,replacementOrderNumber='',config={})=>api.get(resource(caseId)+'/context',{
  ...config,params:replacementOrderNumber?{replacement_order_number:replacementOrderNumber}:{},
}).then(response=>response.data);
export const bindExchangeInventoryReplacement=(caseId,body)=>api.post(resource(caseId)+'/replacement-link',body).then(response=>response.data);
