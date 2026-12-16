# -*- coding: utf-8 -*-
"""Сквозная проверка: путь SumatraPDF с copies=2 → в драйвере 2 копии."""
import glob
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.jobs import PrintJob, build_job_pdfs
from app.printers import print_job, find_sumatra

PRINTER = "PDFCreator"
SPOOL = os.path.expandvars(r"%LOCALAPPDATA%\Temp\PDFCreator\spool\*.PS")
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "test_mixed.pdf")

sumatra = find_sumatra(None)
assert sumatra, "SumatraPDF не найден"

before = set(glob.glob(SPOOL))
job = PrintJob(name="sumatra_copies2", pages=[0, 1], printer=PRINTER,
               paper_mm=(210.0, 297.0), orientation="auto", copies=2)
with tempfile.TemporaryDirectory() as tmp:
    part, pages_out, orient = build_job_pdfs(SRC, job, tmp)[0]
    ok, msg = print_job(sumatra, part, job, orient)
print("print:", ok, msg)

deadline = time.time() + 40
ps = None
while time.time() < deadline:
    new = sorted(set(glob.glob(SPOOL)) - before)
    if new:
        p = new[-1]
        try:
            s1 = os.path.getsize(p)
            with open(p, "rb"):
                pass
            time.sleep(1.0)
            if s1 == os.path.getsize(p) and s1 > 0:
                ps = p
                break
        except OSError:
            pass
    time.sleep(0.5)

if not ps:
    print("ОШИБКА: PS не появился (печать не дошла до драйвера)")
    sys.exit(1)

data = open(ps, "rb").read()
import re
n_pages = data.count(b"%%Page:")
copies = re.findall(rb"NumCopies\s+(\d+)", data)
print(f"PS: {os.path.basename(ps)}")
print(f"%%Page: {n_pages}, NumCopies: {copies}")
ok = n_pages >= 4 or (copies and int(copies[0]) == 2)
print("ОЖИДАНИЕ: 4 страницы (2 стр. x 2 копии) или NumCopies=2 →",
      "OK" if ok else "ПРОВАЛ — копия одна")
sys.exit(0 if ok else 1)
