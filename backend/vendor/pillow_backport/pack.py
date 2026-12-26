"""Reproduce the local pip source archive and verify it byte for byte."""
import gzip, hashlib, io, sys, tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "pillow-13.0.0+mezan.1"
archive = ROOT / (NAME + ".tar.gz")

def build():
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for filename in ("backport.py", "inputs.json", "official.diff", "pyproject.toml"):
            data = (ROOT / filename).read_bytes()
            entry = tarfile.TarInfo(NAME + "/" + filename)
            entry.size = len(data)
            tf.addfile(entry, io.BytesIO(data))
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=0) as gz:
        gz.write(stream.getvalue())
    return buf.getvalue()

if __name__ == "__main__":
    blob = build()
    if sys.argv[1:] == ["--write"]:
        archive.write_bytes(blob)
    if archive.read_bytes() != blob:
        raise SystemExit("Pillow source archive differs from reviewed files")
    print(hashlib.sha256(blob).hexdigest())
