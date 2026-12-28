"""Close current frozen B evidence while keeping Root's separate release hold."""
from pathlib import Path
import datetime,json
from acquire import ROOT,HEAD,SOURCE_A,save,file_sha
handoff=json.loads((ROOT/'HANDOFF.json').read_text())
assert handoff['pin']['deployment_B']==HEAD and handoff['pin']['source_A5']==SOURCE_A
handoff['closed_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat()
handoff['next']='Keep currentB e9d8/Draft2616 and its evidence frozen. Root reports a baselineD465/e9d8 R2 ledger/sync defect: the future isolated fix/newsource/newA/B is outside this packet. Do not rebuild, rerun, mutate thisB or execute nativeCode before owner handback. No publication readiness/approval is established by successful observed CI/Host custody.'
save(ROOT/'HANDOFF.json',handoff)
status=json.loads((ROOT/'STATUS.json').read_text())
status.update(phase='CURRENT_FROZEN_BCI_HOST_CUSTODY_CLOSED_QUALIFIED_PASS_RELEASE_HELD',final_BCI_raw_commit=handoff['fullBCI_raw']['raw_commit'],Host_raw_commit=handoff['Host_raw']['raw_commit'],independent_BCI_review=handoff['BCI_review'],handoff='HANDOFF.json',release_status='FROZEN_DRAFT_HELD_FOR_SEPARATE_R2_DEFECT_AND_OWNER_HANDBACK_APPROVAL',next=handoff['next'])
save(ROOT/'STATUS.json',status)
print(json.dumps({'deployment_B':HEAD,'Host_raw_commit':handoff['Host_raw']['raw_commit'],'BCI_raw_commit':handoff['fullBCI_raw']['raw_commit'],'handoff_sha256':file_sha(ROOT/'HANDOFF.json'),'release_hold':True},indent=2))
