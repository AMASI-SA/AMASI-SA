import hashlib
import json
import subprocess
from pathlib import Path

unit = "mezan-csa-agentbot.service"
result = subprocess.run(
    ["systemctl", "show", unit, "-p", "ActiveState", "-p", "SubState",
     "-p", "WorkingDirectory", "-p", "NeedDaemonReload"],
    capture_output=True, text=True, check=True,
)
service = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
flags = ("mezan_catalog_enabled", "v2_commercial_enabled",
         "v2_offer_economics_enabled", "v2_product_commercial_enabled")
out = {"read_only": True, "service": service, "configuration": {}}
for label, path in (
    ("saved", Path("/etc/mezan-csa-agentbot/runtime.json")),
    ("loaded", Path("/run/credentials/mezan-csa-agentbot.service/runtime.json")),
):
    if not path.is_file():
        out["configuration"][label] = {"present": False}
        continue
    with path.open("rb") as handle:
        raw = handle.read(65537)
    if len(raw) > 65536:
        raise SystemExit("RUNTIME_CONFIG_TOO_LARGE")
    cfg = json.loads(raw)
    out["configuration"][label] = {
        "present": True, "sha256": hashlib.sha256(raw).hexdigest(),
        "mode": cfg.get("mode"),
        **{name: cfg.get(name, False) for name in flags},
        "evidence_composition": cfg.get("v2_pilot", {}).get("evidence_composition", False),
    }
cred = Path("/run/credentials/mezan-csa-agentbot.service")
out["loaded_credential_pairs_present"] = {
    purpose: all((cred / ("mezan." + purpose + suffix)).is_file()
                 for suffix in (".key", ".key-id"))
    for purpose in ("stage", "commercial", "offer-economics", "product-commercial")
}
print(json.dumps(out, indent=2))
