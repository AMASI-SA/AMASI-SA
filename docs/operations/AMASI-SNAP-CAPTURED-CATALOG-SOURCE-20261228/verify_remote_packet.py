"""Check the newly fetched immutable raw response; makes no network calls."""
from pathlib import Path
import datetime,hashlib,io,json,zipfile
ROOT=Path(__file__).resolve().parent
OUT=ROOT/'transport/SOURCE-NATIVE-01'
def sha(b):return hashlib.sha256(b).hexdigest()
def save(p,o):p.write_text(json.dumps(o,indent=2,sort_keys=True)+'\n',encoding='utf-8')
published=json.loads((OUT/'PUBLISHED.json').read_text())
verified=json.loads((OUT/'REMOTE-VERIFIED.json').read_text())
assert published['commit']==verified['commit']=='076eec5936da0973058e74577de5728a6ac99359'
assert verified['all_bytes_exact']
for i,row in enumerate(published['files']):
    raw=(OUT/('readback-'+str(i)+'.raw')).read_bytes()
    assert sha(raw)==row['sha256'] and len(raw)==row['bytes']
raw=(OUT/'readback-7.raw').read_bytes()
freeze=json.loads((ROOT/'NATIVE-FREEZE.json').read_text())
assert sha(raw)==freeze['archive_sha256'] and len(raw)==freeze['archive_bytes']
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    assert z.testzip() is None
    manifest=json.loads(z.read('MANIFEST.json'))
    assert sha(z.read('MANIFEST.json'))==freeze['manifest_sha256']
    assert len(z.namelist())==freeze['members']==334
    for row in manifest['payload_rows']:
        payload=z.read(row['path']);assert sha(payload)==row['sha256'] and len(payload)==row['bytes']
    assert len(manifest['payload_rows'])==freeze['manifest_rows']==333
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'commit':published['commit'],'branch':published['branch'],'prefix':published['prefix'],'all_8_immutable_response_bytes_exact':True,'raw_zip':{'bytes':len(raw),'sha256':sha(raw),'members':334,'manifest_rows':333,'all_hashes_CRC_exact':True},'source':'295feaa3748cb3b1e32cdff1539ba6b828446e0e','tree':'57690836de125a065bcc80ac62db4d90e193ebc2','local_result':'111P0FES on literal clean source; Windows synthetic boundary only','CI_acceptance':False,'production_changed':False,'external_reruns_or_calls':False,'method':'8 fresh immutable GitHub Contents raw responses retained by publisher; archive independently parsed and all member hashes rederived locally without another GET'}
save(ROOT/'REMOTE-SOURCE-NATIVE-VERIFIED.json',receipt)
handoff={'source':receipt['source'],'tree':receipt['tree'],'sole_parent':'465bbdf65f34fec318e53338edc4eeaac5a3c1e9','source_branch':'codex/amasi-snap-captured-catalog-source-20261228','source_remote_exact':True,'source_clean':True,'source_paths':2,'other_records_exact':7691,'intent_delta_empty':True,'contract02_sha256':'c0365d41d7c0120276468a081dcb64b732d735d564ef2d278e62810dde1304ef','source_evidence_commit':published['commit'],'prefix':published['prefix'],'freeze':freeze,'remote_verification':receipt,'component_Draft':'Not opened per root current integration instruction','independent_review':'Assigned to metadata_capture_ff; pending at packet time','no_new_tests_after_freeze':True,'required_future_scope':'Must reconcile with current production/B095 for future A/B release; captured generation is not money or persistence witness; root sole integration and release owner'}
save(ROOT/'HANDOFF.json',handoff)
print(json.dumps({'commit':published['commit'],'members':334,'manifest_rows':333,'remote_all_exact':True,'handoff_sha256':sha((ROOT/'HANDOFF.json').read_bytes()),'receipt_sha256':sha((ROOT/'REMOTE-SOURCE-NATIVE-VERIFIED.json').read_bytes())},indent=2))
