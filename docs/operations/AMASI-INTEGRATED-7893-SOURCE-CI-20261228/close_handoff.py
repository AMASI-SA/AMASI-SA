"""Bind the completed independent review and immutable remote raw receipt."""
from pathlib import Path
import datetime,json
from acquire import ROOT,save,file_sha
handoff=json.loads((ROOT/'HANDOFF.json').read_text())
handoff['independent_rollup']={'commit':'97c3ff554dc03b1bbf3b5ddd0b412682f5c75f97','report_sha256':'b5f834792de2809d4364c7fd76657d0babe7e762eeb6997b260356471a19978c','verdict':'QUALIFIED_CURRENT_SOURCECI_PASS','reviewer':'shared_memory','separate_from_candidate_input':True}
handoff['closed_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat()
handoff['next']='Root alone may evaluate source7893 release preparation/B testing after current production reconciliation; no merge or publication approval is established here. All current SourceCI capture and raw remote custody is complete. No further current-source GET/rerun is needed.'
save(ROOT/'HANDOFF.json',handoff)
status=json.loads((ROOT/'STATUS.json').read_text())
status.update(phase='ORIGINAL_SOURCE_CI_CLOSED_QUALIFIED_PASS_AND_REMOTE_CUSTODY_COMPLETE',final_raw_commit='5d14be6b9a625d0b26afefab504ea68cf85dfa99',final_metadata_commit='4debb4f20b6767fbf64dac5e2dca42cb746c95ce',independent_sourceCI_review='97c3ff554dc03b1bbf3b5ddd0b412682f5c75f97',handoff='HANDOFF.json',remote_receipt='REMOTE-FINAL-VERIFIED.json',next=handoff['next'])
save(ROOT/'STATUS.json',status)
print(json.dumps({'source':handoff['source'],'raw_commit':handoff['remote']['raw_commit'],'independent_review':handoff['independent_rollup']['commit'],'handoff_sha256':file_sha(ROOT/'HANDOFF.json'),'status_sha256':file_sha(ROOT/'STATUS.json')},indent=2))
