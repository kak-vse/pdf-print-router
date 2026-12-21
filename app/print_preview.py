# -*- coding: utf-8 -*-
"""Привью печати: отдельное окно, показывающее лист так, как он фактически
уйдёт в драйвер принтера.

Векторный путь рисуется в EMF тем же кодом, что и при печати, и
проигрывается в растр окна (шрифты остаются загруженными, поэтому
проигрывание совпадает с печатью). Страницы, которые при печати уходят
в растр (зеркальный текст, повёрнутые изображения и т.п.), показываются
рендером PyMuPDF — ровно так они и напечатаются. Для невекторных заданий
(растровая GDI-печать) превью — тот же рендер PyMuPDF.
"""
import ctypes
import ctypes.wintypes as wt
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap, QGuiApplication
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton,
                               QLabel, QScrollArea, QSpinBox, QSizePolicy)

import numpy as np
import pymupdf

from .i18n import tr
from .jobs import build_job_pdfs
from .vector_print import (_FontCache, _setup_printer_dc, draw_page_emf,
                           _gdi32, _winspool)

_user32 = ctypes.WinDLL("user32")

# 64-битные хендлы: без restype=c_void_p ctypes усекает HDC/HBITMAP/HENHMETAFILE
# до int32, и проигрывание EMF молча даёт белый лист. Общие GDI-сигнатуры уже
# выставлены в vector_print (тот же кэшированный экземпляр gdi32), здесь —
# специфичные для превью.
_vp = ctypes.c_void_p
_gdi32.CreateCompatibleDC.restype = _vp
_gdi32.CreateCompatibleDC.argtypes = [_vp]
_gdi32.CreateCompatibleBitmap.restype = _vp
_gdi32.CreateCompatibleBitmap.argtypes = [_vp, ctypes.c_int, ctypes.c_int]
_gdi32.GetDIBits.argtypes = [_vp, _vp, ctypes.c_uint, ctypes.c_uint,
                             _vp, _vp, ctypes.c_uint]
_user32.GetDC.restype = _vp
_user32.GetDC.argtypes = [_vp]
_user32.ReleaseDC.argtypes = [_vp, _vp]
_user32.FillRect.argtypes = [_vp, _vp, _vp]

_WHITE_BRUSH = 0  # GetStockObject(WHITE_BRUSH)

ZOOM_STEPS = [0.25, 0.33, 0.5, 0.67, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0]
MAX_DIM_PX = 6000  # ограничение растра превью


class _RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                ("right", wt.LONG), ("bottom", wt.LONG)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG),
                ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def _emf_to_qimage(henf, w_mm, h_mm, zoom, dpi):
    """Проигрывает EMF в белый битмап и возвращает QImage."""
    w = min(MAX_DIM_PX, max(1, int(round(w_mm / 25.4 * dpi * zoom))))
    h = min(MAX_DIM_PX, max(1, int(round(h_mm / 25.4 * dpi * zoom))))
    hdc_scr = _user32.GetDC(0)
    try:
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_scr)
        hbm = _gdi32.CreateCompatibleBitmap(hdc_scr, w, h)
        try:
            _gdi32.SelectObject(hdc_mem, hbm)
            rc = _RECT(0, 0, w, h)
            _user32.FillRect(hdc_mem, ctypes.byref(rc),
                             _gdi32.GetStockObject(_WHITE_BRUSH))
            _gdi32.PlayEnhMetaFile(hdc_mem, henf, ctypes.byref(rc))
            bih = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER),
                                    w, -h, 1, 24, 0, 0, 0, 0, 0, 0)
            row = (w * 3 + 3) & ~3
            buf = ctypes.create_string_buffer(row * h)
            _gdi32.GetDIBits(hdc_mem, hbm, 0, h, buf,
                             ctypes.byref(bih), 0)
            img = np.frombuffer(buf.raw, dtype=np.uint8)
            img = img.reshape(h, row)[:, :w * 3].reshape(h, w, 3)
            rgb = np.ascontiguousarray(img[:, :, ::-1])
            qimg = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888)
            return qimg.copy()
        finally:
            _gdi32.DeleteObject(hbm)
            _gdi32.DeleteDC(hdc_mem)
    finally:
        _user32.ReleaseDC(0, hdc_scr)


def _page_to_qimage(page, w_mm, h_mm, zoom, dpi):
    """Растровый рендер страницы PyMuPDF (как при растровой печати)."""
    pix_dpi = min(300.0, dpi * zoom)
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(pix_dpi / 72.0, pix_dpi / 72.0), alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8)
    img = np.ascontiguousarray(img.reshape(pix.height, pix.width, 3))
    qimg = QImage(img.data, pix.width, pix.height, pix.width * 3,
                  QImage.Format_RGB888)
    return qimg.copy()


class _PageLabel(QLabel):
    """Холст страницы: Ctrl+колесо — масштаб."""

    def __init__(self, dialog):
        super().__init__()
        self._dialog = dialog
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setStyleSheet("background: #808080;")

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self._dialog.zoom_step(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            event.ignore()


class PrintPreviewDialog(QDialog):
    """Отдельное окно привью печати одного задания."""

    def __init__(self, parent, doc_path, job):
        super().__init__(parent)
        self.setWindowTitle(tr("Привью печати — {name}").format(name=job.name))
        self.resize(1000, 750)
        self._job = job
        self._tmpdir = tempfile.mkdtemp(prefix="pdfprint_preview_")
        self._pages = []      # (kind, data, paper_mm) kind: "emf" | "raster"
        self._docs = []       # открытые pymupdf-документы (живут до закрытия)
        self._fonts = []      # _FontCache — шрифты живут до закрытия
        self._emfs = []       # дескрипторы EMF
        self._zoom_idx = ZOOM_STEPS.index(1.0)
        self._page_idx = 0
        self._dpi = QGuiApplication.primaryScreen().logicalDotsPerInch()

        self._build(doc_path, job)
        self._build_ui()
        self._show_page()

    # ---------- подготовка страниц ----------

    def _build(self, doc_path, job):
        job_devmode = (getattr(job, "devmode", None)
                       if getattr(job, "devmode_printer", "") == job.printer
                       else None)
        parts = build_job_pdfs(doc_path, job, self._tmpdir, "preview")
        for part_path, pages_out, orient in parts:
            sw, sh = job.paper_mm
            paper_mm = ((max(sw, sh), min(sw, sh)) if orient == "landscape"
                        else (min(sw, sh), max(sw, sh)))
            doc = pymupdf.open(part_path)
            self._docs.append(doc)
            if getattr(job, "vector_print", False):
                hdc, page_w, page_h, h_printer = _setup_printer_dc(
                    job.printer, paper_mm, job, job_devmode)
                if not hdc:
                    # драйвер отклонил настройки — показываем растр
                    for page in doc:
                        self._pages.append(("raster", page, paper_mm,
                                            tr("драйвер отклонил настройки")))
                    continue
                fonts = _FontCache(doc, self._tmpdir)
                self._fonts.append(fonts)
                for page in doc:
                    fonts.register_page_fonts(page)
                    henf, err = draw_page_emf(hdc, doc, page, page_w, page_h,
                                              paper_mm, fonts)
                    if henf:
                        self._emfs.append(henf)
                        self._pages.append(("emf", henf, paper_mm, None))
                    else:
                        self._pages.append(("raster", page, paper_mm, err))
                _gdi32.DeleteDC(hdc)
                _winspool.ClosePrinter(h_printer)
            else:
                for page in doc:
                    self._pages.append(("raster", page, paper_mm, None))

    # ---------- интерфейс ----------

    def _build_ui(self):
        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        self._btn_prev = QPushButton("◀")
        self._btn_next = QPushButton("▶")
        self._page_spin = QSpinBox()
        self._page_spin.setRange(1, max(1, len(self._pages)))
        self._page_label = QLabel()
        self._btn_zoom_out = QPushButton("−")
        self._zoom_label = QLabel("100%")
        self._btn_zoom_in = QPushButton("+")
        self._btn_fit = QPushButton(tr("По ширине"))
        self._btn_100 = QPushButton("100%")
        self._mode_label = QLabel()
        for w in (self._btn_prev, self._page_spin, self._page_label,
                  self._btn_next):
            bar.addWidget(w)
        bar.addSpacing(16)
        for w in (self._btn_zoom_out, self._zoom_label, self._btn_zoom_in,
                  self._btn_fit, self._btn_100):
            bar.addWidget(w)
        bar.addSpacing(16)
        bar.addWidget(self._mode_label, 1)
        root.addLayout(bar)

        self._canvas = _PageLabel(self)
        self._scroll = QScrollArea()
        self._scroll.setWidget(self._canvas)
        self._scroll.setWidgetResizable(True)
        root.addWidget(self._scroll, 1)

        self._btn_prev.clicked.connect(lambda: self._page_spin.stepDown())
        self._btn_next.clicked.connect(lambda: self._page_spin.stepUp())
        self._page_spin.valueChanged.connect(self._on_page)
        self._btn_zoom_in.clicked.connect(lambda: self.zoom_step(1))
        self._btn_zoom_out.clicked.connect(lambda: self.zoom_step(-1))
        self._btn_100.clicked.connect(self.zoom_100)
        self._btn_fit.clicked.connect(self.zoom_fit)

    # ---------- показ ----------

    def _show_page(self):
        if not self._pages:
            self._canvas.setText(tr("Нет страниц для привью"))
            return
        kind, data, paper_mm, note = self._pages[self._page_idx]
        zoom = ZOOM_STEPS[self._zoom_idx]
        self._zoom_label.setText(f"{int(round(zoom * 100))}%")
        self._page_spin.blockSignals(True)
        self._page_spin.setValue(self._page_idx + 1)
        self._page_spin.blockSignals(False)
        self._page_label.setText(tr("из {n}").format(n=len(self._pages)))
        if kind == "emf":
            qimg = _emf_to_qimage(data, paper_mm[0], paper_mm[1],
                                  zoom, self._dpi)
            self._mode_label.setText(tr("векторная печать"))
        else:
            qimg = _page_to_qimage(data, paper_mm[0], paper_mm[1],
                                   zoom, self._dpi)
            self._mode_label.setText(
                tr("растровая печать{why}").format(
                    why=f" ({note})" if note else ""))
        self._canvas.setPixmap(QPixmap.fromImage(qimg))
        self._canvas.resize(qimg.size())

    def _on_page(self, value):
        self._page_idx = max(0, min(len(self._pages) - 1, value - 1))
        self._show_page()

    # ---------- масштаб ----------

    def zoom_step(self, delta):
        self._zoom_idx = max(0, min(len(ZOOM_STEPS) - 1,
                                    self._zoom_idx + delta))
        self._show_page()

    def zoom_100(self):
        self._zoom_idx = ZOOM_STEPS.index(1.0)
        self._show_page()

    def zoom_fit(self):
        if not self._pages:
            return
        kind, data, paper_mm, note = self._pages[self._page_idx]
        base_w = paper_mm[0] / 25.4 * self._dpi
        avail = max(100, self._scroll.viewport().width() - 24)
        target = avail / base_w
        best = 0
        for i, z in enumerate(ZOOM_STEPS):
            if z <= target:
                best = i
        self._zoom_idx = best
        self._show_page()

    # ---------- очистка ----------

    def closeEvent(self, event):
        for henf in self._emfs:
            _gdi32.DeleteEnhMetaFile(henf)
        self._emfs.clear()
        for fonts in self._fonts:
            fonts.cleanup()
        self._fonts.clear()
        for doc in self._docs:
            doc.close()
        self._docs.clear()
        super().closeEvent(event)
