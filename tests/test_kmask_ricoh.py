# -*- coding: utf-8 -*-
"""Эксперимент: две плоскости (цвет + 1-бит маска чёрного) на Ricoh PCL6.
Чёрный текст/линии должны уйти только K-тонером, картинка — цветной."""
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
page.insert_text((72, 60), "K-MASK — две плоскости (цвет + чёрная маска)",
                 fontsize=16, color=(0, 0, 0))
page.insert_text((72, 100), "ЧЁРНЫЙ ТЕКСТ — должен печататься ТОЛЬКО чёрным тонером",
                 fontsize=14, color=(0, 0, 0))
page.insert_text((72, 140), "BLACK TEXT 0123456789", fontsize=24, color=(0, 0, 0))
for i in range(5):
    page.draw_line((72, 180 + i * 12), (400, 180 + i * 12),
                   color=(0, 0, 0), width=1 + i * 0.5)
img = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 256, 128))
for y in range(128):
    for x in range(256):
        img.set_pixel(x, y, (x % 256, y * 2 % 256, (x + y) % 256))
page.insert_image(pymupdf.Rect(72, 280, 500, 494), pixmap=img)
page.insert_text((72, 530), "Цветное изображение выше — должно остаться цветным",
                 fontsize=12, color=(0, 0, 0))
src = os.path.join(tempfile.mkdtemp(), "mixed_kmask.pdf")
doc.save(src)
doc.close()

job = PrintJob(name="K-mask test", pages=[0], printer=PRINTER,
               paper_mm=(210.0, 297.0), orientation="portrait", color="color")
with tempfile.TemporaryDirectory() as tmp:
    part, pages_out, orient = build_job_pdfs(src, job, tmp)[0]
    ok, msg = print_pdf_gdi(PRINTER, part, job, paper_mm=(210.0, 297.0),
                            doc_name="K-mask two-plane test", k_overlay=True)
print("print:", ok, msg)
sys.exit(0 if ok else 1)
