# -*- coding: utf-8 -*-
"""Сквозная проверка векторной печати: текст и линии уходят в драйвер
как векторные объекты (в PS-спуле ищем текстовые операторы)."""
import glob
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from app.jobs import PrintJob, build_job_pdfs
from app.vector_print import print_pdf_vector

PRINTER = sys.argv[1] if len(sys.argv) > 1 else "PDFCreator"
SPOOL = os.path.expandvars(r"%LOCALAPPDATA%\Temp\PDFCreator\spool\*.PS")

doc = pymupdf.open()
page = doc.new_page(width=595, height=842)  # A4
page.insert_font(fontname="GOST", fontfile=r"C:\Windows\Fonts\arial.ttf")
page.insert_text((72, 100), "Vector print test ЧЁРНЫЙ ТЕКСТ 0123456789",
                 fontname="GOST", fontsize=18, color=(0, 0, 0))
for i in range(5):
    page.draw_line((72, 150 + i * 15), (450, 150 + i * 15),
                   color=(0, 0, 0), width=1 + i * 0.5)
page.draw_rect(pymupdf.Rect(72, 260, 220, 310), color=(0, 0, 0), width=1.5)
page.draw_line((72, 330), (450, 330), color=(0.8, 0, 0), width=2)
img = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 128, 64))
for y in range(64):
    for x in range(128):
        img.set_pixel(x, y, (x * 2 % 256, y * 4 % 256, (x + y) % 256))
page.insert_image(pymupdf.Rect(72, 380, 400, 550), pixmap=img)
src = os.path.join(tempfile.mkdtemp(), "vector_test.pdf")
doc.save(src)
doc.close()

before = set(glob.glob(SPOOL))
job = PrintJob(name="vector_test", pages=[0], printer=PRINTER,
               paper_mm=(210.0, 297.0), orientation="portrait", color="color",
               vector_print=True)
with tempfile.TemporaryDirectory() as tmp:
    part, pages_out, orient = build_job_pdfs(src, job, tmp)[0]
    ok, msg = print_pdf_vector(PRINTER, part, job, paper_mm=(210.0, 297.0),
                               doc_name="vector_test")
print("print:", ok, msg)
if not ok:
    sys.exit(1)

if PRINTER != "PDFCreator":
    sys.exit(0)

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
    print("ОШИБКА: PS не появился")
    sys.exit(1)

data = open(ps, "rb").read()
# в PS от PS-драйвера текст идёт текстовыми операторами, вектор — lineto,
# растр — image/ imagemask
has_text = b"Tj" in data or b"TJ" in data or b"show" in data
has_lineto = b"lineto" in data
has_image = b"image" in data
print(f"PS: {os.path.basename(ps)} ({len(data)} байт)")
print(f"текстовые операторы: {has_text}, lineto: {has_lineto}, "
      f"image: {has_image}")
ok = has_text and has_lineto and has_image
print("ОЖИДАНИЕ: текст + вектор + растр в одном задании →",
      "OK" if ok else "ПРОВАЛ")
sys.exit(0 if ok else 1)
