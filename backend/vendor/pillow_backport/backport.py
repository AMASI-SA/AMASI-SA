"""Rebuild just Pillow's ImageMath extension from the verified 13.0.0 source.
Backport python-pillow/Pillow@f1d7ae17507a9131ee5f7599dd045a6ef4d40e08.
All other binaries come unchanged from the matching, hash-pinned PyPI wheel.
"""
import base64, csv, hashlib, io, json, platform, subprocess, sys, sysconfig
import tarfile, tempfile, urllib.request, zipfile
from pathlib import Path

VERSION = "13.0.0+mezan.1"
ROOT = Path(__file__).resolve().parent

def digest(data):
    return hashlib.sha256(data).hexdigest()

def verified(data, expected):
    if digest(data) != expected:
        raise ValueError("Pillow backport input mismatch")
    return data

def fetch(name):
    url, sha = json.loads((ROOT / "inputs.json").read_text())[name]
    if not url.startswith("https://files.pythonhosted.org/"):
        raise ValueError("untrusted package host")
    with urllib.request.urlopen(url, timeout=90) as response:
        return verified(response.read(), sha)

def compile_math(folder):
    src = fetch("pillow-13.0.0.tar.gz")
    with tarfile.open(fileobj=io.BytesIO(src), mode="r:gz") as tf:
        for entry in tf:
            if not entry.isfile() or not entry.name.startswith("pillow-13.0.0/src/"):
                continue
            rel = Path(entry.name).relative_to("pillow-13.0.0/src")
            if ".." in rel.parts or (rel.suffix != ".h" and str(rel) != "_imagingmath.c"):
                continue
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(tf.extractfile(entry).read())
    c = folder / "_imagingmath.c"
    verified(c.read_bytes(), "ec159e5f604c49120db05879aecb50bf18e69a9ec71e1d765fb2315cfe5712a9")
    subprocess.run(["patch", "--batch", "--fuzz=0", str(c)], check=True,
                   input=(ROOT / "official.diff").read_bytes())
    sha = digest(c.read_bytes())
    if sha != "d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc":
        raise ValueError("Unexpected patched C source: " + sha)
    output = folder / "_imagingmath.so"
    subprocess.run(["cc", "-O2", "-fPIC", "-shared", "-fstack-protector-strong",
                    "-Wl,-z,relro,-z,now", "-I"+sysconfig.get_path("include"),
                    c.name, "-lm", "-o", output.name], cwd=folder, check=True)
    return output.read_bytes()


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    tag = "cp%d%d" % sys.version_info[:2]
    arch = platform.machine()
    original = f"pillow-13.0.0-{tag}-{tag}-manylinux_2_27_{arch}.manylinux_2_28_{arch}.whl"
    output = original.replace("13.0.0", VERSION)
    with tempfile.TemporaryDirectory() as tmp:
        binary = compile_math(Path(tmp))
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    target = "PIL/_imagingmath" + suffix
    info = f"pillow-{VERSION}.dist-info/"
    records = io.StringIO()
    rows = csv.writer(records, lineterminator="\n")
    with zipfile.ZipFile(io.BytesIO(fetch(original))) as src, zipfile.ZipFile(
            Path(wheel_directory)/output, "w", zipfile.ZIP_DEFLATED) as dest:
        if target not in src.namelist():
            raise ValueError("unsupported Pillow ABI")
        def emit(name, data):
            h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.writerow((name, "sha256=" + h, len(data)))
            dest.writestr(name, data)
        for member in src.namelist():
            if member.endswith("/"):
                continue
            name = member.replace("pillow-13.0.0.dist-info/", info)
            if name == info + "RECORD":
                continue
            data = src.read(member)
            if member == target:
                data = binary
            if name == info + "METADATA":
                data = data.replace(b"\nVersion: 13.0.0\n", b"\nVersion: " + VERSION.encode() + b"\n", 1)
            emit(name, data)
        emit(info+"patched-imagemath.sha256", digest(binary).encode())
        rows.writerow((info+"RECORD", "", ""))
        dest.writestr(info+"RECORD", records.getvalue())
    return output
