import asyncio
import copy
import pytest
from erp_opening_masters import page,enabled,FEATURE,SPECS

class Cursor:
    def __init__(self,rows):self.rows=rows
    def sort(self,key,order):
        assert order==1;self.rows.sort(key=lambda r:r[key]);return self
    def limit(self,n):assert 1<=n<=51;self.cap=n;return self
    def max_time_ms(self,n):assert n==1500;return self
    async def to_list(self,*,length):
        assert length==self.cap;return copy.deepcopy(self.rows[:length])
class Collection:
    def __init__(self,db,name):self.db=db;self.name=name
    def find(self,q,p):
        assert q["user_id"]=="owner" and p["_id"]==0
        assert not set(p)&{"balance","opening_balance","current_balance","private_profile_ciphertext","identity_keys","email","phone","access_token","cost","salary"}
        self.db.reads.append((self.name,q,p));out=[]
        for r in self.db.data.get(self.name,[]):
            if r.get("user_id")!="owner":continue
            good=True
            for k,v in q.items():
                if isinstance(v,dict):
                    if "$type" in v and not isinstance(r.get(k),str):good=False
                    if "$gt" in v and not (isinstance(r.get(k),str) and r[k]>v["$gt"]):good=False
                    if "$in" in v and r.get(k) not in v["$in"]:good=False
                elif r.get(k)!=v:good=False
            if good:out.append({k:copy.deepcopy(v) for k,v in r.items() if p.get(k)==1})
        return Cursor(out)
class DB:
    def __init__(self,data):self.data=data;self.reads=[]
    def __getitem__(self,key):
        assert key in {s[0] for s in SPECS.values()}
        return Collection(self,key)
def run(db,s,**kw):return asyncio.run(page(db,"owner",s,**kw))
def bank(i,**kw):return dict(user_id="owner",id=i,name="بنك تجريبي",account_type="bank",currency="SAR",status="active",**kw)

def test_feature_disabled(monkeypatch):
    monkeypatch.delenv(FEATURE,raising=False);assert not enabled()
    monkeypatch.setenv(FEATURE,"true");assert enabled()
def test_bank_namespaces_no_balance():
    r=bank("same",opening_balance=999,iban="private")
    db=DB({k:[r] for k in ("accounts","mz2_financial_accounts","mz2_operational_bank_accounts")})
    before=copy.deepcopy(db.data)
    assert [run(db,s)["items"][0]["source_id"] for s in ("bank_native","bank_legacy","bank_operational")]==["same","account:same","operational-bank:same"]
    assert db.data==before
def test_bounded_keyset_not_complete():
    db=DB({"accounts":[bank("b"),bank("c"),bank("a"),dict(bank("z"),user_id="other")]})
    a=run(db,"bank_legacy",limit=2);b=run(db,"bank_legacy",after=a["next_after"],limit=2)
    assert a["next_after"]=="b" and b["next_after"] is None
    assert [r["source_id"] for r in a["items"]+b["items"]]==["account:a","account:b","account:c"]
    assert not b["directory_complete"] and not b["financial_state_read"]
def test_duplicate_lookahead_and_invalid_limit():
    db=DB({"accounts":[bank("a"),bank("a")]})
    with pytest.raises(ValueError,match="identity_ambiguous"):run(db,"bank_legacy",limit=1)
    for n in (0,51,True):
        with pytest.raises(ValueError):run(db,"bank_legacy",limit=n)
def test_inactive_supplier_no_balance_read():
    db=DB({"mezan_suppliers_v2":[dict(user_id="owner",id="s",company_name="مورد",status="inactive",current_balance=999)]})
    p=run(db,"supplier");assert p["items"][0]["state"]=="inactive"
    assert [x[0] for x in db.reads]==["mezan_suppliers_v2"] and not p["posting_authorized"]
def test_customer_private_profile_never_projected():
    db=DB({"mezan_customer_identities_v1":[dict(user_id="owner",customer_identity_id="cust_test",private_profile_ciphertext="PRIVATE",name="PRIVATE")]})
    r=run(db,"customer")
    assert set(db.reads[0][2])=={"_id","user_id","customer_identity_id"} and "PRIVATE" not in str(r)
def test_provider_registry_never_claimed_connected():
    db=DB({});r=run(db,"provider_registry")
    assert len(r["items"])==5 and all(x["state"]=="unverified" for x in r["items"]) and not db.reads
def test_separate_ad_account_identity_currency():
    db=DB({"mezan_integration_accounts_v2":[dict(user_id="owner",mezan_integration_account_id="a1",display_name="Snap SAR",provider="snapchat_ads",currency="SAR",status="active",connection_status="connected",access_token="private"),
        dict(user_id="owner",mezan_integration_account_id="a2",display_name="Snap USD",provider="snapchat_ads",currency="USD",status="active",connection_status="connected")]})
    p=run(db,"advertising_account")
    assert [(x["source_id"],x["currency"]) for x in p["items"]]==[("a1","SAR"),("a2","USD")]
    assert not any(x["native_route_verified"] for x in p["items"])
def test_unknown_section_fails_without_db():
    db=DB({})
    with pytest.raises(ValueError):run(db,"unified_orders")
    assert not db.reads
