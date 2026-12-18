# -*- coding: utf-8 -*-
"""Решающий тест: страница ТОЛЬКО с чёрным текстом через двухплоскостной
вывод. Если механизм работает — счётчики C/M/Y не должны измениться."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from app.jobs import PrintJob, build_job_pdfs
from app.gdi_print import print_pdf_gdi

PRINTER = "RICOH M C2000 PCL 6"

doc = pymupdf.open()
page = doc.new_page(width=595, height=842)  # A4
page.insert_text((72, 60), "K-MASK TEXT ONLY — цветных тонеров быть не должно",
                 fontsize=16, color=(0, 0, 0))
page.insert_text((72, 100), "ЧЁРНЫЙ ТЕКСТ — проверьте счётчики C/M/Y до и после",
                 fontsize=14, color=(0, 0, 0))
page.insert_text((72, 140), "BLACK TEXT 0123456789 абвгд", fontsize=24, color=(0, 0, 0))
for i in range(10):
    page.draw_line((72, 180 + i * 20), (500, 180 + i * 20),
                   color=(0, 0, 0), width=0.5 + i * 0.3)
page.draw_rect(pymupdf.Rect(72, 420, 300, 620), color=(0, 0, 0), width=1)
page.insert_text((90, 520), "Черный квадрат 5x5 см", fontsize=12)
page.draw_rect(pymupdf.Rect(320, 420, 380, 480), color=(0, 0, 0),
               fill=(0, 0, 0))
src = os.path.join(tempfile.mkdtemp(), "kmask_textonly.pdf")
doc.save(src)
doc.close()

job = PrintJob(name="K-mask text only", pages=[0], printer=PRINTER,
               paper_mm=(210.0, 297.0), orientation="portrait", color="color")
with tempfile.TemporaryDirectory() as tmp:
    part, pages_out, orient = build_job_pdfs(src, job, tmp)[0]
    ok, msg = print_pdf_gdi(PRINTER, part, job, paper_mm=(210.0, 297.0),
                            doc_name="K-mask TEXT ONLY", k_overlay=True)
print("print:", ok, msg)
sys.exit(0 if ok else 1)
