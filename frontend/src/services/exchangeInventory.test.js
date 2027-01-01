import api from '../lib/api';
import {loadExchangeInventoryContext,bindExchangeInventoryReplacement} from './exchangeInventory';
jest.mock('../lib/api',()=>({get:jest.fn(),post:jest.fn()}));
afterEach(()=>jest.resetAllMocks());
test('context is a bounded GET with the existing case and exact optional replacement number',async()=>{
  api.get.mockResolvedValue({data:{read_only:true}});
  const signal=new AbortController().signal;
  expect(await loadExchangeInventoryContext('case/one','200',{signal})).toEqual({read_only:true});
  expect(api.get).toHaveBeenCalledWith('/inventory-v2/exchanges/case%2Fone/context',{signal,params:{replacement_order_number:'200'}});
  expect(api.post).not.toHaveBeenCalled();
});
test('binding posts the reviewed immutable body to the existing case without order creation',async()=>{
  api.post.mockResolvedValue({data:{linked:true}});
  const body={request_id:'uuid',replacement_order_number:'200',lines:[]};
  expect(await bindExchangeInventoryReplacement('case1',body)).toEqual({linked:true});
  expect(api.post).toHaveBeenCalledWith('/inventory-v2/exchanges/case1/replacement-link',body);
  expect(api.get).not.toHaveBeenCalled();
});
