"""Reassemble immutable current SourceCI raw readbacks and verify every row."""
from pathlib import Path
import datetime,hashlib,json,zipfile
from acquire import ROOT,HEAD,TREE,save,file_sha
META=ROOT/'transport/FINAL-METADATA-01';RAW=ROOT/'transport/FINAL-RAW-01'
meta_pub=json.loads((META/'PUBLISHED.json').read_text());meta_ok=json.loads((META/'REMOTE-VERIFIED.json').read_text())
raw_pub=json.loads((RAW/'PUBLISHED.json').read_text());raw_ok=json.loads((RAW/'REMOTE-VERIFIED.json').read_text())
assert meta_pub['commit']==meta_ok['commit'] and meta_ok['all_bytes_exact']
assert raw_pub['commit']==raw_ok['commit'] and raw_ok['all_bytes_exact']
assert len(meta_pub['files'])==6 and len(raw_pub['files'])==21
for directory,published in [(META,meta_pub),(RAW,raw_pub)]:
    for i,row in enumerate(published['files']):
        path=directory/('readback-'+str(i)+'.raw')
        assert path.stat().st_size==row['bytes'] and file_sha(path)==row['sha256']
index=json.loads((META/'readback-5.raw').read_text());assert len(index['parts'])==21 and index['source']==HEAD
mapping={row['path'][len(raw_pub['prefix']):]:RAW/('readback-'+str(i)+'.raw') for i,row in enumerate(raw_pub['files'])}
target=ROOT/'REMOTE-REASSEMBLED-SOURCE-CI.zip';h=hashlib.sha256();length=0
with target.open('wb') as out:
    for row in index['parts']:
        path=mapping[row['path']];assert path.stat().st_size==row['bytes'] and file_sha(path)==row['sha256']
        with path.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):out.write(block);h.update(block);length+=len(block)
assert length==index['bytes']==21705595 and h.hexdigest()==index['sha256']=='58f1d168e69064a72773f2f0a7277926b64a921261f2ee140fc9e3db76519b7a'
freeze=json.loads((META/'readback-4.raw').read_text())
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None and len(z.namelist())==1049
    assert hashlib.sha256(z.read('FINAL-MANIFEST.json')).hexdigest()==freeze['manifest_sha256']
    manifest=json.loads(z.read('FINAL-MANIFEST.json'));assert len(manifest['payload_rows'])==1048
    for row in manifest['payload_rows']:
        body=z.read(row['path']);assert len(body)==row['bytes'] and hashlib.sha256(body).hexdigest()==row['sha256']
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'source':HEAD,'tree':TREE,'metadata_commit':meta_pub['commit'],'raw_commit':raw_pub['commit'],'prefix':raw_pub['prefix'],'all27remote_files_exact':True,'all21parts_reassembled_exact':True,'raw_archive_bytes':length,'raw_archive_sha256':h.hexdigest(),'all1049members1048hashes_CRC_exact':True,'method':'Already-fetched immutable GitHub raw responses, all part hashes rederived; full archive/member CRC/SHA validated locally without another GET','no_CI_or_test_rerun_or_source_or_B_action':True,'acceptance':'Original current SourceCI qualifiedPASS only; independent rollup and future release acceptance separate'}
save(ROOT/'REMOTE-FINAL-VERIFIED.json',receipt)
save(ROOT/'HANDOFF.json',{'source':HEAD,'source_tree':TREE,'source_base':'465bbdf65f34fec318e53338edc4eeaac5a3c1e9','source_PR':2615,'verdict':'QUALIFIED_PASS_ORIGINAL_CURRENT_SOURCE_CI','report_sha256':freeze['report_sha256'],'risk_sha256':freeze['risk_sha256'],'manifest_sha256':freeze['manifest_sha256'],'raw_archive':index,'remote':receipt,'workflow_result':'17SUCCESS attempt1','jobs':'33SUCCESS+6SKIP','checks':'34SUCCESS+6SKIP','XML':'20914fresh testcase instances/0FES in15XML, not unique tests; quiet/context skips retained','actual_checkouts':'17literal7893+16mergef2da tree288c;6SKIP no execution proof','required4':'SUCCESS','annotations':'35warning; CodeQLspecific0; firstsamecheckNEUTRAL→SUCCESS preserved without rerun','candidate_input':'Original artifact18030738105/JSON73d043dd/RGe417, separately reviewed6218b196 INPUT_ONLY','independent_rollup':'shared_memory owns current SourceCI review; no Actions GET duplication','source_or_production_changed':False,'next':'Root evaluates independent current SourceCI rollup before B freeze; no owner publication approval is established by this packet.'})
print(json.dumps({'metadata_commit':meta_pub['commit'],'raw_commit':raw_pub['commit'],'all27files_exact':True,'rows':1048,'members':1049,'all_hashes_CRC_pass':True,'receipt_sha256':file_sha(ROOT/'REMOTE-FINAL-VERIFIED.json'),'handoff_sha256':file_sha(ROOT/'HANDOFF.json')},indent=2))
