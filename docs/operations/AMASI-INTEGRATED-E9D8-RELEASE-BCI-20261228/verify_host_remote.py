"""Reassemble current Host already-fetched immutable responses without GET."""
from pathlib import Path
import datetime,hashlib,json,zipfile
from acquire import ROOT,HEAD,SOURCE_A,save,file_sha
M=ROOT/'transport/WIP';R=ROOT/'transport/HOST-RAW-01'
mp=json.loads((M/'PUBLISHED.json').read_text());mv=json.loads((M/'REMOTE-VERIFIED-PUBLIC.json').read_text())
rp=json.loads((R/'PUBLISHED.json').read_text());rv=json.loads((R/'REMOTE-VERIFIED.json').read_text())
assert mp['commit']==mv['commit'] and rp['commit']==rv['commit'] and mv['all_bytes_exact'] and rv['all_bytes_exact']
assert len(mp['files'])==7 and len(rp['files'])==18
for folder,pub,prefix in [(M,mp,'public-readback-'),(R,rp,'readback-')]:
    for i,row in enumerate(pub['files']):
        path=folder/(prefix+str(i)+'.raw');assert path.stat().st_size==row['bytes'] and file_sha(path)==row['sha256']
index=json.loads((M/'public-readback-6.raw').read_text());mapping={row['path'][len(rp['prefix']):]:R/('readback-'+str(i)+'.raw') for i,row in enumerate(rp['files'])}
target=ROOT/'HOST-01/REMOTE-REASSEMBLED-HOST.zip';h=hashlib.sha256();length=0
with target.open('wb') as out:
    for row in index['parts']:
        path=mapping[row['path']];assert path.stat().st_size==row['bytes'] and file_sha(path)==row['sha256']
        for block in [path.read_bytes()]:out.write(block);h.update(block);length+=len(block)
assert length==index['bytes']==17874007 and h.hexdigest()==index['sha256']
with zipfile.ZipFile(target) as z:
    assert z.testzip() is None and len(z.namelist())==48
    manifest=json.loads(z.read('MANIFEST.json'));assert len(manifest['payload_rows'])==47
    for row in manifest['payload_rows']:
        body=z.read(row['path']);assert len(body)==row['bytes'] and hashlib.sha256(body).hexdigest()==row['sha256']
receipt={'recorded_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'deployment_B':HEAD,'source_A5':SOURCE_A,'metadata_commit':mp['commit'],'raw_commit':rp['commit'],'all25remote_files_exact':True,'all18parts_reassembled_exact':True,'archive_bytes':length,'archive_sha256':h.hexdigest(),'all48members47hashes_CRC_exact':True,'original_TCP_API_readback_refusal_retained':True,'recovery':'Immutable publicHTTPS readback withoutref/token/config/sourcechange','independent_Host_review':'e1843fb63b107f7901ac9e82df0ee24834f55679','acceptance':'CurrentHost inputs only; no BCI/native/publish approval','no_new_GET':True}
save(ROOT/'HOST-REMOTE-VERIFIED.json',receipt)
print(json.dumps(receipt,indent=2))
