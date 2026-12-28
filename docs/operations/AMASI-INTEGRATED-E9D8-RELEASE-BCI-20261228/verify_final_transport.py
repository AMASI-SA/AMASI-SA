"""Verify full current BCI immutable raw readbacks; no additional GET."""
from pathlib import Path
import datetime,hashlib,json,zipfile
from acquire import ROOT,HEAD,SOURCE_A,save,file_sha
M=ROOT/'transport/FINAL-METADATA-01';R=ROOT/'transport/FINAL-RAW-01'
mp=json.loads((M/'PUBLISHED.json').read_text());mv=json.loads((M/'REMOTE-VERIFIED.json').read_text())
rp=json.loads((R/'PUBLISHED.json').read_text());rv=json.loads((R/'REMOTE-VERIFIED.json').read_text())
assert mp['commit']==mv['commit'] and rp['commit']==rv['commit'] and mv['all_bytes_exact'] and rv['all_bytes_exact']
assert len(mp['files'])==7 and len(rp['files'])==34
for directory,pub in [(M,mp),(R,rp)]:
    for i,row in enumerate(pub['files']):
        p=directory/('readback-'+str(i)+'.raw');assert p.stat().st_size==row['bytes'] and file_sha(p)==row['sha256']
index=json.loads((M/'readback-5.raw').read_text());mapping={row['path'][len(rp['prefix']):]:R/('readback-'+str(i)+'.raw') for i,row in enumerate(rp['files'])}
target=ROOT/'REMOTE-REASSEMBLED-BCI.zip';h=hashlib.sha256();length=0
with target.open('wb') as out:
    for row in index['parts']:
        p=mapping[row['path']];assert p.stat().st_size==row['bytes'] and file_sha(p)==row['sha256']
        with p.open('rb') as f:
            for b in iter(lambda:f.read(1024*1024),b''):out.write(b);h.update(b);length+=len(b)
assert length==index['bytes']==35559506 and h.hexdigest()==index['sha256']=='80d32c43707eb12c5fa1fe4bf7e839013e15a8b8485a94fd88606656c980695e'
freeze=json.loads((M/'readback-4.raw').read_text())
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None and len(z.namelist())==1075
    assert hashlib.sha256(z.read('FINAL-MANIFEST.json')).hexdigest()==freeze['manifest_sha256']
    manifest=json.loads(z.read('FINAL-MANIFEST.json'));assert len(manifest['payload_rows'])==1074
    for row in manifest['payload_rows']:
        body=z.read(row['path']);assert len(body)==row['bytes'] and hashlib.sha256(body).hexdigest()==row['sha256']
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'deployment_B':HEAD,'source_A5':SOURCE_A,'metadata_commit':mp['commit'],'raw_commit':rp['commit'],'prefix':rp['prefix'],'all41remote_files_exact':True,'all34parts_reassembled_exact':True,'archive_bytes':length,'archive_sha256':h.hexdigest(),'all1075members1074hashes_CRC_exact':True,'method':'Original already-captured immutable GitHub readbacks independently reassembled and validated locally without another GET','independent_BCI_review':'cf983d3d325320ff13ff17b1cf563f0aa2810d4a','independent_BCI_report_sha256':'dd17188253beb8438248585be2128c40f5af9d006790b25c6e4e18ba86ead0a3','acceptance':'Current original BCI/Host inputs only; nativeCode, publication and paid authority not established','source_or_CI_or_B_or_production_changed':False}
save(ROOT/'REMOTE-FINAL-VERIFIED.json',receipt)
save(ROOT/'HANDOFF.json',{'pin':json.loads((ROOT/'PIN.json').read_text()),'verdict':'QUALIFIED_PASS_ORIGINAL_CURRENT_BCI_AND_HOST_INPUTS','workflow_result':'17SUCCESS+CreatorSKIP attempt1','jobs':'35SUCCESS+6SKIP','checks':'36SUCCESS+6SKIP','actual_checkouts':'19literalB e9d8+16merge d3ed treeacd;6SKIP no execution proof','XML':'20914fresh B testcase instances in15XML/0FES; not unique tests, quiet skips/deselection retained','annotations':'37warnings; first CodeQL neutral/terminalsuccess preserved, no global0claim','fullBCI_raw':receipt,'Host_raw':json.loads((ROOT/'HOST-REMOTE-VERIFIED.json').read_text()),'Host_review':'e1843fb63b107f7901ac9e82df0ee24834f55679','BCI_review':receipt['independent_BCI_review'],'BCI_report_sha256':receipt['independent_BCI_report_sha256'],'collector_Actions_GET_owner':'r11_port_after_guard; no original data download or CI rerun needed after closure','source_or_production_changed':False,'owner_publication_authorization':'NOT_REQUESTED','next':'Root alone owns nativeCode rehearsal after owner handback, current production reconciliation and any separately approved concrete release. This packet grants no deployment/activation/nativeSAR15000 hardcap acceptance.'})
handoff=json.loads((ROOT/'HANDOFF.json').read_text())
handoff['later_root_publication_hold']={'state':'FROZEN_DRAFT_NOT_PUBLICATION_READY','reason':'Root reported a separate R2 ledger/sync defect reproduced synthetically in identical baselineD465/e9d8 blobs. metadata_capture_ff fixes it only on a future branch and shared_memory reviews it. Existing B/source/CI evidence remains frozen and is not rewritten or rerun.','Code_or_native':'Owner browser handback still required; no Code/native action by collector','currentCI_verdict_scope':'Observed original CI/Host qualifiedPASS only, not absence of untested baseline defects.'}
save(ROOT/'HANDOFF.json',handoff)
print(json.dumps({'metadata_commit':mp['commit'],'raw_commit':rp['commit'],'files':41,'members':1075,'rows':1074,'all_hashes_CRC_pass':True,'receipt_sha256':file_sha(ROOT/'REMOTE-FINAL-VERIFIED.json'),'handoff_sha256':file_sha(ROOT/'HANDOFF.json'),'publication_hold':'Root separate R2 defect + owner handback/approval; currentB frozen'},indent=2))
