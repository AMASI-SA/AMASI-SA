// Review-only offline inventory helper. No network, database, writes, totals, or posting.
// Input must be a separately authorized, complete normalized typed capture: all owner bindings (including inactive),
// owner integration accounts, and hydrated state. Do not infer completeness from empty arrays.
// Returned details are PRIVATE; never log/commit real inputs or output. This helper is not an accepted capture route.
// Historical bindings absent from capture remain unresolved. This does not authorize consolidation or replace typed-week comparison.
function inspectTikTokHistory(input) {
  const record = x => x !== null && typeof x === "object" && !Array.isArray(x);
  const id = x => typeof x === "string" && x.length > 0 && x === x.trim();
  const date = x => /^\d{4}-\d{2}-\d{2}$/.test(x) && Number.isFinite(Date.parse(x)) && new Date(x).toISOString().slice(0,10) === x;
  const currency = x => typeof x==="string" && /^[A-Z]{3}$/.test(x);
  const zone = x => { if(!id(x))return false;try{new Intl.DateTimeFormat("en",{timeZone:x});return true;}catch{return false;} };
  const instant = x => typeof x==="string" && /T.*(?:Z|[+-]\d{2}:\d{2})$/.test(x) && Number.isFinite(Date.parse(x));
  const positiveRate = x => (typeof x==="string" || typeof x==="number") && /^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(String(x)) && Number.isFinite(Number(x)) && Number(x)>0;
  const nonempty = x => record(x)?Object.keys(x).length>0:Array.isArray(x)?x.length>0:!!x;
  const stable = x => Array.isArray(x)?x.map(stable):record(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,stable(x[k])])):x;
  const fxFields = ["fx_rate","fx_source","fx_at","fx_date","fx_snapshot_id","fx_evidence"];
  const active = b => !["inactive","archived","deleted","hidden","suspended"].includes(b.status) && b.active !== false && b.is_active !== false && !["archived","deleted","is_archived","is_deleted"].some(k=>b[k]);
  const fail = code => { throw new Error(code); };
  // Engine money fields are persisted as nonnegative decimal strings with two places.
  // Never coerce a missing value to zero or sum binary floats.
  const cents = x => typeof x==="string" && /^\d+\.\d{2}$/.test(x) ? BigInt(x.replace(".","")) : null;
  if (!record(input) || !id(input.owner) || !record(input.state) || input.state.owner_id !== input.owner ||
      !Number.isInteger(input.state.revision) || input.state.status !== "active" ||
      !record(input.state.engine) || !record(input.state.engine.ad_days) || !record(input.state.engine.obligations) ||
      !record(input.state.openings) || !Array.isArray(input.state.movements) || !Array.isArray(input.bindings) ||
      !Array.isArray(input.accounts)) fail("typed_owner_state_required");
  const {owner,state,bindings,accounts} = input;
  // Require a complete, owner-verified, normalized read; this is not a capture tool.
  if (input.complete !== true) fail("input_completeness_unproved");
  const byId = new Map(), groups = new Map(), blockers = new Set();
  for (const a of accounts) if (!record(a) || a.user_id!==owner) fail("account_owner_invalid");
  for (const b of bindings) {
    if (!record(b) || b.user_id !== owner || !id(b._id) || !id(b.platform)) fail("binding_owner_or_identity_invalid");
    if (byId.has(b._id)) fail("duplicate_binding_identity");
    byId.set(b._id,b);
    if (b.platform !== "tiktok") continue;
    if (!id(b.platform_account_id) || !id(b.integration_account_id) || !b.confirmed_by || !b.confirmed_at) {
      blockers.add("tiktok_binding_authority_unproved"); continue;
    }
    const g = groups.get(b.platform_account_id) || {external_account_id:b.platform_account_id,bindings:[],days:new Map()};
    const matches = accounts.filter(a=>a.mezan_integration_account_id===b.integration_account_id && a.provider==="tiktok_ads" && a.external_account_id===b.platform_account_id);
    const a = matches.length===1?matches[0]:null;
    if (active(b) && (!a || a.connection_status!=="connected" || !id(a.currency) || !id(a.timezone))) blockers.add("active_native_account_unproved");
    g.bindings.push({binding_id:b._id,integration_account_id:b.integration_account_id,active:active(b),
      native_currency:a?.currency??null,timezone:a?.timezone??null,funding_mode:b.funding_mode??null,
      funding_policy:b.funding_policy??null,confirmed_at:b.confirmed_at});
    groups.set(b.platform_account_id,g);
  }
  // Index live advertising parts independently of the day marker. An orphan must never disappear from inventory.
  const indexedParts = new Map();
  for (const [partKey,p] of Object.entries(state.engine.obligations)) {
    if (!record(p)) { if (partKey.startsWith("advertising:")) blockers.add("saved_ad_part_identity_invalid"); continue; }
    if (p.derived_credit) continue;
    if (p.kind!=="advertising" && !partKey.startsWith("advertising:")) continue;
    const m=/^advertising:(.+):(\d{4}-\d{2}-\d{2})(?::(wallet|credit))?$/.exec(partKey);
    if (!m || !date(m[2])) { blockers.add("saved_ad_part_identity_invalid"); continue; }
    const b=byId.get(m[1]);
    if (!b) { blockers.add("saved_ad_part_binding_unresolved"); continue; }
    if (b.platform!=="tiktok") continue;
    if (p.superseded) {
      if (cents(p.confirmed)!==0n || cents(p.expected)!==0n) blockers.add("superseded_tiktok_part_nonzero_or_unproved");
      continue;
    }
    const key="advertising:"+m[1]+":"+m[2];
    if (!Object.hasOwn(state.engine.ad_days,key)) blockers.add("orphan_tiktok_obligation");
    const rows=indexedParts.get(key)||[];
    rows.push([partKey,p]); indexedParts.set(key,rows);
  }
  // Exact saved native-day keys are the authority, not the current destination party.
  for (const [key,marker] of Object.entries(state.engine.ad_days)) {
    const m = /^advertising:(.+):(\d{4}-\d{2}-\d{2})$/.exec(key);
    if (!m || !date(m[2]) || !record(marker)) { blockers.add("saved_ad_day_identity_invalid"); continue; }
    const b=byId.get(m[1]);
    if (!b) { blockers.add("saved_ad_day_binding_unresolved"); continue; }
    if (b.platform!=="tiktok") continue;
    const g=groups.get(b.platform_account_id);
    if (!g) { blockers.add("saved_tiktok_binding_unproved"); continue; }
    const entries=indexedParts.get(key)||[];
    const parts=entries.map(([,p])=>p);
    const keys=new Set(entries.map(([k])=>k));
    const split=marker.funding_type==="hybrid" && marker.funding_policy!=="wallet_first";
    if (!["prepaid","postpaid","hybrid"].includes(marker.funding_type) ||
        (split ? keys.size!==2 || !keys.has(key+":wallet") || !keys.has(key+":credit") : keys.size!==1 || !keys.has(key))) blockers.add("saved_tiktok_part_topology_unproved");
    if (!parts.length || parts.some(p=>p.ad_day_id!==key || p.business_date!==m[2] || p.party_type!=="ad_account" || !id(p.party_id) || !id(p.currency))) blockers.add("saved_tiktok_parts_unproved");
    // Validate the saved day marker against its actual active parts. This is
    // internal consistency only, not proof of the original external spend.
    const markerAmount=cents(marker.amount);
    const typesOK=entries.every(([k,p])=>p.funding_type===(split ? (k.endsWith(":wallet")?"prepaid":"postpaid") : (marker.funding_policy==="wallet_first"?"wallet_first":marker.funding_type)));
    if (!typesOK || (marker.funding_policy==="wallet_first" && marker.funding_type!=="hybrid")) blockers.add("saved_tiktok_funding_side_unproved");
    let total=0n, valid=markerAmount!==null && typeof marker.closed==="boolean" && parts.length>0;
    for(const p of parts) {
      const confirmed=cents(p.confirmed), expected=cents(p.expected);
      if(confirmed===null || expected===null || (marker.closed===true ? expected!==0n : confirmed!==0n)) valid=false;
      else total+=marker.closed===true?confirmed:expected;
    }
    if(!valid || total!==markerAmount) blockers.add("saved_tiktok_day_amount_unproved");
    if(new Set(parts.map(p=>p.currency)).size>1) blockers.add("saved_tiktok_part_currency_conflict");
    // Preserve the historical currency, native day zone and FX basis as saved;
    // never infer a closed day's conversion from today's connected account.
    if(!zone(marker.timezone) || parts.some(p=>!currency(p.currency) || p.original_currency!==p.currency || p.timezone!==marker.timezone))
      blockers.add("saved_tiktok_native_identity_unproved");
    const foreign=parts.filter(p=>currency(p.currency)&&p.currency!=="SAR");
    if(foreign.some(p=>!positiveRate(p.fx_rate) || !id(p.fx_source) || !id(p.fx_snapshot_id) ||
        !nonempty(p.fx_evidence) || p.fx_date!==m[2] || !instant(p.fx_at) ||
        !instant(marker.observed_at) || Date.parse(p.fx_at)>Date.parse(marker.observed_at) || cents(p.sar_amount)===null))
      blockers.add("saved_tiktok_fx_basis_unproved");
    const fxVectors=new Set(foreign.map(p=>JSON.stringify(stable(Object.fromEntries(fxFields.map(k=>[k,p[k]??null]))))));
    if(fxVectors.size>1) blockers.add("saved_tiktok_fx_basis_conflict");
    const day = g.days.get(m[2]) || [];
    day.push({binding_id:b._id,ad_day_id:key,closed:marker.closed===true,timezone:marker.timezone??null,parts:parts.map(p=>({party_id:p.party_id,currency:p.currency,original_currency:p.original_currency??null,timezone:p.timezone??null,confirmed:p.confirmed??null,expected:p.expected??null,sar_amount:p.sar_amount??null,fx_snapshot_id:p.fx_snapshot_id??null,funding_type:p.funding_type??null}))});
    g.days.set(m[2],day);
  }
  // A consolidated financial party can be linked to several advertisers. Party-level
  // funds must be inventoried once, never attributed independently to each source.
  const partySources=new Map();
  for (const g of groups.values()) {
    const ids=new Set(g.bindings.map(b=>b.binding_id));
    for(const rows of g.days.values()) for(const row of rows) for(const p of row.parts) if(id(p.party_id)) ids.add(p.party_id);
    for(const party of ids) {
      const sources=partySources.get(party)||new Set();
      sources.add(g.external_account_id); partySources.set(party,sources);
    }
  }
  const financialParties=[];
  const references=new Map();
  for(const [party,sources] of partySources) {
    const crossPlatform=byId.has(party)&&byId.get(party).platform!=="tiktok";
    if(crossPlatform) blockers.add("tiktok_financial_party_cross_platform");
    if(sources.size>1) blockers.add("shared_tiktok_party_funding_requires_reconciliation");
    const openings=Object.values(state.openings).filter(p=>record(p)&&p.party_type==="ad_account"&&p.party_id===party);
    const movements=state.movements.filter(p=>record(p)&&p.party_type==="ad_account"&&p.party_id===party);
    const refs={opening_refs:openings.map(p=>({id:p.id??null,party_id:p.party_id,currency:p.currency??null})),
      movement_refs:movements.map(p=>({id:p.id??null,party_id:p.party_id,currency:p.currency??null,occurred_at:p.occurred_at??null}))};
    // Conflicting cross-platform identity is not TikTok funding evidence.
    const safeRefs=crossPlatform?{opening_refs:[],movement_refs:[]}:refs;
    financialParties.push({party_id:party,external_account_ids:[...sources].sort(),shared:sources.size>1,cross_platform_conflict:crossPlatform,...safeRefs});
    if(sources.size===1&&!crossPlatform) references.set(party,safeRefs);
  }
  const result=[];
  for (const g of groups.values()) {
    if (g.bindings.filter(b=>b.active).length!==1) blockers.add("active_tiktok_binding_ambiguous");
    if (g.bindings.length>1) blockers.add("historical_alias_requires_reconciliation");
    const days=[...g.days].sort((a,b)=>a[0].localeCompare(b[0])).map(([business_date,rows])=>({business_date,rows}));
    if (days.some(d=>d.rows.length>1)) blockers.add("duplicate_native_advertiser_day_keys");
    const parties=new Set(g.bindings.map(b=>b.binding_id));
    for(const d of days) for(const row of d.rows) for(const p of row.parts) if(id(p.party_id)) parties.add(p.party_id);
    // For source-level views only return unambiguous party references.
    // All party references (including shared parties) appear once in financial_parties.
    result.push({external_account_id:g.external_account_id,bindings:g.bindings,days,
      financial_party_ids:[...parties].sort(),
      opening_refs:[...parties].flatMap(p=>references.get(p)?.opening_refs??[]),
      movement_refs:[...parties].flatMap(p=>references.get(p)?.movement_refs??[])});
  }
  return {read_only:true,revision:state.revision,financial_acceptance:false,posting_authorized:false,
    blockers:[...blockers].sort(),advertisers:result,financial_parties:financialParties};
}

function selfTest() {
  const assert=(x)=>{if(!x)throw new Error("assertion failed")};
  const binding=(key,external,enabled=true)=>({_id:key,user_id:"synthetic-owner",platform:"tiktok",platform_account_id:external,integration_account_id:"i-"+key,confirmed_by:"synthetic-owner",confirmed_at:"2026-11-01T00:00:00Z",active:enabled,funding_mode:"postpaid"});
  const account=b=>({user_id:b.user_id,mezan_integration_account_id:b.integration_account_id,provider:"tiktok_ads",external_account_id:b.platform_account_id,currency:"SAR",timezone:"Asia/Riyadh",connection_status:"connected"});
  const fixture=(bs, keys)=>{const state={owner_id:"synthetic-owner",revision:1,status:"active",engine:{ad_days:{},obligations:{}},openings:{},movements:[]};
    for(const k of keys){const day="2026-11-23",key="advertising:"+k+":"+day;state.engine.ad_days[key]={closed:true,funding_type:"postpaid",amount:"100.00",timezone:"Asia/Riyadh",observed_at:"2026-11-24T03:00:00Z"};state.engine.obligations[key]={ad_day_id:key,business_date:day,party_type:"ad_account",party_id:k,currency:"SAR",original_currency:"SAR",timezone:"Asia/Riyadh",confirmed:"100.00",expected:"0.00",funding_type:"postpaid"};}
    return {owner:state.owner_id,state,bindings:bs,accounts:bs.map(account),complete:true};};
  const a=binding("A","X"), b=binding("B","Y"), old=binding("OLD","X",false);
  let x=fixture([a,b],["A","B"]), before=JSON.stringify(x), r=inspectTikTokHistory(x);
  assert(r.advertisers.length===2&&r.blockers.length===0); // separate same-day advertisers
  assert(JSON.stringify(x)===before&&!r.posting_authorized&&!r.financial_acceptance); // pure
  x=fixture([a,old],["A","OLD"]);r=inspectTikTokHistory(x);
  assert(r.blockers.includes("duplicate_native_advertiser_day_keys")&&r.advertisers[0].days[0].rows.length===2);
  x=fixture([a,old],["OLD"]);r=inspectTikTokHistory(x);
  assert(r.blockers.includes("historical_alias_requires_reconciliation")&&!r.blockers.includes("duplicate_native_advertiser_day_keys"));
  x=fixture([a],["UNKNOWN"]);r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_ad_day_binding_unresolved"));
  x=fixture([a],["A"]); delete x.state.engine.obligations["advertising:A:2026-11-23"];r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_parts_unproved"));
  x=fixture([a],["A"]);x.complete=false;let refused=false;try{inspectTikTokHistory(x)}catch(e){refused=e.message==="input_completeness_unproved"}assert(refused);
  x=fixture([a],["A"]);x.accounts[0].user_id="wrong";refused=false;try{inspectTikTokHistory(x)}catch(e){refused=e.message==="account_owner_invalid"}assert(refused);
  x=fixture([a,a],["A"]);refused=false;try{inspectTikTokHistory(x)}catch(e){refused=e.message==="duplicate_binding_identity"}assert(refused);
  x=fixture([a],["A"]);delete x.state.engine.ad_days["advertising:A:2026-11-23"];r=inspectTikTokHistory(x);assert(r.blockers.includes("orphan_tiktok_obligation"));
  x=fixture([a],["A"]);let k="advertising:A:2026-11-23";x.state.engine.ad_days[k].funding_type="hybrid";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_part_topology_unproved"));
  const p=x.state.engine.obligations[k];delete x.state.engine.obligations[k];x.state.engine.obligations[k+":wallet"]={...p,funding_type:"prepaid",confirmed:"40.00"};x.state.engine.obligations[k+":credit"]={...p,funding_type:"postpaid",confirmed:"60.00"};r=inspectTikTokHistory(x);assert(!r.blockers.includes("saved_tiktok_part_topology_unproved"));
  x.state.engine.obligations[k]={...p,superseded:true,confirmed:"0.00"};r=inspectTikTokHistory(x);assert(!r.blockers.includes("saved_tiktok_part_topology_unproved"));
  x.state.engine.obligations[k].superseded=false;r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_part_topology_unproved"));
  x=fixture([a],["A"]);x.state.engine.ad_days[k].funding_type="hybrid";x.state.engine.ad_days[k].funding_policy="wallet_first";r=inspectTikTokHistory(x);assert(!r.blockers.includes("saved_tiktok_part_topology_unproved"));
  x=fixture([a],["A"]);x.state.engine.obligations[k].confirmed="99.99";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x=fixture([a],["A"]);delete x.state.engine.ad_days[k].amount;r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x=fixture([a],["A"]);x.state.engine.ad_days[k].closed=false;x.state.engine.obligations[k].confirmed="0.00";x.state.engine.obligations[k].expected="100.00";r=inspectTikTokHistory(x);assert(!r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x.state.engine.obligations[k].confirmed="0.01";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x=fixture([a],["A"]);x.state.engine.ad_days[k].amount="0.00";x.state.engine.obligations[k].confirmed="0.00";r=inspectTikTokHistory(x);assert(!r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x.state.engine.obligations[k].confirmed=null;r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x=fixture([a],["A"]);x.state.engine.obligations[k].funding_type="prepaid";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_funding_side_unproved"));
  x=fixture([a],["A"]);x.state.engine.ad_days[k].funding_type="hybrid";const pp=x.state.engine.obligations[k];delete x.state.engine.obligations[k];x.state.engine.obligations[k+":wallet"]={...pp,funding_type:"prepaid",confirmed:"40.00"};x.state.engine.obligations[k+":credit"]={...pp,funding_type:"postpaid",confirmed:"60.00",currency:"USD"};r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_part_currency_conflict")&&!r.blockers.includes("saved_tiktok_day_amount_unproved"));
  x.state.engine.obligations[k+":credit"].currency="SAR";r=inspectTikTokHistory(x);assert(r.blockers.length===0);
  x.state.engine.obligations[k]={...pp,superseded:true};r=inspectTikTokHistory(x);assert(r.blockers.includes("superseded_tiktok_part_nonzero_or_unproved"));
  x=fixture([a],["A"]);x.accounts=[null];refused=false;try{inspectTikTokHistory(x)}catch(e){refused=e.message==="account_owner_invalid"}assert(refused);
  x=fixture([a,b],["A","B"]);
  x.state.engine.obligations["advertising:B:2026-11-23"].party_id="A";
  x.state.openings.O={id:"O",party_type:"ad_account",party_id:"A",currency:"SAR"};
  x.state.movements=[{id:"M",party_type:"ad_account",party_id:"A",currency:"SAR"}];
  r=inspectTikTokHistory(x);
  assert(r.blockers.includes("shared_tiktok_party_funding_requires_reconciliation"));
  assert(r.financial_parties.find(p=>p.party_id==="A").opening_refs.length===1&&r.financial_parties.find(p=>p.party_id==="A").movement_refs.length===1);
  assert(r.advertisers.every(g=>g.opening_refs.length===0&&g.movement_refs.length===0));
  assert(r.financial_parties.find(p=>p.party_id==="A").external_account_ids.join(",")==="X,Y");
  x=fixture([a,b],["A","B"]);x.state.openings.O={id:"O",party_type:"ad_account",party_id:"B",currency:"SAR"};
  r=inspectTikTokHistory(x);assert(r.advertisers[1].opening_refs.length===1&&r.advertisers[0].opening_refs.length===0&&!r.blockers.includes("shared_tiktok_party_funding_requires_reconciliation"));
  const meta={...binding("META","Z"),platform:"meta"};
  x=fixture([a,meta],["A"]);x.state.engine.obligations[k].party_id="META";
  x.state.openings.O={id:"O",party_type:"ad_account",party_id:"META",currency:"SAR"};
  r=inspectTikTokHistory(x);
  assert(r.blockers.includes("tiktok_financial_party_cross_platform")&&r.financial_parties.find(p=>p.party_id==="META").opening_refs.length===0&&r.advertisers[0].opening_refs.length===0);
  const foreignFixture=()=>{const q=fixture([a],[ "A" ]);Object.assign(q.state.engine.obligations[k],{currency:"USD",original_currency:"USD",fx_rate:"3.75",fx_source:"synthetic",fx_at:"2026-11-23T03:00:00Z",fx_date:"2026-11-23",fx_snapshot_id:"synthetic-fx",fx_evidence:{approved:true},sar_amount:"375.00"});return q;};
  x=foreignFixture();r=inspectTikTokHistory(x);assert(r.blockers.length===0); // historical USD preserved despite today's SAR connection
  x=foreignFixture();delete x.state.engine.obligations[k].sar_amount;r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_unproved"));
  x=foreignFixture();x.state.engine.obligations[k].fx_date="2026-11-24";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_unproved"));
  x=foreignFixture();x.state.engine.obligations[k].fx_at="2026-11-25T00:00:00Z";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_unproved"));
  x=foreignFixture();x.state.engine.obligations[k].fx_evidence={};r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_unproved"));
  x=foreignFixture();x.state.engine.obligations[k].original_currency="SAR";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_native_identity_unproved"));
  x=foreignFixture();x.state.engine.obligations[k].timezone="America/Los_Angeles";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_native_identity_unproved"));
  x=foreignFixture();x.state.engine.ad_days[k].funding_type="hybrid";const fxp=x.state.engine.obligations[k];delete x.state.engine.obligations[k];x.state.engine.obligations[k+":wallet"]={...fxp,funding_type:"prepaid",confirmed:"40.00",sar_amount:"150.00"};x.state.engine.obligations[k+":credit"]={...fxp,funding_type:"postpaid",confirmed:"60.00",sar_amount:"225.00"};r=inspectTikTokHistory(x);assert(r.blockers.length===0);
  x.state.engine.obligations[k+":credit"].fx_snapshot_id="different";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_conflict"));
  x=foreignFixture();x.state.engine.obligations[k].fx_rate="0";r=inspectTikTokHistory(x);assert(r.blockers.includes("saved_tiktok_fx_basis_unproved"));
  return 42;
}

export { inspectTikTokHistory, selfTest };
