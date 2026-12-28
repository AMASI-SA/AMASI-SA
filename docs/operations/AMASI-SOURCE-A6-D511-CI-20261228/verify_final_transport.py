"""Verify current A6 raw readbacks and preserve the explicit wording correction."""
from pathlib import Path
import datetime,hashlib,json,zipfile
from acquire import ROOT,HEAD,TREE,save,file_sha
M=ROOT/'transport/FINAL-METADATA-01';R=ROOT/'transport/FINAL-RAW-01'
READBACK=ROOT/'transport/FINAL-RAW-READBACK-RECOVERY-01'
mp=json.loads((M/'PUBLISHED.json').read_text());mv=json.loads((M/'REMOTE-VERIFIED.json').read_text())
rp=json.loads((R/'PUBLISHED.json').read_text());rv=json.loads((READBACK/'REMOTE-VERIFIED.json').read_text())
assert mp['commit']==mv['commit'] and rp['commit']==rv['commit'] and mv['all_bytes_exact'] and rv['all_bytes_exact']
assert len(mp['files'])==7 and len(rp['files'])==24
for directory,pub in [(M,mp),(READBACK,rp)]:
    for i,row in enumerate(pub['files']):
        p=directory/('readback-'+str(i)+'.raw');assert p.stat().st_size==row['bytes'] and file_sha(p)==row['sha256']
index=json.loads((M/'readback-5.raw').read_text());mapping={row['path'][len(rp['prefix']):]:READBACK/('readback-'+str(i)+'.raw') for i,row in enumerate(rp['files'])}
target=ROOT/'REMOTE-REASSEMBLED-A6-CI.zip';h=hashlib.sha256();length=0
with target.open('wb') as out:
    for row in index['parts']:
        p=mapping[row['path']];assert p.stat().st_size==row['bytes'] and file_sha(p)==row['sha256']
        with p.open('rb') as f:
            for b in iter(lambda:f.read(1024*1024),b''):out.write(b);h.update(b);length+=len(b)
assert length==index['bytes']==25118653 and h.hexdigest()==index['sha256']=='740fcfa5f8504cde5fd9e749ee94fb31b777a2ef7a06b9ac45a340873bbcae7d'
freeze=json.loads((M/'readback-4.raw').read_text())
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None and len(z.namelist())==1042
    assert hashlib.sha256(z.read('FINAL-MANIFEST.json')).hexdigest()==freeze['manifest_sha256']
    manifest=json.loads(z.read('FINAL-MANIFEST.json'));assert len(manifest['payload_rows'])==1041
    for row in manifest['payload_rows']:
        b=z.read(row['path']);assert len(b)==row['bytes'] and hashlib.sha256(b).hexdigest()==row['sha256']
addendum=json.loads((M/'readback-6.raw').read_text());assert addendum['source']==HEAD and addendum['header_surplus']==483
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'source':HEAD,'tree':TREE,'metadata_commit':mp['commit'],'raw_commit':rp['commit'],'prefix':rp['prefix'],'all31remote_files_exact':True,'all24parts_reassembled_exact':True,'raw_bytes':length,'raw_sha256':h.hexdigest(),'all1042members1041hashes_CRC_exact':True,'addendum_sha256':file_sha(M/'readback-6.raw'),'original_report_risk_raw_unchanged':True,'independent_review':'b5f237a530d60c78dead9f263a40b4079763ccd7','independent_report_sha256':'515fb9b8352b3aab1ba87f2e5361e04e064fd1eec6f1f347f9cbd9eedb7cbae6','method':'Already-fetched immutable GitHub rawresponses reassembled and independently hashed locally; no further GET','no_CI_rerun_source_B_native_or_production_action':True,'scope':'CurrentA6SourceCI qualified only; not futureB/native/publication/paidapproval'}
save(ROOT/'REMOTE-FINAL-VERIFIED.json',receipt)
receipt['raw_readback_transport_recovery']={'original_failure_preserved':True,'original_partial_bytes':(R/'readback-0.raw').stat().st_size,'recovery_receipts':str(READBACK/'RECEIPTS.json'),'method':rv['method']}
save(ROOT/'REMOTE-FINAL-VERIFIED.json',receipt)
save(ROOT/'HANDOFF.json',{'source':HEAD,'tree':TREE,'parent':'465bbdf65f34fec318e53338edc4eeaac5a3c1e9','Draft_source_PR':2617,'verdict':'QUALIFIED_PASS_FRESH_ORIGINAL_A6_SOURCECI','workflow_result':'18SUCCESS attempt1','jobs':'35SUCCESS+6SKIP','checks':'36SUCCESS+6SKIP','required4':'SUCCESS','actual_checkouts':'17literal6323+18merge8cd102 sameD511;6skippedjobsnoexecutionproof','XML':'20914actualtestcase nodes/0FES in15XML; declaredheaderssurplus483 notextraexecution','current_quiet_correction':addendum,'annotations':'37warnings;CodeQLspecific0/firstneutral→success retained; noglobal0claim','native_and_cold_qualifications':'native163source-only/cold1373.493979fixture-only; attributionsource946PwholemoduleswithoutpernodeXML;gateway38PunrelatedCOMPAT249','candidate_input':'artifact18041459764/JSONdc7125c7/RGc8e99b;reviewbd9cb6INPUT_ONLY','independent_sourceCI_review':receipt['independent_review'],'independent_report_sha256':receipt['independent_report_sha256'],'raw_remote':receipt,'prior_source249_Green_and_oldCI_not_adopted':True,'source_or_production_changed':False,'next':'Root alone evaluates currentproduction/newBfreeze/testing and nativeCode after ownerhandback, then any separately authorized concrete publish. CurrentSourceCI data requires no additional GET.'})
print(json.dumps({'metadata_commit':mp['commit'],'raw_commit':rp['commit'],'files':31,'members':1042,'rows':1041,'all_hashes_CRC_pass':True,'receipt_sha256':file_sha(ROOT/'REMOTE-FINAL-VERIFIED.json'),'handoff_sha256':file_sha(ROOT/'HANDOFF.json'),'quiet_wording_corrected_by_addendum':True},indent=2))
