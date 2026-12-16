# -*- coding: utf-8 -*-
"""Проверка: сколько страниц реально уходит в драйвер при copies=2 (GDI-путь)."""
import glob
import os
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
job = PrintJob(name="copies2", pages=[0, 1], printer=PRINTER,
               paper_mm=(297.0, 420.0), orientation="landscape", copies=2)
with tempfile.TemporaryDirectory() as tmp:
    part = build_job_pdfs(SRC, job, tmp)[0][0]
    ok, msg = print_pdf_gdi(PRINTER, part, job, paper_mm=(420.0, 297.0),
                            doc_name="copies2")
print("print:", ok, msg)

deadline = time.time() + 30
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
    print("PS не появился")
    sys.exit(1)

data = open(ps, "rb").read()
n_pages = data.count(b"%%Page:")
n_copies = data.count(b"NumCopies")
import re
m = re.findall(rb"NumCopies\s+(\d+)", data)
print(f"PS: {os.path.basename(ps)}")
print(f"%%Page: {n_pages}, упоминаний NumCopies: {m}")
print("ОЖИДАНИЕ: либо 4 страницы (2 стр. × 2 копии), либо 2 стр. + NumCopies 2")
