"""Verify current immutable14 responses and reassemble raw, without new GET."""
from pathlib import Path
import datetime,hashlib,io,json,zipfile
ROOT=Path(__file__).resolve().parent;OUT=ROOT/'transport/PARTS-03'
def sha(b):return hashlib.sha256(b).hexdigest()
def save(p,o):p.write_text(json.dumps(o,indent=2,sort_keys=True)+'\n',encoding='utf-8')
published=json.loads((OUT/'PUBLISHED.json').read_text());verified=json.loads((OUT/'REMOTE-VERIFIED.json').read_text())
assert published['commit']==verified['commit']=='afc2ff1c42c39a5fc4c739d355ba9b5f3bde515a' and verified['all_bytes_exact']
assert len(published['files'])==14
fetched={}
for i,row in enumerate(published['files']):
    raw=(OUT/('readback-'+str(i)+'.raw')).read_bytes();assert len(raw)==row['bytes'] and sha(raw)==row['sha256']
    fetched[row['path'][len(published['prefix']):]]=raw
index=json.loads(fetched['RAW-INDEX.json']);assert len(index['parts'])==6
parts=[]
for row in index['parts']:
    raw=fetched[row['path']];assert len(raw)==row['bytes'] and sha(raw)==row['sha256'];parts.append(raw)
raw=b''.join(parts);assert len(raw)==index['bytes']==5356038 and sha(raw)==index['sha256']=='8c81f4f51a8a451afc55c2add98eb4c9677e50b0437bd3035a681745e8bafeb1'
(ROOT/'REMOTE-REASSEMBLED-RAW.zip').write_bytes(raw)
freeze=json.loads(fetched['REVIEW-FREEZE.json'])
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    assert z.testzip() is None and len(z.namelist())==230
    assert sha(z.read('MANIFEST.json'))==freeze['manifest_sha256']
    manifest=json.loads(z.read('MANIFEST.json'));assert len(manifest['payload_rows'])==229
    for row in manifest['payload_rows']:
        body=z.read(row['path']);assert len(body)==row['bytes'] and sha(body)==row['sha256']
with zipfile.ZipFile(io.BytesIO(fetched['TRANSPORT-RAW-01.zip'])) as z:
    assert z.testzip() is None
    qualification=json.loads(z.read('TRANSPORT-QUALIFICATION.json'))
    for row in qualification['selected_transport_raw_rows']:
        body=z.read(row['path']);assert len(body)==row['bytes'] and sha(body)==row['sha256']
    for path in ['transport/REVIEW-01/blob-5.json','transport/API-RECOVERY-02/raw-blob.json']:
        assert json.loads(z.read(path))['status']=='401'
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'commit':published['commit'],'branch':published['branch'],'prefix':published['prefix'],'all14immutable_files_exact':True,'6parts_reassembled_bytes':len(raw),'archive_sha256':sha(raw),'all230members229hashes_CRC_exact':True,'transport_selected_rows':len(qualification['selected_transport_raw_rows']),'transport_CRC_and_all_rows_exact':True,'both_original_HTTP401_responses_preserved':True,'source':'7893bd5328ae004617b9ee33ba721feda57ba447','review_acceptance_type':'Mechanical immutable Git source composition only','runtime_or_Actions_reexecution':False,'source_or_production_modified':False,'method':'Existing immutable public HTTPS readbacks reassembled and independently parsed locally without another GET'}
save(ROOT/'REMOTE-REVIEW-VERIFIED.json',receipt)
save(ROOT/'HANDOFF.json',{'source':'7893bd5328ae004617b9ee33ba721feda57ba447','tree':'288c92f896dbc1c31faac239751e6bfe6a4646a8','sole_parent':'465bbdf65f34fec318e53338edc4eeaac5a3c1e9','verdict':'QUALIFIED_PASS_MECHANICAL_SOURCE_COMPOSITION_ONLY','net15paths_modify_only_disjoint_exact':True,'7678other_records_exact':True,'intent_afterbase_fullhistory_empty':True,'helper08_17roles14paths_exact':True,'authorship_qualification':'Reviewer wrote Snap295 and previously assembled A4/R3. This is a separate integration author transfer review; component runtime self-review acceptance is not claimed.','report_sha256':freeze['report_sha256'],'manifest_sha256':freeze['manifest_sha256'],'raw_evidence_commit':published['commit'],'raw_index_sha256':sha(fetched['RAW-INDEX.json']),'remote_receipt':receipt,'source_or_production_action':False,'next':'Root evaluates separate literal integrated suite and SourceCI; no candidate/B/Host/native/publication acceptance established by this review.'})
print(json.dumps({'commit':published['commit'],'all14files_exact':True,'raw230members229hashes_CRC_exact':True,'both401preserved':True,'receipt_sha256':sha((ROOT/'REMOTE-REVIEW-VERIFIED.json').read_bytes()),'handoff_sha256':sha((ROOT/'HANDOFF.json').read_bytes())},indent=2))
