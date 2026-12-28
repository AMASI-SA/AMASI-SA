import ast,collections,hashlib,json,subprocess,xml.etree.ElementTree as ET,zipfile
from pathlib import Path
R=Path(r"D:\CodexTaskEvidence\AMASI\R3_CLOCK_WITNESS_COMBINED_20261228\metadata_capture_ff_review")
A=R.parent/"r11_port_after_guard"
G=Path(r"D:\CodexTaskEvidence\AMASI\B3_HOST20_24_20261228\metadata_capture_ff\source.git")
S="6472311e3b9c127a1f09dcfe50ac9a49dc8de041";B="465bbdf65f34fec318e53338edc4eeaac5a3c1e9"
P="0a807510dd40b6344f32ea03ac22eea75946c066";C="fe107a42da8c8c47d2048800253d9ed822ef5a9b";W="9c2aa5193bdc3d87727ca23b013ed5dad75af3e6"
PRODUCT="backend/mezan_mcp/ai_ads_authority.py";TEST="backend/tests/test_mezan_mcp_ai_ads_authority.py"
commands=[]
def sha(b):return hashlib.sha256(b).hexdigest()
def save(name,o):(R/name).write_text(json.dumps(o,indent=2,sort_keys=True)+"\n",encoding="utf8")
def git(*args,check=True,input=None):
 p=subprocess.run(["git","--git-dir="+str(G),*args],input=input,capture_output=True)
 commands.append({"argv":["git","--git-dir="+str(G),*args],"exit":p.returncode,"stdout_bytes":len(p.stdout),"stdout_sha256":sha(p.stdout),"stderr_bytes":len(p.stderr)})
 if check and p.returncode:raise AssertionError("git command failed: "+str(args))
 return p
def show(pin,path):return git("show",pin+":"+path).stdout
def records(pin):
 rows={}
 for item in git("ls-tree","-rz","--full-tree",pin).stdout.split(b"\0"):
  if not item:continue
  meta,path=item.split(b"\t",1);mode,typ,blob=meta.decode().split()
  rows[path.decode()]={"mode":mode,"type":typ,"blob":blob}
 return rows
sr,br=records(S),records(B)
changed=sorted(p for p in sr.keys()|br.keys() if sr.get(p)!=br.get(p))
assert changed==[PRODUCT,TEST],changed
identity=git("show","-s","--format=%H %T %P",S).stdout.decode().strip().split()
assert identity==[S,"af126710b5435ef66310125ff216be7aa4f76774",P],identity
assert git("show","-s","--format=%P",P).stdout.decode().strip()==B
assert git("log","--full-history","--format=%H",B+".."+S,"--","release/release-intent-v5.json").stdout==b""
assert git("diff","--check",B,S).returncode==0
products={k:(R/"source"/k/"ai_ads_authority.py").read_bytes() for k in ("source","base","clock","witness")}
tests={k:(R/"source"/k/"test_mezan_mcp_ai_ads_authority.py").read_bytes() for k in ("source","base","clock","witness")}
assert products["base"]==show("8b5569ae2e08ea9294215f5b9b6843aee44ed5a8",PRODUCT)
assert tests["base"]==show("8b5569ae2e08ea9294215f5b9b6843aee44ed5a8",TEST)
assert products["source"]==show(P,PRODUCT)
def ast_dump(n):return ast.dump(n,include_attributes=False)
def parsed(b):return ast.parse(b.decode())
def segment(b,n):return b.decode().splitlines(keepends=True)[n.lineno-1:n.end_lineno]
def find_assign(tree,name):
 rows=[n for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets)]
 return rows
def guard_nodes(b):
 t=parsed(b)
 for node in ast.walk(t):
  for field,value in ast.iter_fields(node):
   if isinstance(value,list):
    for i,n in enumerate(value):
     if isinstance(n,ast.Assign) and any(isinstance(x,ast.Name) and x.id=="amount_fields" for x in n.targets):
      result=value[i:i+3];assert len(result)==3 and isinstance(result[1],ast.If)
      assert isinstance(result[2],ast.Assign) and result[2].targets[0].id=="exposure"
      return result
 raise AssertionError("witness guard not found")
gn,wn=guard_nodes(products["source"]),guard_nodes(products["witness"])
assert [ast_dump(n) for n in gn]==[ast_dump(n) for n in wn]
for n,m in zip(gn,wn):assert segment(products["source"],n)==segment(products["witness"],m)
clock_exposures=find_assign(parsed(products["clock"]),"exposure")
native_fn=next(n for n in parsed(products["clock"]).body if isinstance(n,ast.AsyncFunctionDef) and n.name=="require_native_write")
old_exposure=next(n for n in clock_exposures if native_fn.lineno<n.lineno<native_fn.end_lineno)
lines=products["source"].decode().splitlines(keepends=True)
lines[gn[0].lineno-1:gn[-1].end_lineno]=segment(products["clock"],old_exposure)
assert "".join(lines).encode()==products["clock"]
mt=parsed(products["source"]);bt=parsed(products["base"])
changed_functions=[]
base_nodes={n.name:n for n in bt.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))}
for n in mt.body:
 if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and (n.name not in base_nodes or ast_dump(n)!=ast_dump(base_nodes[n.name])):changed_functions.append(n.name)
assert set(changed_functions)=={"enforce_native_dispatch","require_native_write","_recheck_native_dispatch_clock"},changed_functions
pt=parsed(show(P,TEST));st=parsed(tests["source"])
assert [ast_dump(n) for n in st.body[:len(pt.body)]]==[ast_dump(n) for n in pt.body]
new_nodes=st.body[len(pt.body):]
assert len(new_nodes)==3 and all(n.name.startswith("test_combined_") for n in new_nodes)
def param_cases(n):
 count=1
 for deco in n.decorator_list:
  if isinstance(deco,ast.Call) and isinstance(deco.func,ast.Attribute) and deco.func.attr=="parametrize":
   values=ast.literal_eval(deco.args[1]);count*=len(values)
 return count
def top_tests(b):return {n.name:n for n in parsed(b).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith("test_")}
all_tests=top_tests(tests["source"]);baseline_tests=top_tests(tests["base"])
component={}
for key in ("clock","witness"):
 original=parsed(tests[key]);combined_dump=collections.Counter(ast_dump(n) for n in st.body)
 for n in original.body:assert combined_dump[ast_dump(n)]>=1,(key,getattr(n,"name",type(n).__name__))
 fresh={name:n for name,n in top_tests(tests[key]).items() if name not in baseline_tests}
 for name,n in fresh.items():assert ast_dump(n)==ast_dump(all_tests[name])
 component[key]={"functions":sorted(fresh),"cases":sum(param_cases(n) for n in fresh.values()),"original_AST_exact":True}
joint_names={n.name for n in new_nodes};joint_cases=sum(param_cases(n) for n in new_nodes)
assert component["clock"]["cases"]==24 and component["witness"]["cases"]==13 and joint_cases==21
test_cases={name:param_cases(n) for name,n in all_tests.items()}
assert sum(test_cases.values())==84
save("SOURCE-COMPOSITION-REVIEW.json",{"source":S,"tree":identity[1],"parent":P,"base":B,"changed_paths":changed,"entries":len(sr),"all_other_entries_exact":len(sr)-2,"intent_history_empty":True,"AGENTS_blob_unchanged":sr["AGENTS.md"]==br["AGENTS.md"],"runtime_matches_clock_plus_exact_witness_block":True,"component_base_blobs_D465_equal8b":True,"changed_functions":changed_functions,"component_tests":component,"new_interaction_functions":sorted(joint_names),"new_interaction_cases":joint_cases,"authority_cases":sum(test_cases.values()),"all_component_top_level_AST_retained":True,"only_interaction_tests_added_after_parent":True,"runtime_sha256":sha(products["source"]),"test_sha256":sha(tests["source"]),"all_other_baseline_source_preserved_including_A3_Qoyod_inventory":True})
zraw=(A/"R3-COMBINED-NATIVE-01.zip").read_bytes()
assert len(zraw)==690716 and sha(zraw)=="3589d3fac59d1298d13126129e66db09200994ebcc5fbec6bbdebe09200ff19a"
with zipfile.ZipFile(A/"R3-COMBINED-NATIVE-01.zip") as z:
 names=z.namelist();assert len(names)==95==len(set(names)) and z.testzip() is None
 manifest_raw=z.read("NATIVE-MANIFEST.json");manifest=json.loads(manifest_raw)
 assert manifest_raw==(A/"NATIVE-MANIFEST.json").read_bytes()
 assert sha(manifest_raw)=="dd2eb84a526e255d78e4efbd87c9a131f7a36e5deb18c69b124c8ac4089fd4be"
 members=manifest["files"];assert len(members)==94
 assert set(names)=={r["path"] for r in members}|{"NATIVE-MANIFEST.json"}
 for row in members:
  data=z.read(row["path"]);assert len(data)==row["bytes"] and sha(data)==row["sha256"],row["path"]
 assert sha(z.read("REPORT-NATIVE.json"))=="8df3de49321403ea5cd629b09e9bf5e9698c111c5f093a3b2248df826185e9aa"
 native={};module_rows=[]
 for case in ("INTERACTION-01","FULL-NATIVE-01"):
  root="native/"+case+"/"
  def j(file):return json.loads(z.read(root+file))
  result,command,before,after,audit,collected,reports=[j(file) for file in ("RESULT.json","COMMAND.json","SOURCE-BEFORE.json","SOURCE-AFTER.json","AUDIT.json","COLLECTED.json","REPORTS.json")]
  assert before==after and command["input"]==before
  for path,entry in before["files"].items():assert entry["LF_sha256"]==sha(show(S,path))
  assert result["exit"]==audit["exit"]==0
  assert z.read(root+"stderr.log")==b"" and result["stderr_sha256"]==sha(b"")
  assert result["stdout_sha256"]==sha(z.read(root+"stdout.log"))
  assert result["source_unchanged"] is True
  items=ET.fromstring(z.read(root+"junit.xml")).findall(".//testcase")
  names_xml=[x.attrib["name"] for x in items]
  assert len(names_xml)==len(set(names_xml))
  assert not any(x.find("failure") is not None or x.find("error") is not None or x.find("skipped") is not None for x in items)
  names_collected=[x["nodeid"].split("::")[-1] for x in collected]
  assert set(names_xml)==set(names_collected) and len(collected)==len(items)
  assert all(r["outcome"]=="passed" for r in reports)
  for nodeid in {x["nodeid"] for x in collected}:
   assert {x["when"] for x in reports if x["nodeid"]==nodeid}=={"setup","call","teardown"}
  counts=collections.Counter(x["original_name"] for x in collected)
  for name,count in counts.items():
   if name in test_cases:assert test_cases[name]==count,(name,count)
  modules=collections.Counter(x["nodeid"].split("::")[0] for x in collected)
  for key in ("dotenv_attempts","external_socket_attempts","external_DNS_attempts"):assert audit[key]==0
  module_rows+=audit["modules"]
  native[case]={"cases":len(items),"setup_call_teardown_passed":True,"modules":dict(modules),"component_clock":sum(counts[n] for n in component["clock"]["functions"]),"component_witness":sum(counts[n] for n in component["witness"]["functions"]),"joint":sum(counts[n] for n in joint_names),"exit":result["exit"],"stderr_bytes":0,"actual_HEAD":before["HEAD"],"tracked_status":before["status"],"source_bytes_bound_to_final_SHA":True,"python":audit["python"],"external_socket_attempts":audit["external_socket_attempts"],"external_DNS_attempts":audit["external_DNS_attempts"],"dotenv_attempts":audit["dotenv_attempts"],"owned_Mongo_connects":audit["owned_Mongo_connects"],"numeric_loopback_resolutions":audit["numeric_loopback_resolutions"],"stdlib_socketpair_IPC":audit["stdlib_socketpair_IPC"],"command_argv":command["argv"],"environment_keys_only":command["environment_keys_only"],"wall_seconds":result["wall_seconds"]}
 assert native["FULL-NATIVE-01"]["actual_HEAD"]==S and native["FULL-NATIVE-01"]["tracked_status"]==""
 assert native["FULL-NATIVE-01"]["cases"]==133
 assert [native["FULL-NATIVE-01"][k] for k in ("component_clock","component_witness","joint")]==[24,13,21]
 assert native["INTERACTION-01"]["cases"]==21 and native["INTERACTION-01"]["actual_HEAD"]==P
 assert native["INTERACTION-01"]["tracked_status"]==" M "+TEST+"\n"
 unique={}
 for row in module_rows:
  if row["path"] in unique:assert unique[row["path"]]["LF_sha256"]==row["LF_sha256"]
  unique[row["path"]]=row
 blob_ids=sorted({sr[path]["blob"] for path in unique})
 batch=git("cat-file","--batch",input=("\n".join(blob_ids)+"\n").encode()).stdout
 blobs={};offset=0
 for wanted in blob_ids:
  end=batch.index(b"\n",offset);header=batch[offset:end].decode().split()
  assert len(header)==3 and header[0]==wanted and header[1]=="blob",header
  size=int(header[2]);data=batch[end+1:end+1+size];assert len(data)==size and batch[end+1+size:end+2+size]==b"\n"
  blobs[wanted]=data;offset=end+2+size
 assert offset==len(batch)
 imports=[]
 for path,row in sorted(unique.items()):
  data=blobs[sr[path]["blob"]]
  assert sha(data.replace(b"\r\n",b"\n"))==row["LF_sha256"],path
  imports.append({"path":path,"blob":sr[path]["blob"],"git_bytes":len(data),"LF_sha256":row["LF_sha256"],"matched":True})
 save("IMPORTED-SOURCE-INDEPENDENT-REVIEW.json",{"source":S,"unique_paths":len(imports),"observed_aliases":len(module_rows),"all_LF_source_hashes_verified":True,"files":imports})
 save("NATIVE-PACKET-INDEPENDENT-REVIEW.json",{"source":S,"archive_sha256":sha(zraw),"bytes":len(zraw),"members":len(names),"manifest_rows":len(members),"all_member_hashes_and_CRC_verified":True,"manifest_sha256":sha(manifest_raw),"native":native,"imports_unique":len(imports),"all_import_hashes_verified_against_immutable_Git":True,"first_bootstrap_failure_preserved_and_not_product_failure":json.loads(z.read("BOOTSTRAP-FIRST-ERROR.json")),"Mongo_version_receipt":{k:v for k,v in json.loads(z.read("MONGO-OWNERSHIP-READY.json")).items() if k in ("server_version","mongo_version","version","replica_set","ready")}})
save("STATIC-REVIEW-COMMANDS.json",commands)
print(json.dumps({"source":S,"composition_paths":changed,"all_other_entries_exact":len(sr)-2,"clock_cases":24,"witness_cases":13,"joint_cases":21,"native_full_cases":native["FULL-NATIVE-01"]["cases"],"archive_members":len(names),"manifest_rows":len(members),"imports_verified":len(imports),"result":"PASS_STATIC_COMPOSITION_AND_ORIGINAL_RAW_NATIVE_REVIEW"},indent=2))
