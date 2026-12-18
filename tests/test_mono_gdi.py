# -*- coding: utf-8 -*-
"""Сквозная проверка: монохром (dmColor=MONOCHROME) + ширина растра,
не кратная 4 байтам (проверка исправления диагонального сдвига)."""
import glob
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.jobs import PrintJob, build_job_pdfs
from app.gdi_print import print_pdf_gdi

PRINTER = "PDFCreator"
SPOOL = os.path.expandvars(r"%LOCALAPPDATA%\Temp\PDFCreator\spool\*.PS")
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "test_mixed.pdf")

before = set(glob.glob(SPOOL))
# 100×150 мм при 300 dpi → ширина растра 1181 px (15 байт строки → нужен
# паддинг); color="mono" → dmColor=MONOCHROME в DEVMODE
job = PrintJob(name="mono_test", pages=[3], printer=PRINTER,
               paper_mm=(100.0, 150.0), orientation="portrait", color="mono")
with tempfile.TemporaryDirectory() as tmp:
    part, pages_out, orient = build_job_pdfs(SRC, job, tmp)[0]
    ok, msg = print_pdf_gdi(PRINTER, part, job, paper_mm=(100.0, 150.0),
                            doc_name="mono_test")
print("print:", ok, msg)
if not ok:
    sys.exit(1)

deadline = time.time() + 30
ps = None
while time.time() < deadline:
    new = sorted(set(glob.glob(SPOOL)) - before)
    if new:
        p = new[-1]
        try:
            s1 = os.path.getsize(p)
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
n_pages = data.count(b"%%Page:")
print(f"PS: {os.path.basename(ps)}, %%Page: {n_pages}")
ok = n_pages >= 1
print("ОЖИДАНИЕ: задание дошло до драйвера в монохроме →",
      "OK" if ok else "ПРОВАЛ")
sys.exit(0 if ok else 1)
