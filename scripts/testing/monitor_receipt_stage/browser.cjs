/* Real Mezan monitor React components in a loopback-only Chromium stage.
 * Original finance/monitor state is synthetic and immutable; no live auth/data.
 */
'use strict';
const fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const out=process.env.MONITOR_RECEIPT_STAGE_OUTPUT;
const root=path.resolve(__dirname,'../../..');
if(!out||!path.isAbsolute(out)||path.resolve(out)===root||path.resolve(out).startsWith(root+path.sep))
  throw Error('Invalid external staging output');
const sha=value=>crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex');
const manifest=JSON.parse(fs.readFileSync(path.join(out,'source-manifest.json'),'utf8'));
assert.equal(manifest.synthetic_only,true);
for(const [filename,digest] of Object.entries(manifest.sha256)){
  assert.equal(crypto.createHash('sha256').update(fs.readFileSync(path.join(root,filename))).digest('hex'),digest,filename);
}
const original=Object.freeze({
  bank_receipts:Object.freeze(['SYN-RECEIPT-01','SYN-RECEIPT-02']),
  settlement_statements:Object.freeze(['SYN-STATEMENT-01']),
  posted_journals:Object.freeze(['SYN-JOURNAL-01']),
  operational_balances:Object.freeze(['SYN-BALANCE-UNCHANGED']),
  saved_monitor:Object.freeze(['shipping:SYN-MISSING-1','provider:PREVIOUS-ALERT']),
});
const originalSeal=sha(original),requests=[],results=[],errors=[];
const pref='/api/operational-balances/workspace/monitoring';
const manifestDigest='a'.repeat(64);
const stamp='2026-12-14T02:00:00+00:00';
let mode='disabled',attemptedWrites=0;
const finding=(offset)=>({
  source_id:'provider-bank-receipt:'+String(offset).padStart(64,'0'),
  reference:'SYN-RECEIPT-'+offset,
  source_type:'provider_bank_receipt',status:'needs_review',
  reason_code:'receipt_unverified',reason_label:'مراجعة اصطناعية',
  amount:'100.00',currency:'SAR',
});
const paged=offset=>{
  const more=offset===0;
  return {enabled:true,status:'page_inspected',category:'settlements',
    coverage:'partial',count:null,source_reads_performed:true,
    financial_posting_performed:false,source_full_inventory_verified:false,
    eligible_for_independent_category_publication:false,
    manifest_digest:manifestDigest,page_offset:offset,
    inspected_receipts:more?25:1,observed_count:1,
    findings:[finding(offset)],has_more:more,next_offset:more?25:null};
};
const unavailable=(reason='source_unavailable')=>({
  enabled:reason==='stage_disabled'?false:true,status:'source_unavailable',
  coverage:'unavailable',category:'settlements',count:null,observed_count:null,
  findings:[],reason_code:reason,source_reads_performed:false,
  financial_posting_performed:false,
  source_full_inventory_verified:false,
  eligible_for_independent_category_publication:false,
});
const staticRoot=path.join(out,'dist');
const mime={'html':'text/html','js':'text/javascript','css':'text/css','svg':'image/svg+xml','json':'application/json'};
function createServer(){
  return http.createServer((req,res)=>{
    const url=new URL(req.url,'http://127.0.0.1');
    const send=(code,obj)=>{res.writeHead(code,{'Content-Type':'application/json; charset=utf-8',
      'Cache-Control':'no-store','X-Robots-Tag':'noindex,nofollow'});res.end(JSON.stringify(obj));};
    if(url.pathname.startsWith('/api/')){
      requests.push({method:req.method,path:url.pathname,
        offset:url.searchParams.get('offset'),has_manifest:url.searchParams.has('manifest_digest'),
        mode});
      if(req.method!=='GET'){attemptedWrites++;return send(405,{error:'synthetic_stage_read_only'});}
      if(url.pathname===pref) return send(200,{schema:'operational-accounting-monitor-v1',
        categories:[{category:'settlements',coverage:'partial',count:null,
          observed_count:2,scanned_at:stamp}],source_reads_performed:false,
        financial_posting_performed:false});
      if(url.pathname===pref+'/settlements')return send(200,{
        category:'settlements',coverage:'partial',count:null,observed_count:2,
        scanned_at:stamp,items:[{reference:'SHIP-SYN-MISSING-1',
          source_id:'shipping:SYN-MISSING-1',source_type:'shipping',
          status:'needs_review',reason_code:'shipping_not_recorded',
          reason_label:'قيد شحن قديم محفوظ لا يُغلق بالمعاينة',amount:'50.00',currency:'SAR'}],
        next_offset:null});
      if(url.pathname===pref+'/settlements/parties')return send(200,{
        category:'settlements',session_scope:'a'.repeat(64),generation:'b'.repeat(64),
        coverage:'partial',count:null,observed_count:2,scanned_at:stamp,
        source_reads_performed:false,financial_posting_performed:false,
        document_count:1,note_count:2,unattributed_note_count:0,
        parties:[{key:'c'.repeat(64),kind:'provider',name:'سلة — اختبار اصطناعي',document_count:1,note_count:2}],
        selected_party:url.searchParams.has('party_key')?{name:'سلة — اختبار اصطناعي'}:null,
        documents:url.searchParams.has('party_key')?[{kind:'statement',key:'d'.repeat(64),
          reference:'SYN-STATEMENT-1',note_count:2,notes:[
            {reason_code:'source',reason_label:'مطابقة أصل الكشف'},
            {reason_code:'fee',reason_label:'مطابقة رسوم الكشف'}]}]:[],next_offset:null});
      if(url.pathname===pref+'/settlements/receipt-preview'){
        const offset=Number(url.searchParams.get('offset')||'0');
        if(!Number.isSafeInteger(offset)||![0,25].includes(offset)||
           (offset===25&&url.searchParams.get('manifest_digest')!==manifestDigest))
          return send(422,{detail:'synthetic_staging_invalid_manifest_cursor'});
        if(mode==='disabled')return send(200,unavailable('stage_disabled'));
        if(mode==='forbidden')return send(403,{detail:'synthetic_owner_permission_denied'});
        if(mode==='changed')return send(200,unavailable('receipt_manifest_changed_during_page'));
        if(mode==='malformed')return send(200,{...paged(offset),coverage:'complete',count:0});
        if(mode==='ready')return send(200,paged(offset));
      }
      errors.push('Unknown API route '+url.pathname);return send(404,{error:'unknown_stage_route'});
    }
    const file=url.pathname==='/'||url.pathname==='/operational-balances'?
      path.join(staticRoot,'index.html'):path.resolve(staticRoot,'.'+url.pathname);
    if(!file.startsWith(staticRoot+path.sep))return send(404,{error:'path_denied'});
    fs.readFile(file,(err,data)=>{
      if(err){res.writeHead(404);return res.end('');}
      const ext=path.extname(file).slice(1);
      res.writeHead(200,{'Content-Type':(mime[ext]||'application/octet-stream')+
        (['html','js','css','json'].includes(ext)?'; charset=utf-8':''),
        'Cache-Control':'no-store'});
      res.end(data);
    });
  });
}
async function main(){
  const server=createServer();
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  let browser;
  try{
    browser=await chromium.launch({headless:true});
    const context=await browser.newContext({viewport:{width:1310,height:880}});
    await context.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.protocol==='data:'||url.protocol==='blob:'||
         (url.protocol==='http:'&&url.hostname==='127.0.0.1'&&url.port===String(server.address().port)))
        return route.continue();
      errors.push('EXTERNAL_REQUEST_BLOCKED');return route.abort();
    });
    const page=await context.newPage();
    page.on('pageerror',err=>errors.push('JS '+err.message));
    const test=async(name,callback)=>{await callback();results.push({name,status:'PASS'});};
    await page.goto(origin+'/operational-balances?view=monitor');
    await page.getByTestId('monitor-category-settlements').waitFor();
    const countReads=()=>requests.filter(r=>r.path.endsWith('/receipt-preview')).length;
    await test('Normal page load does not inspect original bank vouchers',async()=>{
      assert.equal(countReads(),0);assert.equal(requests.filter(r=>r.method!=='GET').length,0);
      assert(await page.getByTestId('monitor-category-orders').count()===1);
    });
    await page.getByTestId('monitor-category-settlements').click();
    await page.getByTestId('monitor-saved-parties').waitFor();
    await test('Selecting settlements groups one statement with two notes and never reads vouchers',async()=>{
      assert.equal(countReads(),0);
      await page.getByTestId('monitor-saved-party-'+'c'.repeat(64)).click();
      await page.getByText('SYN-STATEMENT-1',{exact:false}).waitFor();
      await page.getByText('مطابقة أصل الكشف',{exact:true}).waitFor();
      await page.getByText('مطابقة رسوم الكشف',{exact:true}).waitFor();
      assert.equal(await page.locator('.monitor-document').count(),1);
      assert.equal(await page.getByTestId('monitor-receipt-preview').count(),0);
      assert.equal(await page.getByTestId('monitor-tab-source').count(),1);
    });
    await page.getByTestId('monitor-tab-source').click();
    const preview=page.getByTestId('monitor-receipt-preview');
    await preview.waitFor();
    assert.equal(await page.getByTestId('monitor-results').count(),0);
    assert.equal(countReads(),0,'Opening source tab cannot perform native voucher reads');
    await page.screenshot({path:path.join(out,'monitor-owner-before-click.png'),fullPage:false});
    const start=()=>preview.getByTestId('monitor-receipt-preview-start');
    await start().click();
    await test('Default-off owner click shows unavailable, never a healthy zero',async()=>{
      await page.getByText(/معاينة سندات القبض غير مفعّلة بعد/).waitFor();
      assert.equal(countReads(),1);
      assert.equal(await preview.locator('table').count(),0);
    });
    mode='ready';
    await start().click();
    const pager=preview.locator('.monitor-pagination');
    await test('Explicit click shows one partial source panel, not a stacked results page',async()=>{
      await preview.getByText('SYN-RECEIPT-0').waitFor();
      assert.equal(countReads(),2);
      assert((await preview.innerText()).includes('فحص جزئي فقط'));
      assert.equal(await page.getByTestId('monitor-results').count(),0);
    });
    await pager.getByRole('button',{name:'التالي'}).click();
    await test('Second page uses manifest continuation without stacking saved results',async()=>{
      await preview.getByText('SYN-RECEIPT-25').waitFor();
      assert.equal(requests.at(-1).offset,'25');
      assert.equal(requests.at(-1).has_manifest,true);
      assert.equal(await pager.getByRole('button',{name:'التالي'}).isDisabled(),true);
      assert.equal(await page.getByTestId('monitor-results').count(),0);
    });
    await page.screenshot({path:path.join(out,'monitor-owner-desktop-partial.png'),fullPage:false});
    mode='changed';await pager.getByRole('button',{name:'السابق'}).click();
    await test('Changed source manifest is unavailable, not certified zero',async()=>{
      await preview.getByText(/مصدر السندات غير مكتمل أو تغيّر خلال الفحص/).waitFor();
      assert.equal(await preview.locator('table').count(),0);
    });
    mode='forbidden';await start().click();
    await test('Owner revocation returns 403 without displayed voucher evidence',async()=>{
      await preview.getByText(/مخصصة للمالك المخوّل فقط/).waitFor();
      assert.equal(await preview.locator('table').count(),0);
    });
    mode='malformed';await start().click();
    await test('Forged source coverage fails closed and saved older alerts remain on their tab',async()=>{
      await preview.getByText(/مصدر السندات غير مكتمل أو تغيّر خلال الفحص/).waitFor();
      assert.equal(await preview.locator('table').count(),0);
      await page.getByTestId('monitor-tab-saved').click();
      await page.getByText('SHIP-SYN-MISSING-1').waitFor();
      assert.equal(await page.getByTestId('monitor-receipt-preview').count(),0);
    });
    mode='disabled';
    const mobile=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
    await mobile.route('**/*',route=>{
      const u=new URL(route.request().url());
      return u.hostname==='127.0.0.1'&&u.port===String(server.address().port)?route.continue():route.abort();
    });
    const small=await mobile.newPage();small.on('pageerror',e=>errors.push('MOBILE '+e.message));
    await small.goto(origin+'/operational-balances?view=monitor');
    const mobilePicker=small.getByTestId('monitor-mobile-select');
    await mobilePicker.selectOption('settlements');
    await small.getByTestId('monitor-saved-parties').waitFor();
    assert.equal(await mobilePicker.inputValue(),'settlements');
    await small.getByTestId('monitor-tab-source').click();
    await small.getByTestId('monitor-receipt-preview').waitFor();
    await test('Mobile top picker shows only selected panel, with no implicit source reads',async()=>{
      const previous=countReads();
      assert.equal(await small.getByTestId('monitor-sections').isVisible(),false);
      assert.equal(await mobilePicker.isVisible(),true);
      assert(await small.getByTestId('monitor-receipt-preview-start').count()===1);
      assert.equal(await small.getByTestId('monitor-results').count(),0);
      assert.equal(countReads(),previous);
      await small.getByTestId('monitor-receipt-preview-start').click();
      await small.getByText(/معاينة سندات القبض غير مفعّلة بعد/).waitFor();
      assert.equal(countReads(),previous+1);
    });
    await small.screenshot({path:path.join(out,'monitor-owner-mobile-disabled.png'),fullPage:false});
    await mobile.close();await context.close();
    assert.equal(attemptedWrites,0);
    assert.equal(sha(original),originalSeal,'Synthetic financial/monitor state must never mutate');
    assert.deepEqual(errors,[]);
    assert.equal(results.length,9);
    const evidence={schema:'mezan-monitor-owner-chromium-stage-v1',synthetic_only:true,
      production_contacted:false,financial_posting_performed:false,
      source_full_inventory_verified:false,
      source_seal_before:originalSeal,source_seal_after:sha(original),
      source_reads_performed_in_fixture_only:true,
      checks:results,counters:{http_gets:requests.length,preview_gets:countReads(),
        http_mutations:attemptedWrites},errors,source_manifest_sha256:
        crypto.createHash('sha256').update(fs.readFileSync(path.join(out,'source-manifest.json'))).digest('hex')};
    fs.writeFileSync(path.join(out,'browser-evidence.json'),JSON.stringify(evidence,null,2));
    process.stdout.write('MONITOR_STAGE_BROWSER_PASS '+results.length+' scenarios; no source writes\n');
  }finally{
    if(browser)await browser.close();
    await new Promise(resolve=>server.close(resolve));
  }
}
main().catch(error=>{console.error(error);process.exitCode=1});
