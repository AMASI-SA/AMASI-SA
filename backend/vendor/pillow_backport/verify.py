"""Verify the exact Pillow backport before auditing its upstream closure."""
import hashlib, importlib.metadata, json, subprocess, sys, tempfile
from pathlib import Path

import backport
import pack


def require(ok, detail):
    if not ok:
        raise SystemExit(detail)


def verify_patch():
    from PIL import Image, ImageMath, _imagingmath
    dist = importlib.metadata.distribution("pillow")
    require(dist.version == backport.VERSION, "Expected the pinned patched Pillow")
    archive = pack.archive.read_bytes()
    require(archive == pack.build() and hashlib.sha256(archive).hexdigest() ==
            "c60d874cb98f1a3b22251da3fef159ac8fa4d0b92f06a707dc24727ce337d301",
            "Unverified Pillow source package")
    actual = Path(_imagingmath.__file__).read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        rebuilt = backport.compile_math(Path(tmp))
    require(actual == rebuilt, "ImageMath binary differs from source rebuild")
    require(dist.read_text("patched-imagemath.sha256") == backport.digest(actual),
            "Installed extension digest mismatch")
    require(ImageMath._imagingmath is _imagingmath, "Unverified ImageMath provider")
    print("Verified patched ImageMath", backport.digest(actual))
    a = Image.new("I", (1, 1), -(2**31))
    b = Image.new("I", (1, 1), -1)
    for op, expected in [(lambda v: v["a"] / v["b"], -(2**31)),
                         (lambda v: v["a"] % v["b"], 0)]:
        require(ImageMath.lambda_eval(op, a=a, b=b).getpixel((0, 0)) == expected,
                "Backport regression failed")


def audit(req):
    lines = Path(req).read_text().splitlines()
    pin = "pillow==" + backport.VERSION
    require(lines.count(pin) == 1, "Pillow pin missing or duplicated")
    # Audit the full published base including all transitive dependencies.
    # Only the exact advisory covered by the verified binary is resolved.
    lines[lines.index(pin)] = "pillow==13.0.0"
    for folder in ("./backend/vendor/pillow_backport", "./vendor/pillow_backport"):
        lines.remove("--find-links " + folder)
    with tempfile.TemporaryDirectory() as tmp:
        public = Path(tmp) / "requirements.txt"
        public.write_text("\n".join(lines) + "\n")
        proc = subprocess.run([sys.executable, "-m", "pip_audit", "-r", str(public),
                               "--strict", "--format=json"], stdout=subprocess.PIPE)
    require(proc.returncode in (0, 1), "pip-audit failed")
    require(bool(proc.stdout.strip()), "pip-audit did not return a report")
    dependencies = json.loads(proc.stdout)["dependencies"]
    seen = 0
    fixed = 0
    for package in dependencies:
        require("skip_reason" not in package, "Unaudited dependency")
        pillow = package["name"].lower() == "pillow" and package["version"] == "13.0.0"
        seen += int(pillow)
        for issue in package["vulns"]:
            if pillow and issue["id"] == "GHSA-rr9w-vmjp-9cg9":
                fixed += 1
                print("Pillow GHSA-rr9w-vmjp-9cg9 resolved by verified backport")
            else:
                raise SystemExit(f"Unresolved advisory {package['name']} {issue['id']}")
    require(seen == 1 and fixed == proc.returncode, "Inconsistent audit result")
    print("Strict audit complete", len(dependencies))


if __name__ == "__main__":
    verify_patch()
    audit(sys.argv[1])
