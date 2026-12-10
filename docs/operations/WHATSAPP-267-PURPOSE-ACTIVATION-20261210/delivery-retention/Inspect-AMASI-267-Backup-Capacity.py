#!/usr/bin/env python3
"""Read only the stopped #267 attempt and backup-capacity metadata.

The generated delivery embeds the independently reviewed host observer. It
does not capture/export a backup, change retention, resume an attempt, or run
the activation launcher. Private backup records are never printed.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

SCHEMA = "amasi267_backup_capacity_owner_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
OLD_SOURCE = "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
PACKAGE_SHA256 = "3b0e0eeacad6973b24b7d83567ec3117df6a835e0ad7cc35087760985c93aee4"
PUBLICATION_SHA256 = "6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1"
PARENT = Path("C:/Users/amasi/AppData/Local/AMASI/OVH-Setup/chatwoot-migration")
DESTINATION = Path("C:/Users/amasi/AMASI-OVH-Recovery/chatwoot-active")
ATTEMPT = "activation-267-e478f145-continuation-v1.json"
HOST_SOURCE_B64 = 'IiIiUmVhZC1vbmx5IGFnZ3JlZ2F0ZSBvYnNlcnZhdGlvbiBvZiB0aGUgc3RvcHBlZCAjMjY3IGJhY2t1cCByZXRlbnRpb24gZ2F0ZS4KClJ1biBhcyBpc29sYXRlZCBQeXRob24gb24gc3RkaW4uIE5vIGhlbHBlciBpcyBpbXBvcnRlZCBvciBleGVjdXRlZCwgbm8gbG9jayBpcwpjcmVhdGVkLCBhbmQgbm8gc2VydmljZSwgdGFzaywgYXJjaGl2ZSwgam91cm5hbCBvciBwb2xpY3kgaXMgY2hhbmdlZC4gU25hcHNob3QKbmFtZXMsIHByaXZhdGUgbWV0YWRhdGEsIGRhdGFiYXNlIGNvdW50cyBhbmQgcGF0aHMgZnJvbSBtZXRhZGF0YSBhcmUgbm90IG91dHB1dC4KIiIiCmltcG9ydCBhc3QKaW1wb3J0IGRhdGV0aW1lIGFzIGR0CmltcG9ydCBmY250bAppbXBvcnQgaGFzaGxpYgppbXBvcnQganNvbgppbXBvcnQgb3MKZnJvbSBwYXRobGliIGltcG9ydCBQYXRoCmltcG9ydCByZQppbXBvcnQgc2lnbmFsCmltcG9ydCBzdGF0CmltcG9ydCBzeXMKaW1wb3J0IHRpbWUKCgpTQ0hFTUEgPSAiYW1hc2kyNjdfcmV0ZW50aW9uX29ic2VydmF0aW9uX3YxIgpTT1VSQ0UgPSAiZTQ3OGYxNDU0ZWM2YzhiMjhhNWM5ZWI1MWUzOWFjNTNiYWY4NDdkYyIKT0xEX1NPVVJDRSA9ICI1MWRkZWM5ZWEzNGRmZDZkZTk4YzFhNGU0MDA3ZWM5NzUzYjAwMjljIgpPTERfSU1BR0UgPSAic2hhMjU2Ojc2YTc5MjM3YTQ1ZjA2NWQ3ZTBjYjZjNjg2NTI2YjQ3OGZiN2ZlODUxMzEwZDlhNDA0NjY3NTM0YmQwZDJmZTUiCk9MRF9TQ09QRSA9ICJjaGF0d29vdC1hY3RpdmUtdjItb3Blbi1vd25lci10ZXN0IgpIT1NUX1NIQTI1NiA9ICI5MDM4MGM4Nzk1MWE5MzhlMzQ0ZTNiZWI5MWUxZGZiYTFlYzg5NTJlMzgwYmEyODJjOTc4NTBkZWI5ZmFhNWJjIgpNQUNISU5FX0lEID0gUGF0aCgiL2V0Yy9tYWNoaW5lLWlkIikKSEVMUEVSID0gUGF0aCgiL3Vzci9sb2NhbC9saWIvYW1hc2ktY2hhdHdvb3QtdjItb3Blbi01MWRkZWM5ZS9yb3V0aW5lX2JhY2t1cF9hY3RpdmUucHkiKQpIRUxQRVJfU0hBMjU2ID0gIjNjMjFiZTdkYTY0YzcxODJjMDhhMjM0M2EzMjllNTY5NWVmOGRjODQxZGUyOGM0ZmM2NTViZjE3YmM5OWYwNDgiClNQT09MID0gUGF0aCgiL3Zhci9saWIvYW1hc2ktY2hhdHdvb3QtYWN0aXZlLWJhY2t1cCIpCkNBUFRVUkVfTE9DSyA9IFBhdGgoIi9ydW4vYW1hc2ktY2hhdHdvb3QtYWN0aXZlLWJhY2t1cC9jYXB0dXJlLmxvY2siKQpDT05USU5VQVRJT04gPSBQYXRoKCIvcm9vdC9hbWFzaS1vdmgtc2V0dXAvY29udGludWF0aW9uLTI2Ny1lNDc4ZjE0NS12MSIpClNXSVRDSF9KT1VSTkFMID0gUGF0aCgiL3Nydi9hbWFzaS9jaGF0d29vdC91bmlmaWVkLTI2Ny1hY3RpdmF0aW9uLSIgKyBTT1VSQ0UpClBSRVBBUkVEX1BST0ZJTEUgPSBQYXRoKCIvcm9vdC9hbWFzaS1vdmgtc2V0dXAvcHJvZmlsZS0yNjctZTQ3OGYxNDUvaW5hY3RpdmUtbWFuaWZlc3QuanNvbiIpCkJBU0VfRklMRVMgPSBmcm96ZW5zZXQoeyJsb2NrIiwgImJlZ2luLmpzb24iLCAiYmVnaW4tY29tcGxldGUuanNvbiJ9KQpJRCA9IHJlLmNvbXBpbGUociJjdy12Mm9wZW4tWzAtOV17OH1UWzAtOV17Nn1aLVswLTlhLWZdezEyfVxaIikKQU5ZX0lEID0gcmUuY29tcGlsZShyImN3LVthLXowLTldezEsMzJ9LVswLTldezh9VFswLTldezZ9Wi1bMC05YS1mXXsxMn1cWiIpCkhFWCA9IHJlLmNvbXBpbGUociJbMC05YS1mXXs2NH1cWiIpCkNPREUgPSByZS5jb21waWxlKHIiW0EtWl1bQS1aMC05X117MSwxMDB9XFoiKQpNQVhfU05BUFNIT1RTID0gMjAKTUFYX1NQT09MID0gMyAqIDEwMjQqKjMKTUFYX0VOVFJJRVMgPSA1MTIKTUFYX0pTT04gPSAyICogMTAyNCoqMgpNQVhfU0VDT05EUyA9IDEyMApNQVhfUkVQT1JUID0gMzI3NjgKQ0hVTksgPSAxMDI0KioyCgoKY2xhc3MgUmVqZWN0ZWQoRXhjZXB0aW9uKToKICAgIHBhc3MKCgpjbGFzcyBEZWFkbGluZShCYXNlRXhjZXB0aW9uKToKICAgIHBhc3MKCgpkZWYgbmVlZCh2YWx1ZSwgY29kZSk6CiAgICBpZiBub3QgdmFsdWU6CiAgICAgICAgcmFpc2UgUmVqZWN0ZWQoY29kZSkKCgpkZWYgc2lnbmF0dXJlKHZhbHVlKToKICAgIHJldHVybiAodmFsdWUuc3RfZGV2LCB2YWx1ZS5zdF9pbm8sIHZhbHVlLnN0X21vZGUsIHZhbHVlLnN0X3VpZCwKICAgICAgICAgICAgdmFsdWUuc3RfZ2lkLCB2YWx1ZS5zdF9ubGluaywgdmFsdWUuc3Rfc2l6ZSwKICAgICAgICAgICAgdmFsdWUuc3RfbXRpbWVfbnMsIHZhbHVlLnN0X2N0aW1lX25zKQoKCmRlZiBwYXJzZShyYXcpOgogICAgZGVmIHBhaXJzKHJvd3MpOgogICAgICAgIHJlc3VsdCA9IHt9CiAgICAgICAgZm9yIGtleSwgdmFsdWUgaW4gcm93czoKICAgICAgICAgICAgbmVlZChrZXkgbm90IGluIHJlc3VsdCwgIkRVUExJQ0FURV9KU09OX0tFWSIpCiAgICAgICAgICAgIHJlc3VsdFtrZXldID0gdmFsdWUKICAgICAgICByZXR1cm4gcmVzdWx0CiAgICB0cnk6CiAgICAgICAgcmVzdWx0ID0ganNvbi5sb2FkcyhyYXcuZGVjb2RlKCJ1dGYtOCIpLCBvYmplY3RfcGFpcnNfaG9vaz1wYWlycywKICAgICAgICAgICAgcGFyc2VfY29uc3RhbnQ9bGFtYmRhIF86IChfIGZvciBfIGluICgpKS50aHJvdyhSZWplY3RlZCgiTk9ORklOSVRFX0pTT04iKSkpCiAgICBleGNlcHQgKFZhbHVlRXJyb3IsIFVuaWNvZGVFcnJvcik6CiAgICAgICAgcmFpc2UgUmVqZWN0ZWQoIlBSSVZBVEVfTUVUQURBVEFfSU5WQUxJRCIpIGZyb20gTm9uZQogICAgbmVlZCh0eXBlKHJlc3VsdCkgaXMgZGljdCwgIlBSSVZBVEVfTUVUQURBVEFfSU5WQUxJRCIpCiAgICByZXR1cm4gcmVzdWx0CgoKY2xhc3MgUmVhZGVyOgogICAgIiIiUmVhZC1vbmx5LCBib3VuZGVkIGZpbGVzeXN0ZW0gYWNjZXNzIHdpdGggZmluYWwgaWRlbnRpdHkgcmVjaGVja3MuIiIiCiAgICBkZWYgX19pbml0X18oc2VsZik6CiAgICAgICAgc2VsZi5zZWVuID0ge30KICAgICAgICBzZWxmLm1pc3NpbmcgPSBzZXQoKQogICAgICAgIHNlbGYuZGVhZGxpbmUgPSB0aW1lLm1vbm90b25pYygpICsgTUFYX1NFQ09ORFMKCiAgICBkZWYgY2hlY2tfdGltZShzZWxmKToKICAgICAgICBuZWVkKHRpbWUubW9ub3RvbmljKCkgPD0gc2VsZi5kZWFkbGluZSwgIk9CU0VSVkFUSU9OX0RFQURMSU5FIikKCiAgICBkZWYgcmVtZW1iZXIoc2VsZiwgcGF0aCwgdmFsdWUpOgogICAgICAgIHNlbGYuY2hlY2tfdGltZSgpCiAgICAgICAgaXRlbSA9IHNpZ25hdHVyZSh2YWx1ZSkKICAgICAgICBuZWVkKHBhdGggbm90IGluIHNlbGYubWlzc2luZywgIk9CU0VSVkFUSU9OX0NIQU5HRUQiKQogICAgICAgIG5lZWQocGF0aCBub3QgaW4gc2VsZi5zZWVuIG9yIHNlbGYuc2VlbltwYXRoXSA9PSBpdGVtLCAiT0JTRVJWQVRJT05fQ0hBTkdFRCIpCiAgICAgICAgc2VsZi5zZWVuW3BhdGhdID0gaXRlbQogICAgICAgIHJldHVybiB2YWx1ZQoKICAgIGRlZiBkaXJlY3Rvcnkoc2VsZiwgcGF0aCwgcHJpdmF0ZT1GYWxzZSk6CiAgICAgICAgdmFsdWUgPSBwYXRoLmxzdGF0KCkKICAgICAgICBuZWVkKHBhdGgucmVzb2x2ZShzdHJpY3Q9VHJ1ZSkgPT0gcGF0aCBhbmQgc3RhdC5TX0lTRElSKHZhbHVlLnN0X21vZGUpCiAgICAgICAgICAgICBhbmQgdmFsdWUuc3RfdWlkID09IDAgYW5kIG5vdCB2YWx1ZS5zdF9tb2RlICYgKDBvMDc3IGlmIHByaXZhdGUgZWxzZSAwbzAyMiksCiAgICAgICAgICAgICAiRElSRUNUT1JZX01FVEFEQVRBX1JFSkVDVEVEIikKICAgICAgICByZXR1cm4gc2VsZi5yZW1lbWJlcihwYXRoLCB2YWx1ZSkKCiAgICBkZWYgcmVndWxhcihzZWxmLCBwYXRoLCAqLCBwcml2YXRlPVRydWUsIG1heGltdW09TUFYX0pTT04sIGVtcHR5PUZhbHNlKToKICAgICAgICB2YWx1ZSA9IHBhdGgubHN0YXQoKQogICAgICAgIG5lZWQocGF0aC5yZXNvbHZlKHN0cmljdD1UcnVlKSA9PSBwYXRoIGFuZCBzdGF0LlNfSVNSRUcodmFsdWUuc3RfbW9kZSkKICAgICAgICAgICAgIGFuZCB2YWx1ZS5zdF91aWQgPT0gMCBhbmQgdmFsdWUuc3RfbmxpbmsgPT0gMQogICAgICAgICAgICAgYW5kIG5vdCB2YWx1ZS5zdF9tb2RlICYgKDBvMDc3IGlmIHByaXZhdGUgZWxzZSAwbzAyMikKICAgICAgICAgICAgIGFuZCAoMCA8PSB2YWx1ZS5zdF9zaXplIGlmIGVtcHR5IGVsc2UgMCA8IHZhbHVlLnN0X3NpemUpCiAgICAgICAgICAgICBhbmQgdmFsdWUuc3Rfc2l6ZSA8PSBtYXhpbXVtLCAiRklMRV9NRVRBREFUQV9SRUpFQ1RFRCIpCiAgICAgICAgcmV0dXJuIHNlbGYucmVtZW1iZXIocGF0aCwgdmFsdWUpCgogICAgZGVmIHByZXNlbnQoc2VsZiwgcGF0aCk6CiAgICAgICAgdHJ5OgogICAgICAgICAgICB2YWx1ZSA9IHBhdGgubHN0YXQoKQogICAgICAgIGV4Y2VwdCBGaWxlTm90Rm91bmRFcnJvcjoKICAgICAgICAgICAgbmVlZChwYXRoIG5vdCBpbiBzZWxmLnNlZW4sICJPQlNFUlZBVElPTl9DSEFOR0VEIikKICAgICAgICAgICAgc2VsZi5taXNzaW5nLmFkZChwYXRoKQogICAgICAgICAgICByZXR1cm4gRmFsc2UKICAgICAgICBzZWxmLnJlbWVtYmVyKHBhdGgsIHZhbHVlKQogICAgICAgIHJldHVybiBUcnVlCgogICAgZGVmIHJlYWQoc2VsZiwgcGF0aCwgKiwgcHJpdmF0ZT1UcnVlLCBtYXhpbXVtPU1BWF9KU09OLCBlbXB0eT1GYWxzZSwgZGlnZXN0X29ubHk9RmFsc2UpOgogICAgICAgIGJlZm9yZSA9IHNlbGYucmVndWxhcihwYXRoLCBwcml2YXRlPXByaXZhdGUsIG1heGltdW09bWF4aW11bSwgZW1wdHk9ZW1wdHkpCiAgICAgICAgZmQgPSBvcy5vcGVuKHBhdGgsIG9zLk9fUkRPTkxZIHwgb3MuT19OT0ZPTExPVyB8IG9zLk9fTk9OQkxPQ0sgfCBvcy5PX0NMT0VYRUMpCiAgICAgICAgYmxvY2tzID0gW10KICAgICAgICBkaWdlc3RvciA9IGhhc2hsaWIuc2hhMjU2KCkKICAgICAgICBsZW5ndGggPSAwCiAgICAgICAgdHJ5OgogICAgICAgICAgICBuZWVkKHNpZ25hdHVyZShvcy5mc3RhdChmZCkpID09IHNpZ25hdHVyZShiZWZvcmUpLCAiT0JTRVJWQVRJT05fQ0hBTkdFRCIpCiAgICAgICAgICAgIHdoaWxlIFRydWU6CiAgICAgICAgICAgICAgICBzZWxmLmNoZWNrX3RpbWUoKQogICAgICAgICAgICAgICAgYmxvY2sgPSBvcy5yZWFkKGZkLCBtaW4oQ0hVTkssIG1heGltdW0gKyAxIC0gbGVuZ3RoKSkKICAgICAgICAgICAgICAgIGlmIG5vdCBibG9jazoKICAgICAgICAgICAgICAgICAgICBicmVhawogICAgICAgICAgICAgICAgbGVuZ3RoICs9IGxlbihibG9jaykKICAgICAgICAgICAgICAgIG5lZWQobGVuZ3RoIDw9IG1heGltdW0gYW5kIGxlbmd0aCA8PSBiZWZvcmUuc3Rfc2l6ZSwgIk9CU0VSVkFUSU9OX0NIQU5HRUQiKQogICAgICAgICAgICAgICAgZGlnZXN0b3IudXBkYXRlKGJsb2NrKQogICAgICAgICAgICAgICAgaWYgbm90IGRpZ2VzdF9vbmx5OgogICAgICAgICAgICAgICAgICAgIGJsb2Nrcy5hcHBlbmQoYmxvY2spCiAgICAgICAgICAgIG5lZWQoc2lnbmF0dXJlKG9zLmZzdGF0KGZkKSkgPT0gc2lnbmF0dXJlKGJlZm9yZSkgYW5kIGxlbmd0aCA9PSBiZWZvcmUuc3Rfc2l6ZSwKICAgICAgICAgICAgICAgICAiT0JTRVJWQVRJT05fQ0hBTkdFRCIpCiAgICAgICAgZmluYWxseToKICAgICAgICAgICAgb3MuY2xvc2UoZmQpCiAgICAgICAgc2VsZi5yZWd1bGFyKHBhdGgsIHByaXZhdGU9cHJpdmF0ZSwgbWF4aW11bT1tYXhpbXVtLCBlbXB0eT1lbXB0eSkKICAgICAgICByZXR1cm4gZGlnZXN0b3IuaGV4ZGlnZXN0KCkgaWYgZGlnZXN0X29ubHkgZWxzZSBiIiIuam9pbihibG9ja3MpCgogICAgZGVmIG9wdGlvbmFsX2pzb24oc2VsZiwgcGF0aCk6CiAgICAgICAgcmV0dXJuIHBhcnNlKHNlbGYucmVhZChwYXRoKSkgaWYgc2VsZi5wcmVzZW50KHBhdGgpIGVsc2UgTm9uZQoKICAgIGRlZiBpbnZlbnRvcnkoc2VsZiwgcGF0aCk6CiAgICAgICAgc2VsZi5kaXJlY3RvcnkocGF0aCwgcHJpdmF0ZT1UcnVlKQogICAgICAgIHJlc3VsdCA9IHt9CiAgICAgICAgd2l0aCBvcy5zY2FuZGlyKHBhdGgpIGFzIGVudHJpZXM6CiAgICAgICAgICAgIGZvciBlbnRyeSBpbiBlbnRyaWVzOgogICAgICAgICAgICAgICAgbmVlZChsZW4ocmVzdWx0KSA8IE1BWF9FTlRSSUVTLCAiRElSRUNUT1JZX0VOVFJZX0xJTUlUIikKICAgICAgICAgICAgICAgIGl0ZW0gPSBwYXRoIC8gZW50cnkubmFtZQogICAgICAgICAgICAgICAgdmFsdWUgPSBzZWxmLnJlZ3VsYXIoaXRlbSwgbWF4aW11bT1NQVhfU1BPT0wgKiAyLCBlbXB0eT1UcnVlKQogICAgICAgICAgICAgICAgcmVzdWx0W2VudHJ5Lm5hbWVdID0gdmFsdWUKICAgICAgICBzZWxmLmRpcmVjdG9yeShwYXRoLCBwcml2YXRlPVRydWUpCiAgICAgICAgcmV0dXJuIHJlc3VsdAoKICAgIGRlZiB1bmNoYW5nZWQoc2VsZik6CiAgICAgICAgc2VsZi5jaGVja190aW1lKCkKICAgICAgICBmb3IgcGF0aCwgd2FudGVkIGluIHNlbGYuc2Vlbi5pdGVtcygpOgogICAgICAgICAgICBuZWVkKHNpZ25hdHVyZShwYXRoLmxzdGF0KCkpID09IHdhbnRlZCwgIk9CU0VSVkFUSU9OX0NIQU5HRUQiKQogICAgICAgIGZvciBwYXRoIGluIHNlbGYubWlzc2luZzoKICAgICAgICAgICAgdHJ5OgogICAgICAgICAgICAgICAgcGF0aC5sc3RhdCgpCiAgICAgICAgICAgIGV4Y2VwdCBGaWxlTm90Rm91bmRFcnJvcjoKICAgICAgICAgICAgICAgIGNvbnRpbnVlCiAgICAgICAgICAgIHJhaXNlIFJlamVjdGVkKCJPQlNFUlZBVElPTl9DSEFOR0VEIikKCgpkZWYgc3VtbWFyaXplX2VudHJpZXMoZW50cmllcyk6CiAgICAiIiJQdXJlIGNvdW50L2J5dGUgY2FsY3VsYXRpb24gbWF0Y2hpbmcgdGhlIGZyb3plbiBoZWxwZXIncyBzdWZmaXggcnVsZXMuIiIiCiAgICBjb21wbGV0ZSA9IFtzaXplIGZvciBuYW1lLCBzaXplIGluIGVudHJpZXMgaWYgbmFtZS5lbmRzd2l0aCgiLnRhci5hZ2UiKV0KICAgIHBhcnRpYWwgPSBbc2l6ZSBmb3IgbmFtZSwgc2l6ZSBpbiBlbnRyaWVzIGlmIG5hbWUuZW5kc3dpdGgoIi50YXIuYWdlLnBhcnRpYWwiKV0KICAgIGNvdW50ID0gbGVuKGNvbXBsZXRlKSArIGxlbihwYXJ0aWFsKQogICAgc2l6ZSA9IHN1bShjb21wbGV0ZSkgKyBzdW0ocGFydGlhbCkKICAgIHJldHVybiB7ImNvbXBsZXRlX2NvdW50IjogbGVuKGNvbXBsZXRlKSwgInBhcnRpYWxfY291bnQiOiBsZW4ocGFydGlhbCksCiAgICAgICAgImNvdW50IjogY291bnQsICJjb21wbGV0ZV9ieXRlcyI6IHN1bShjb21wbGV0ZSksICJwYXJ0aWFsX2J5dGVzIjogc3VtKHBhcnRpYWwpLAogICAgICAgICJjaXBoZXJ0ZXh0X2J5dGVzIjogc2l6ZSwgImNvdW50X2xpbWl0X3JlYWNoZWQiOiBjb3VudCA+PSBNQVhfU05BUFNIT1RTLAogICAgICAgICJieXRlX2xpbWl0X2V4Y2VlZGVkIjogc2l6ZSA+IE1BWF9TUE9PTCwKICAgICAgICAiY2FwYWNpdHlfZ2F0ZV9wYXNzZXMiOiBjb3VudCA8IE1BWF9TTkFQU0hPVFMgYW5kIHNpemUgPD0gTUFYX1NQT09MfQoKCmRlZiBhbmNob3JfaWQodmFsdWUpOgogICAgaXRlbSA9IHZhbHVlLmdldCgic25hcHNob3RfaWQiKSBpZiB0eXBlKHZhbHVlKSBpcyBkaWN0IGVsc2UgTm9uZQogICAgcmV0dXJuIGl0ZW0gaWYgdHlwZShpdGVtKSBpcyBzdHIgYW5kIEFOWV9JRC5mdWxsbWF0Y2goaXRlbSkgZWxzZSBOb25lCgoKZGVmIGxhdGVzdF9vYnNlcnZhdGlvbihyZWFkZXIsIGxhdGVzdCwgY3VycmVudCk6CiAgICByZXN1bHQgPSB7InByZXNlbnQiOiBsYXRlc3QgaXMgbm90IE5vbmUsICJzb3VyY2VfbWF0Y2hlc19leHBlY3RlZCI6IEZhbHNlLAogICAgICAgICJzY29wZV9tYXRjaGVzX2V4cGVjdGVkIjogRmFsc2UsICJpbWFnZV9tYXRjaGVzX2V4cGVjdGVkIjogRmFsc2UsCiAgICAgICAgIm1ldGFkYXRhX2FsaWFzX21hdGNoZXMiOiBGYWxzZSwgImFnZV9zZWNvbmRzIjogTm9uZSwKICAgICAgICAiY2lwaGVyX3ByZXNlbnQiOiBGYWxzZSwgImNpcGhlcl9zaXplX21hdGNoZXMiOiBGYWxzZSwKICAgICAgICAiY2lwaGVyX2hhc2hfY2hlY2tlZCI6IEZhbHNlLCAiY2lwaGVyX2hhc2hfbWF0Y2hlcyI6IEZhbHNlLAogICAgICAgICJyZXVzYWJsZSI6IEZhbHNlLCAicmV1c2VfcmVhc29uIjogIkxBVEVTVF9NRVRBREFUQV9NSVNTSU5HIn0KICAgIGlmIGxhdGVzdCBpcyBOb25lOgogICAgICAgIHJldHVybiByZXN1bHQKICAgIHJlc3VsdC51cGRhdGUoc291cmNlX21hdGNoZXNfZXhwZWN0ZWQ9bGF0ZXN0LmdldCgic291cmNlX3NoYSIpID09IE9MRF9TT1VSQ0UsCiAgICAgICAgICAgICAgICAgIHNjb3BlX21hdGNoZXNfZXhwZWN0ZWQ9bGF0ZXN0LmdldCgic2NvcGUiKSA9PSBPTERfU0NPUEUsCiAgICAgICAgICAgICAgICAgIGltYWdlX21hdGNoZXNfZXhwZWN0ZWQ9bGF0ZXN0LmdldCgiaW1hZ2VfaWQiKSA9PSBPTERfSU1BR0UpCiAgICB0cnk6CiAgICAgICAgaWRlbnRpZmllciA9IGxhdGVzdC5nZXQoInNuYXBzaG90X2lkIikKICAgICAgICBuZWVkKHR5cGUoaWRlbnRpZmllcikgaXMgc3RyIGFuZCBJRC5mdWxsbWF0Y2goaWRlbnRpZmllciksICJTTkFQU0hPVF9JRF9JTlZBTElEIikKICAgICAgICBtZXRhZGF0YV9wYXRoID0gU1BPT0wgLyAoaWRlbnRpZmllciArICIuanNvbiIpCiAgICAgICAgbmVlZChyZWFkZXIucHJlc2VudChtZXRhZGF0YV9wYXRoKSwgIlNOQVBTSE9UX01FVEFEQVRBX01JU1NJTkciKQogICAgICAgIHZhbHVlID0gcGFyc2UocmVhZGVyLnJlYWQobWV0YWRhdGFfcGF0aCkpCiAgICAgICAgbmVlZCh2YWx1ZS5nZXQoInNjaGVtYSIpID09IDEgYW5kIHZhbHVlLmdldCgic2NvcGUiKSA9PSBPTERfU0NPUEUKICAgICAgICAgICAgIGFuZCB2YWx1ZS5nZXQoInNuYXBzaG90X2lkIikgPT0gaWRlbnRpZmllciBhbmQgdmFsdWUuZ2V0KCJtYWNoaW5lX2lkX3NoYTI1NiIpID09IEhPU1RfU0hBMjU2CiAgICAgICAgICAgICBhbmQgdmFsdWUuZ2V0KCJzb3VyY2Vfc2hhIikgPT0gT0xEX1NPVVJDRSBhbmQgdmFsdWUuZ2V0KCJpbWFnZV9pZCIpID09IE9MRF9JTUFHRQogICAgICAgICAgICAgYW5kIHZhbHVlLmdldCgiY3Jvc3NfY29tcG9uZW50X2F0b21pYyIpIGlzIEZhbHNlCiAgICAgICAgICAgICBhbmQgdHlwZSh2YWx1ZS5nZXQoImNpcGhlcl9zaGEyNTYiKSkgaXMgc3RyIGFuZCBIRVguZnVsbG1hdGNoKHZhbHVlWyJjaXBoZXJfc2hhMjU2Il0pCiAgICAgICAgICAgICBhbmQgdHlwZSh2YWx1ZS5nZXQoImNpcGhlcl9ieXRlcyIpKSBpcyBpbnQgYW5kIDAgPCB2YWx1ZVsiY2lwaGVyX2J5dGVzIl0gPD0gTUFYX1NQT09MLAogICAgICAgICAgICAgIlNOQVBTSE9UX01FVEFEQVRBX0lOVkFMSUQiKQogICAgICAgIHJlc3VsdFsibWV0YWRhdGFfYWxpYXNfbWF0Y2hlcyJdID0gdmFsdWUgPT0gbGF0ZXN0CiAgICAgICAgbmVlZChyZXN1bHRbIm1ldGFkYXRhX2FsaWFzX21hdGNoZXMiXSwgIkxBVEVTVF9CQUNLVVBfUFJPRklMRV9DSEFOR0VEIikKICAgICAgICB0cnk6CiAgICAgICAgICAgIHN0YW1wID0gZHQuZGF0ZXRpbWUuZnJvbWlzb2Zvcm1hdCh2YWx1ZVsiY29tcGxldGVkX2F0Il0pCiAgICAgICAgICAgIG5lZWQoc3RhbXAudHppbmZvIGlzIG5vdCBOb25lIGFuZCBzdGFtcC51dGNvZmZzZXQoKSBpcyBub3QgTm9uZSwgIkJBQ0tVUF9USU1FX0lOVkFMSUQiKQogICAgICAgICAgICBhZ2UgPSAoY3VycmVudCAtIHN0YW1wKS50b3RhbF9zZWNvbmRzKCkKICAgICAgICBleGNlcHQgKFZhbHVlRXJyb3IsIFR5cGVFcnJvciwgS2V5RXJyb3IsIE92ZXJmbG93RXJyb3IpOgogICAgICAgICAgICByYWlzZSBSZWplY3RlZCgiQkFDS1VQX1RJTUVfSU5WQUxJRCIpIGZyb20gTm9uZQogICAgICAgIHJlc3VsdFsiYWdlX3NlY29uZHMiXSA9IGludChhZ2UpCiAgICAgICAgYXJjaGl2ZSA9IFNQT09MIC8gKGlkZW50aWZpZXIgKyAiLnRhci5hZ2UiKQogICAgICAgIHJlc3VsdFsiY2lwaGVyX3ByZXNlbnQiXSA9IHJlYWRlci5wcmVzZW50KGFyY2hpdmUpCiAgICAgICAgaWYgcmVzdWx0WyJjaXBoZXJfcHJlc2VudCJdOgogICAgICAgICAgICBpbmZvID0gcmVhZGVyLnJlZ3VsYXIoYXJjaGl2ZSwgbWF4aW11bT1NQVhfU1BPT0wpCiAgICAgICAgICAgIHJlc3VsdFsiY2lwaGVyX3NpemVfbWF0Y2hlcyJdID0gaW5mby5zdF9zaXplID09IHZhbHVlWyJjaXBoZXJfYnl0ZXMiXQogICAgICAgICMgS2VlcCB0aGUgY29udHJvbGxlcidzIHJlYXNvbiBwcmVjZWRlbmNlOiBmcmVzaG5lc3MgcHJlY2VkZXMgaGFzaGluZy4KICAgICAgICBuZWVkKDAgPD0gYWdlIDw9IDcyMDAsICJGUkVTSF9CQUNLVVBfUkVRVUlSRUQiKQogICAgICAgIG5lZWQocmVzdWx0WyJjaXBoZXJfcHJlc2VudCJdLCAiQkFDS1VQX0NJUEhFUlRFWFRfTUlTU0lORyIpCiAgICAgICAgbmVlZChyZXN1bHRbImNpcGhlcl9zaXplX21hdGNoZXMiXSwgIkFSQ0hJVkVfU0laRV9DSEFOR0VEIikKICAgICAgICBkaWdlc3QgPSByZWFkZXIucmVhZChhcmNoaXZlLCBtYXhpbXVtPU1BWF9TUE9PTCwgZGlnZXN0X29ubHk9VHJ1ZSkKICAgICAgICByZXN1bHRbImNpcGhlcl9oYXNoX2NoZWNrZWQiXSA9IFRydWUKICAgICAgICByZXN1bHRbImNpcGhlcl9oYXNoX21hdGNoZXMiXSA9IGRpZ2VzdCA9PSB2YWx1ZVsiY2lwaGVyX3NoYTI1NiJdCiAgICAgICAgbmVlZChyZXN1bHRbImNpcGhlcl9oYXNoX21hdGNoZXMiXSwgIkFSQ0hJVkVfSEFTSF9DSEFOR0VEIikKICAgICAgICByZXN1bHQudXBkYXRlKHJldXNhYmxlPVRydWUsIHJldXNlX3JlYXNvbj0iRlJFU0hfQkFDS1VQX1JFVVNBQkxFIikKICAgIGV4Y2VwdCBSZWplY3RlZCBhcyBlcnJvcjoKICAgICAgICBpZiBzdHIoZXJyb3IpIGluIHsiT0JTRVJWQVRJT05fQ0hBTkdFRCIsICJPQlNFUlZBVElPTl9ERUFETElORSJ9OgogICAgICAgICAgICByYWlzZQogICAgICAgIHJlc3VsdFsicmV1c2VfcmVhc29uIl0gPSBzdHIoZXJyb3IpCiAgICByZXR1cm4gcmVzdWx0CgoKZGVmIGZyb250aWVyKHJlYWRlcik6CiAgICByZWFkZXIuZGlyZWN0b3J5KENPTlRJTlVBVElPTi5wYXJlbnQpCiAgICBlbnRyaWVzID0gcmVhZGVyLmludmVudG9yeShDT05USU5VQVRJT04pCiAgICByZWFkZXIuZGlyZWN0b3J5KFNXSVRDSF9KT1VSTkFMLnBhcmVudCkKICAgIHN3aXRjaF9hYnNlbnQgPSBub3QgcmVhZGVyLnByZXNlbnQoU1dJVENIX0pPVVJOQUwpCiAgICByZWFkZXIuZGlyZWN0b3J5KFBSRVBBUkVEX1BST0ZJTEUucGFyZW50LCBwcml2YXRlPVRydWUpCiAgICBwcm9maWxlID0gcmVhZGVyLnJlYWQoUFJFUEFSRURfUFJPRklMRSwgbWF4aW11bT0xMjggKiAxMDI0KQogICAgdmFsdWUgPSBwYXJzZShwcm9maWxlKQogICAgcmV0dXJuIHsiY29udGludWF0aW9uX2V4YWN0X2Jhc2VfZmlsZXMiOiBzZXQoZW50cmllcykgPT0gQkFTRV9GSUxFUywKICAgICAgICAiY29udGludWF0aW9uX3ByaXZhdGVfZmlsZV9tZXRhZGF0YV92ZXJpZmllZCI6IFRydWUsCiAgICAgICAgInN3aXRjaF9qb3VybmFsX2Fic2VudCI6IHN3aXRjaF9hYnNlbnQsCiAgICAgICAgInByZXBhcmVkX3Byb2ZpbGVfc2hhMjU2IjogaGFzaGxpYi5zaGEyNTYocHJvZmlsZSkuaGV4ZGlnZXN0KCksCiAgICAgICAgInByZXBhcmVkX3Byb2ZpbGVfc291cmNlX21hdGNoZXMiOiB2YWx1ZS5nZXQoInNvdXJjZV9zaGEiKSA9PSBTT1VSQ0V9CgoKZGVmIG9ic2VydmUoKToKICAgIG5lZWQob3MuZ2V0ZXVpZCgpID09IDAsICJST09UX1JFUVVJUkVEIikKICAgIG5lZWQobm90IGFueShrZXkuc3RhcnRzd2l0aCgoIkRPQ0tFUl8iLCAiQ09NUE9TRV8iKSkgZm9yIGtleSBpbiBvcy5lbnZpcm9uKSwKICAgICAgICAgIkRPQ0tFUl9PVkVSUklERV9GT1JCSURERU4iKQogICAgcmVhZGVyID0gUmVhZGVyKCkKICAgIHJlYWRlci5kaXJlY3RvcnkoTUFDSElORV9JRC5wYXJlbnQpCiAgICBtYWNoaW5lID0gcmVhZGVyLnJlYWQoTUFDSElORV9JRCwgcHJpdmF0ZT1GYWxzZSwgbWF4aW11bT00MDk2KQogICAgbmVlZChoYXNobGliLnNoYTI1NihtYWNoaW5lLnN0cmlwKCkpLmhleGRpZ2VzdCgpID09IEhPU1RfU0hBMjU2LCAiV1JPTkdfQkFDS1VQX0hPU1QiKQogICAgcmVhZGVyLmRpcmVjdG9yeShIRUxQRVIucGFyZW50LnBhcmVudCkKICAgIHJlYWRlci5kaXJlY3RvcnkoSEVMUEVSLnBhcmVudCkKICAgIGhlbHBlciA9IHJlYWRlci5yZWFkKEhFTFBFUiwgcHJpdmF0ZT1GYWxzZSwgbWF4aW11bT0xMjggKiAxMDI0KQogICAgbmVlZChoYXNobGliLnNoYTI1NihoZWxwZXIpLmhleGRpZ2VzdCgpID09IEhFTFBFUl9TSEEyNTYsICJCQUNLVVBfSEVMUEVSX1BJTl9DSEFOR0VEIikKICAgICMgRW1pdCBvbmx5IGNvZGVzIGxpdGVyYWxseSBwcmVzZW50IGluIHRoZSBhdXRoZW50aWNhdGVkIHB1YmxpYyBoZWxwZXIsCiAgICAjIG5ldmVyIGFyYml0cmFyeSBzdHJpbmdzIHJldGFpbmVkIGluIGEgcHJpdmF0ZSBhdHRlbXB0IHJlY29yZC4KICAgIGJhY2t1cF9jb2RlcyA9IGZyb3plbnNldChub2RlLnZhbHVlIGZvciBub2RlIGluIGFzdC53YWxrKGFzdC5wYXJzZShoZWxwZXIpKQogICAgICAgIGlmIGlzaW5zdGFuY2Uobm9kZSwgYXN0LkNvbnN0YW50KSBhbmQgdHlwZShub2RlLnZhbHVlKSBpcyBzdHIgYW5kIENPREUuZnVsbG1hdGNoKG5vZGUudmFsdWUpKQogICAgcmVhZGVyLmRpcmVjdG9yeShDQVBUVVJFX0xPQ0sucGFyZW50LCBwcml2YXRlPVRydWUpCiAgICBsb2NrX2luZm8gPSByZWFkZXIucmVndWxhcihDQVBUVVJFX0xPQ0ssIG1heGltdW09NDA5NiwgZW1wdHk9VHJ1ZSkKICAgIGxvY2sgPSBvcy5vcGVuKENBUFRVUkVfTE9DSywgb3MuT19SRE9OTFkgfCBvcy5PX05PRk9MTE9XIHwgb3MuT19OT05CTE9DSyB8IG9zLk9fQ0xPRVhFQykKICAgIHRyeToKICAgICAgICBuZWVkKHNpZ25hdHVyZShvcy5mc3RhdChsb2NrKSkgPT0gc2lnbmF0dXJlKGxvY2tfaW5mbyksICJDQVBUVVJFX0xPQ0tfQ0hBTkdFRCIpCiAgICAgICAgdHJ5OgogICAgICAgICAgICBmY250bC5mbG9jayhsb2NrLCBmY250bC5MT0NLX1NIIHwgZmNudGwuTE9DS19OQikKICAgICAgICBleGNlcHQgQmxvY2tpbmdJT0Vycm9yOgogICAgICAgICAgICByYWlzZSBSZWplY3RlZCgiQkFDS1VQX0NBUFRVUkVfQlVTWSIpIGZyb20gTm9uZQogICAgICAgIGN1cnJlbnQgPSBkdC5kYXRldGltZS5ub3coZHQudGltZXpvbmUudXRjKQogICAgICAgIGVudHJpZXMgPSByZWFkZXIuaW52ZW50b3J5KFNQT09MKQogICAgICAgIHN1bW1hcnkgPSBzdW1tYXJpemVfZW50cmllcyhbKG5hbWUsIHZhbHVlLnN0X3NpemUpIGZvciBuYW1lLCB2YWx1ZSBpbiBlbnRyaWVzLml0ZW1zKCldKQogICAgICAgIHN1bW1hcnlbImN1cnJlbnRfcHJlZml4X2NvbXBsZXRlX2NvdW50Il0gPSBzdW0oMSBmb3IgbmFtZSBpbiBlbnRyaWVzCiAgICAgICAgICAgIGlmIG5hbWUuZW5kc3dpdGgoIi50YXIuYWdlIikgYW5kIElELmZ1bGxtYXRjaChuYW1lWzotOF0pKQogICAgICAgIHN1bW1hcnlbIm90aGVyX2NvbXBsZXRlX2NvdW50Il0gPSBzdW1tYXJ5WyJjb21wbGV0ZV9jb3VudCJdIC0gc3VtbWFyeVsiY3VycmVudF9wcmVmaXhfY29tcGxldGVfY291bnQiXQogICAgICAgIGxhdGVzdCA9IHJlYWRlci5vcHRpb25hbF9qc29uKFNQT09MIC8gIm1ldGFkYXRhLmxhdGVzdC5qc29uIikKICAgICAgICBhY2sgPSByZWFkZXIub3B0aW9uYWxfanNvbihTUE9PTCAvICJleHBvcnQubGF0ZXN0Lmpzb24iKQogICAgICAgIGF0dGVtcHQgPSByZWFkZXIub3B0aW9uYWxfanNvbihTUE9PTCAvICJhdHRlbXB0LmxhdGVzdC5qc29uIikKICAgICAgICBsYXRlc3RfaWQsIGFja19pZCwgYXR0ZW1wdF9pZCA9IChhbmNob3JfaWQoaXRlbSkgZm9yIGl0ZW0gaW4gKGxhdGVzdCwgYWNrLCBhdHRlbXB0KSkKICAgICAgICBhbmNob3JzID0ge2l0ZW0gZm9yIGl0ZW0gaW4gKGxhdGVzdF9pZCwgYWNrX2lkLCBhdHRlbXB0X2lkKSBpZiBpdGVtIGlzIG5vdCBOb25lfQogICAgICAgIGxhc3RfZXJyb3IgPSBhdHRlbXB0LmdldCgiZXJyb3IiKSBpZiBhdHRlbXB0IGlzIG5vdCBOb25lIGVsc2UgTm9uZQogICAgICAgIHNhZmVfZXJyb3IgPSBsYXN0X2Vycm9yIGlmIHR5cGUobGFzdF9lcnJvcikgaXMgc3RyIGFuZCBsYXN0X2Vycm9yIGluIGJhY2t1cF9jb2RlcyBlbHNlIE5vbmUKICAgICAgICB1c2FnZSA9IG9zLnN0YXR2ZnMoU1BPT0wpCiAgICAgICAgcmVzdWx0ID0geyJzY2hlbWEiOiBTQ0hFTUEsICJzb3VyY2Vfc2hhIjogU09VUkNFLCAib2siOiBUcnVlLAogICAgICAgICAgICAicmVhZF9vbmx5IjogVHJ1ZSwgImFjdGl2YXRpb25fcGVyZm9ybWVkIjogRmFsc2UsICJyZXRyeV9wZXJtaXR0ZWQiOiBGYWxzZSwKICAgICAgICAgICAgImhlbHBlcl9waW5fdmVyaWZpZWQiOiBUcnVlLCAiaG9zdF9pZGVudGl0eV92ZXJpZmllZCI6IFRydWUsCiAgICAgICAgICAgICJleGlzdGluZ19jYXB0dXJlX2xvY2tfc2hhcmVkIjogVHJ1ZSwgInNuYXBzaG90X25hbWVzX2VtaXR0ZWQiOiBGYWxzZSwKICAgICAgICAgICAgInByaXZhdGVfcGF5bG9hZF9vcl9jb3VudHNfZW1pdHRlZCI6IEZhbHNlLAogICAgICAgICAgICAibGltaXRzIjogeyJzbmFwc2hvdHMiOiBNQVhfU05BUFNIT1RTLCAiY2lwaGVydGV4dF9ieXRlcyI6IE1BWF9TUE9PTH0sCiAgICAgICAgICAgICJzcG9vbCI6IHN1bW1hcnksICJkaXNrX2ZyZWVfYnl0ZXMiOiB1c2FnZS5mX2JhdmFpbCAqIHVzYWdlLmZfZnJzaXplLAogICAgICAgICAgICAiYW5jaG9ycyI6IHsibWV0YWRhdGFfcHJlc2VudCI6IGxhdGVzdCBpcyBub3QgTm9uZSwgImV4cG9ydF9wcmVzZW50IjogYWNrIGlzIG5vdCBOb25lLAogICAgICAgICAgICAgICAgImF0dGVtcHRfcHJlc2VudCI6IGF0dGVtcHQgaXMgbm90IE5vbmUsICJkaXN0aW5jdF9zbmFwc2hvdF9yZWZlcmVuY2VzIjogbGVuKGFuY2hvcnMpLAogICAgICAgICAgICAgICAgImxhdGVzdF9hbmRfZXhwb3J0X3NhbWVfc25hcHNob3QiOiBsYXRlc3RfaWQgaXMgbm90IE5vbmUgYW5kIGxhdGVzdF9pZCA9PSBhY2tfaWQsCiAgICAgICAgICAgICAgICAicmVmZXJlbmNlZF9jaXBoZXJ0ZXh0c19wcmVzZW50IjogYm9vbChhbmNob3JzKSBhbmQgYWxsKGl0ZW0gKyAiLnRhci5hZ2UiIGluIGVudHJpZXMgZm9yIGl0ZW0gaW4gYW5jaG9ycyksCiAgICAgICAgICAgICAgICAibGFzdF9hdHRlbXB0X3N1Y2Nlc3MiOiBhdHRlbXB0LmdldCgic3VjY2VzcyIpIGlzIFRydWUgaWYgYXR0ZW1wdCBlbHNlIE5vbmUsCiAgICAgICAgICAgICAgICAibGFzdF9hdHRlbXB0X2Vycm9yIjogc2FmZV9lcnJvciwKICAgICAgICAgICAgICAgICJsYXN0X2F0dGVtcHRfZXJyb3JfcmVkYWN0ZWQiOiBsYXN0X2Vycm9yIGlzIG5vdCBOb25lIGFuZCBzYWZlX2Vycm9yIGlzIE5vbmV9LAogICAgICAgICAgICAibGF0ZXN0IjogbGF0ZXN0X29ic2VydmF0aW9uKHJlYWRlciwgbGF0ZXN0LCBjdXJyZW50KSwKICAgICAgICAgICAgImZyb250aWVyIjogZnJvbnRpZXIocmVhZGVyKSwgIm9ic2VydmVkX2F0IjogY3VycmVudC5pc29mb3JtYXQoKX0KICAgICAgICByZWFkZXIudW5jaGFuZ2VkKCkKICAgICAgICBuZWVkKHNpZ25hdHVyZShvcy5mc3RhdChsb2NrKSkgPT0gc2lnbmF0dXJlKGxvY2tfaW5mbyksICJDQVBUVVJFX0xPQ0tfQ0hBTkdFRCIpCiAgICAgICAgcmVzdWx0WyJzdGFibGVfb2JzZXJ2YXRpb24iXSA9IFRydWUKICAgICAgICByZXR1cm4gcmVzdWx0CiAgICBmaW5hbGx5OgogICAgICAgIG9zLmNsb3NlKGxvY2spCgoKZGVmIG1haW4oYXJndj1Ob25lKToKICAgIGFyZ3YgPSBzeXMuYXJndlsxOl0gaWYgYXJndiBpcyBOb25lIGVsc2UgYXJndgogICAgaWYgYXJndjoKICAgICAgICBwcmludChqc29uLmR1bXBzKHsic2NoZW1hIjogU0NIRU1BLCAib2siOiBGYWxzZSwgInJlYWRfb25seSI6IFRydWUsCiAgICAgICAgICAgICJhY3RpdmF0aW9uX3BlcmZvcm1lZCI6IEZhbHNlLCAicmV0cnlfcGVybWl0dGVkIjogRmFsc2UsCiAgICAgICAgICAgICJyZWFzb25fY29kZSI6ICJBUkdVTUVOVFNfUkVKRUNURUQifSwgc29ydF9rZXlzPVRydWUpKQogICAgICAgIHJldHVybiAyCiAgICBwcmV2aW91cyA9IHNpZ25hbC5zaWduYWwoc2lnbmFsLlNJR0FMUk0sIGxhbWJkYSAqXzogKF8gZm9yIF8gaW4gKCkpLnRocm93KERlYWRsaW5lKCkpKQogICAgc2lnbmFsLmFsYXJtKE1BWF9TRUNPTkRTKQogICAgdHJ5OgogICAgICAgIHJlc3VsdCA9IG9ic2VydmUoKQogICAgZXhjZXB0IChFeGNlcHRpb24sIERlYWRsaW5lKSBhcyBlcnJvcjoKICAgICAgICBjb2RlID0gc3RyKGVycm9yKSBpZiB0eXBlKGVycm9yKSBpcyBSZWplY3RlZCBhbmQgQ09ERS5mdWxsbWF0Y2goc3RyKGVycm9yKSkgZWxzZSAiUkVURU5USU9OX09CU0VSVkFUSU9OX1JFSkVDVEVEIgogICAgICAgIGlmIHR5cGUoZXJyb3IpIGlzIERlYWRsaW5lOgogICAgICAgICAgICBjb2RlID0gIk9CU0VSVkFUSU9OX0RFQURMSU5FIgogICAgICAgIHJlc3VsdCA9IHsic2NoZW1hIjogU0NIRU1BLCAic291cmNlX3NoYSI6IFNPVVJDRSwgIm9rIjogRmFsc2UsCiAgICAgICAgICAgICJyZWFkX29ubHkiOiBUcnVlLCAiYWN0aXZhdGlvbl9wZXJmb3JtZWQiOiBGYWxzZSwgInJldHJ5X3Blcm1pdHRlZCI6IEZhbHNlLAogICAgICAgICAgICAicmVhc29uX2NvZGUiOiBjb2RlLCAicHJpdmF0ZV9wYXlsb2FkX29yX2NvdW50c19lbWl0dGVkIjogRmFsc2V9CiAgICBmaW5hbGx5OgogICAgICAgIHNpZ25hbC5hbGFybSgwKQogICAgICAgIHNpZ25hbC5zaWduYWwoc2lnbmFsLlNJR0FMUk0sIHByZXZpb3VzKQogICAgcmF3ID0ganNvbi5kdW1wcyhyZXN1bHQsIHNvcnRfa2V5cz1UcnVlLCBhbGxvd19uYW49RmFsc2UpCiAgICBuZWVkKGxlbihyYXcpIDw9IE1BWF9SRVBPUlQsICJSRVBPUlRfU0laRV9MSU1JVCIpCiAgICBwcmludChyYXcpCiAgICByZXR1cm4gMCBpZiByZXN1bHRbIm9rIl0gZWxzZSAyCgoKaWYgX19uYW1lX18gPT0gIl9fbWFpbl9fIjoKICAgIHN5cy5kb250X3dyaXRlX2J5dGVjb2RlID0gVHJ1ZQogICAgcmFpc2UgU3lzdGVtRXhpdChtYWluKCkpCg=='
HOST_SOURCE_SHA256 = 'e02e31b196ccef9dc05269f91a7f46c027e6f50fc71819fc6fd0caee53aa2eaa'
MAX_BYTES = 3 * 1024**3
MAX_SNAPSHOTS = 20
MAX_METADATA = 128 * 1024
FAILED_FIELDS = frozenset({
    "schema", "source_sha", "supplement_package_sha256", "publication_sha256",
    "original_record_sha256", "purpose_attempt_sha256", "transfer_sha256",
    "attempt_id", "started_at_unix", "phase", "activation_requested",
    "activation_performed", "retry_permitted", "host_begin", "prepare",
    "capture-prior-backup", "reason_code", "prior_windows_task_resumed",
    "activation_outcome_unknown",
})


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def nonfinite(_):
        raise Blocked("NONFINITE_JSON_VALUE")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=nonfinite)
    except (ValueError, UnicodeError):
        raise Blocked("PRIVATE_JSON_READ_REJECTED") from None


def regular(path, maximum):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
         and not getattr(info, "st_file_attributes", 0) & 1024
         and 0 <= info.st_size <= maximum, "OWNER_FILE_METADATA_REJECTED")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def read(path, maximum=2 * 1024**2):
    before = regular(path, maximum)
    raw = path.read_bytes()
    need(len(raw) == before[2] and regular(path, maximum) == before,
         "OWNER_FILE_CHANGED_DURING_READ")
    return raw


def directory(path):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and stat.S_ISDIR(info.st_mode)
         and not getattr(info, "st_file_attributes", 0) & 1024,
         "OWNER_DIRECTORY_REJECTED")


def digest_file(path, expected_bytes):
    before = regular(path, MAX_BYTES)
    need(before[2] == expected_bytes, "OWNER_CIPHERTEXT_SIZE_CHANGED")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            total += len(block)
            need(total <= expected_bytes, "OWNER_CIPHERTEXT_SIZE_CHANGED")
            digest.update(block)
    need(total == expected_bytes and regular(path, MAX_BYTES) == before,
         "OWNER_CIPHERTEXT_CHANGED_DURING_READ")
    return digest.hexdigest()


def inspect_failure(raw):
    value = parse(raw)
    need(type(value) is dict and set(value) == FAILED_FIELDS,
         "STOPPED_CONTINUATION_SHAPE_REJECTED")
    need(value["schema"] == "amasi267_owner_continuation_v1"
         and value["source_sha"] == SOURCE
         and value["supplement_package_sha256"] == PACKAGE_SHA256
         and value["publication_sha256"] == PUBLICATION_SHA256
         and value["phase"] == "capture-prior-backup_requested"
         and value["reason_code"] == "NO_SWITCH_STARTED"
         and all(value[k] is False for k in (
             "activation_requested", "activation_performed", "retry_permitted",
             "prior_windows_task_resumed", "activation_outcome_unknown")),
         "STOPPED_CONTINUATION_FRONTIER_REJECTED")
    prepare, capture = value["prepare"], value["capture-prior-backup"]
    for record, stage in ((prepare, "prepare"), (capture, "capture-prior-backup")):
        need(type(record) is dict and record.get("schema") == "amasi-267-owner-stage-v1"
             and record.get("source_sha") == SOURCE and record.get("stage") == stage
             and record.get("activation_performed") is False
             and record.get("safe_to_resume_old_task") is True,
             "STOPPED_STAGE_REJECTED")
    need(prepare.get("ok") is True and prepare.get("reason_code") == "PREPARE_PASS"
         and type(prepare.get("profile_sha256")) is str
         and re.fullmatch(r"[0-9a-f]{64}", prepare["profile_sha256"])
         and capture.get("ok") is False and capture.get("reason_code") == "NO_SWITCH_STARTED"
         and capture.get("failure_reason_code") == "BACKUP_RETENTION_CAP_REACHED"
         and capture.get("partial_state_retained") is False,
         "STOPPED_RETENTION_FAILURE_REJECTED")
    need(type(value["started_at_unix"]) is int and value["started_at_unix"] > 0,
         "STOPPED_ATTEMPT_TIME_REJECTED")
    return {"record_sha256": sha(raw), "phase": value["phase"],
            "failure_reason_code": capture["failure_reason_code"],
            "prepare_profile_sha256": prepare["profile_sha256"],
            "started_at_unix": value["started_at_unix"],
            "activation_requested": False, "activation_performed": False}


def inventory_entries(path):
    directory(path)
    entries = list(path.iterdir())
    need(len(entries) <= 512, "OWNER_BACKUP_ENTRY_LIMIT")
    return {entry.name: regular(entry, MAX_BYTES) for entry in entries}


def inspect_windows(path):
    entries = inventory_entries(path)
    complete = [name for name in entries if name.endswith(".tar.age")]
    partial = [name for name in entries if ".partial-" in name and name not in complete]
    used = sum(value[2] for value in entries.values())
    count = len(complete) + len(partial)
    latest = {"present": "success.latest.json" in entries,
              "ciphertext_copy_verified": False,
              "application_restore_verified": False}
    if latest["present"]:
        result = parse(read(path / "success.latest.json", MAX_METADATA))
        identifier = result.get("snapshot_id") if type(result) is dict else None
        need(type(identifier) is str and re.fullmatch(r"cw-[A-Za-z0-9-]{8,100}", identifier),
             "OWNER_LATEST_SNAPSHOT_ID_REJECTED")
        metadata = parse(read(path / (identifier + ".json"), MAX_METADATA))
        length, expected = result.get("cipher_bytes"), result.get("cipher_sha256")
        need(result.get("success") is True and result.get("ciphertext_export_verified") is True
             and type(length) is int and 0 < length <= MAX_BYTES
             and type(expected) is str and re.fullmatch(r"[0-9a-f]{64}", expected)
             and type(metadata) is dict and metadata.get("snapshot_id") == identifier
             and metadata.get("cipher_bytes") == length and metadata.get("cipher_sha256") == expected,
             "OWNER_LATEST_COPY_METADATA_REJECTED")
        need(digest_file(path / (identifier + ".tar.age"), length) == expected,
             "OWNER_LATEST_CIPHERTEXT_HASH_REJECTED")
        latest.update(ciphertext_copy_verified=True, cipher_bytes=length,
                      expected_prior_source=metadata.get("source_sha") == OLD_SOURCE)
    need(inventory_entries(path) == entries, "OWNER_BACKUP_CHANGED_DURING_OBSERVATION")
    return {"complete_count": len(complete), "partial_count": len(partial),
            "counted_snapshots": count, "all_file_bytes": used,
            "snapshot_limit": MAX_SNAPSHOTS, "byte_limit": MAX_BYTES,
            "count_limit_reached": count >= MAX_SNAPSHOTS,
            "capacity_without_incoming_bytes": used + MAX_METADATA <= MAX_BYTES,
            "incoming_ciphertext_headroom_bytes": max(0, MAX_BYTES - used - MAX_METADATA),
            "disk_free_bytes": shutil.disk_usage(path).free,
            "latest_success": latest, "private_acl_check_performed": False,
            "stable_observation": True}


def run_host():
    need(re.fullmatch(r"[0-9a-f]{64}", HOST_SOURCE_SHA256) is not None,
         "HOST_OBSERVER_NOT_BOUND")
    try:
        source = base64.b64decode(HOST_SOURCE_B64, validate=True)
    except (ValueError, TypeError):
        raise Blocked("HOST_OBSERVER_NOT_BOUND") from None
    need(0 < len(source) <= 128 * 1024 and sha(source) == HOST_SOURCE_SHA256,
         "HOST_OBSERVER_HASH_REJECTED")
    ssh = shutil.which("ssh.exe")
    need(ssh is not None, "SSH_EXECUTABLE_MISSING")
    executable = Path(ssh).resolve(strict=True)
    info = executable.lstat()
    need(stat.S_ISREG(info.st_mode) and not executable.is_symlink()
         and not getattr(info, "st_file_attributes", 0) & 1024,
         "SSH_EXECUTABLE_REJECTED")
    command = [str(executable), "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
               "-o", "ServerAliveCountMax=3", "amasi-ovh", "sudo -n /usr/bin/python3 -I -B -"]
    process = subprocess.run(command, input=source, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=180, check=False)
    need(process.returncode in (0, 2) and 0 < len(process.stdout) <= 65536,
         "HOST_OBSERVATION_TRANSPORT_FAILED")
    result = parse(process.stdout)
    need(type(result) is dict and result.get("schema") == "amasi267_retention_observation_v1"
         and result.get("read_only") is True and result.get("activation_performed") is False
         and (process.returncode == 0) is (result.get("ok") is True),
         "HOST_OBSERVATION_RECEIPT_REJECTED")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-only", action="store_true", required=True)
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
              "read_only": True, "activation_performed": False,
              "retention_changed": False, "retry_permitted": False}
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        need(str(PARENT).replace("\\", "/").casefold() ==
             (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold(),
             "APPROVED_WINDOWS_OWNER_REQUIRED")
        directory(PARENT)
        raw = read(PARENT / ATTEMPT)
        result["stopped_attempt"] = inspect_failure(raw)
        print("AMASI267_BACKUP_CAPACITY_READING_ONLY", flush=True)
        print("AMASI267_WINDOWS_BACKUP_INVENTORY_RUNNING", flush=True)
        result["windows"] = inspect_windows(DESTINATION)
        print("AMASI267_HOST_BACKUP_INVENTORY_RUNNING", flush=True)
        result["host"] = run_host()
        need(read(PARENT / ATTEMPT) == raw, "STOPPED_ATTEMPT_CHANGED_DURING_OBSERVATION")
        result["stopped_continuation_record_untouched"] = True
        result["ok"] = result["host"]["ok"] is True
        result["observed_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    except Exception as error:
        code = str(error) if type(error) is Blocked else "BACKUP_CAPACITY_OBSERVATION_REVIEW_REQUIRED"
        result["reason_code"] = code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code) else "BACKUP_CAPACITY_OBSERVATION_REVIEW_REQUIRED"
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
