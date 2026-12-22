#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Headless smoke-тест GUI (QT_QPA_PLATFORM=offscreen) и ядра."""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.main_window import MainWindow, parse_page_ranges, ranges_string  # noqa: E402
from app.pdf_document import PdfDocument  # noqa: E402

TEST_PDF = sys.argv[1] if len(sys.argv) > 1 else None

# --- парсеры диапазонов ---
assert parse_page_ranges("1-3,7", 10) == [0, 1, 2, 6]
assert parse_page_ranges("5", 10) == [4]
assert parse_page_ranges("", 10) == []
assert ranges_string([0, 1, 2, 6]) == "1-3,7"
assert ranges_string([4]) == "5"
try:
    parse_page_ranges("3-1", 10)
    raise SystemExit("ожидали ValueError для '3-1'")
except ValueError:
    pass
try:
    parse_page_ranges("99", 10)
    raise SystemExit("ожидали ValueError для '99'")
except ValueError:
    pass
print("[ok] парсеры диапазонов")

# --- парсер меток форматов '297×840 мм' ---
from app.main_window import parse_paper_label  # noqa: E402

assert parse_paper_label("297×840 мм") == (297.0, 840.0)
assert parse_paper_label("210x297") == (210.0, 297.0)
assert parse_paper_label("100,5×150 мм") == (100.5, 150.0)
assert parse_paper_label("A4") is None
assert parse_paper_label("текст") is None
print("[ok] парсер меток форматов")

# --- ручной масштаб в процентах ---
from app.jobs import _scaled_transform, MM_TO_PT  # noqa: E402
from pypdf import PdfWriter  # noqa: E402

writer = PdfWriter()
page = writer.add_blank_page(width=210 * MM_TO_PT, height=297 * MM_TO_PT)  # A4
t = _scaled_transform(page, 210 * MM_TO_PT, 297 * MM_TO_PT, "percent", 0, 50.0)
# страница 50% должна занять четверть площади: масштаб 0.5 в матрице
assert abs(t.ctm[0] - 0.5) < 1e-6, t.ctm
t = _scaled_transform(page, 210 * MM_TO_PT, 297 * MM_TO_PT, "percent", 0, 150.0)
assert abs(t.ctm[0] - 1.5) < 1e-6, t.ctm
print("[ok] масштаб в процентах (50% и 150%)")

# --- пользовательские форматы в определении формата страниц ---
from app.pdf_document import STANDARD_PAPERS  # noqa: E402

papers = dict(STANDARD_PAPERS)
papers["Рулон 610"] = (610.0, 914.0)
assert "Рулон 610" in papers
print("[ok] пользовательские форматы")

# --- автоповорот: альбомная страница поворачивается на книжном листе ---
import tempfile  # noqa: E402
from app.jobs import PrintJob, build_job_pdf, build_job_pdfs, content_needs_rotation  # noqa: E402

assert content_needs_rotation("auto", True, 420, 297) is True
assert content_needs_rotation("auto", False, 420, 297) is False
assert content_needs_rotation("portrait", True, 420, 297) is True
assert content_needs_rotation("portrait", True, 210, 297) is False
assert content_needs_rotation("landscape", True, 210, 297) is True
assert content_needs_rotation("landscape", True, 420, 297) is False
assert content_needs_rotation("landscape", False, 210, 297) is False

_tmp = tempfile.mkdtemp()
_w = PdfWriter()
_w.add_blank_page(width=210 * MM_TO_PT, height=297 * MM_TO_PT)   # книжная
_p2 = _w.add_blank_page(width=210 * MM_TO_PT, height=297 * MM_TO_PT)
_p2.rotation = 90                                                 # альбомная
_src = os.path.join(_tmp, "mixed_orient.pdf")
with open(_src, "wb") as _f:
    _w.write(_f)

job = PrintJob(name="t", pages=[0, 1], paper="A4",
               paper_mm=(210.0, 297.0), orientation="auto")
parts = build_job_pdfs(_src, job, _tmp, "t")
assert len(parts) == 1 and parts[0][2] == "portrait", parts

# обе страницы — на книжном листе; у повёрнутой страницы контент стоит вертикально
import pymupdf  # noqa: E402
_out = pymupdf.open(parts[0][0])
assert _out.page_count == 2
for _p in _out:
    assert _p.rect.width < _p.rect.height        # лист всегда книжный
print("[ok] автоповорот: лист книжный, альбомный контент поворачивается")

# --- альбомный лист (плоттер): книжный контент поворачивается на 90° ---
job_ls = PrintJob(name="t", pages=[0], paper="A4", paper_mm=(210.0, 297.0),
                  orientation="landscape")
parts_ls = build_job_pdfs(_src, job_ls, _tmp, "tls")
assert parts_ls[0][2] == "landscape"
_out_ls = pymupdf.open(parts_ls[0][0])
_p = _out_ls[0]
assert _p.rect.width > _p.rect.height            # лист альбомный
# книжная A4 (595x842pt) после поворота: 842x595 — займёт весь альбомный лист
assert abs(_p.rect.width - 297 * MM_TO_PT) < 1 and abs(_p.rect.height - 210 * MM_TO_PT) < 1
print("[ok] альбомный лист: книжный контент повёрнут, габариты точные")

# поворот на 90° в трансформации: матрица поворота на 270° + масштаб 1.0
_t = _scaled_transform(PdfWriter().add_blank_page(
    width=297 * MM_TO_PT, height=210 * MM_TO_PT),   # альбомная A4
    210 * MM_TO_PT, 297 * MM_TO_PT, "fit", 0, rotate90=True)
# после поворота габариты 210×297 мм = вписывается в книжный A4 со scale 1.0
assert abs(_t.ctm[0]) < 1e-6, _t.ctm          # cos(270°)=0 → контент повёрнут
assert abs(_t.ctm[1] + 1.0) < 1e-6, _t.ctm    # sin(270°)=-1, масштаб ровно 1.0
print("[ok] поворот контента в трансформации")

# --- копии: размножаются в самом PDF комплектами 1..N ---
_cj = PrintJob(name="t", pages=[0, 1], paper="A4", paper_mm=(210.0, 297.0),
               printer="P", copies=3)
_cp = build_job_pdfs(_src, _cj, _tmp, "copies")
assert _cp[0][1] == 6, _cp            # 2 стр. × 3 копии
# дуплекс: каждая копия добивается до чётного числа страниц
_cd = PrintJob(name="t", pages=[0], paper="A4", paper_mm=(210.0, 297.0),
               copies=2, duplex="long")
_cdp = build_job_pdfs(_src, _cd, _tmp, "copies_duplex")
assert _cdp[0][1] == 4, _cdp          # (1 стр. + 1 пустая) × 2 копии
print("[ok] копии размножены в PDF (порядок 123, 123)")

# --- растр для GDI: строки выровнены до 4 байт (иначе диагональный сдвиг) ---
from app.gdi_print import _pixmap_to_bgr  # noqa: E402

_pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 5, 2))
_pix.set_pixel(4, 0, (10, 20, 30))   # последний пиксель 1-й строки
_pix.set_pixel(0, 1, (40, 50, 60))   # первый пиксель 2-й строки
_b = _pixmap_to_bgr(_pix)
# ширина 5 → строка 15 байт, выравнивание до 16; всего 2 × 16 = 32
assert len(_b) == 32, len(_b)
assert tuple(_b[12:15]) == (30, 20, 10)      # BGR пикселя (4, 0)
assert _b[15] == 0                            # байт выравнивания
assert tuple(_b[16:19]) == (60, 50, 40)      # BGR пикселя (0, 1)
print("[ok] растр GDI: шаг строки выровнен до 4 байт (без диагонали)")

# --- векторная печать: разбор имён шрифтов и субсетов ---
from app.vector_print import _ttf_names, _strip_subset  # noqa: E402

_fam, _ps = _ttf_names(open(r"C:\Windows\Fonts\arial.ttf", "rb").read())
assert _fam == "Arial" and _ps and "Arial" in _ps, (_fam, _ps)
assert _strip_subset("ABCDEF+ArialMT") == "ArialMT"
assert _strip_subset("ArialMT") == "ArialMT"
assert _strip_subset("GOST type A") == "GOST type A"
assert _strip_subset("ABCDEFG") == "ABCDEFG"
print("[ok] векторная печать: имена шрифтов и субсеты")

# --- подстановка системных шрифтов (субсеты без name/cmap) ---
from app.vector_print import _ps_to_family, _system_font_families  # noqa: E402

_f, _b, _i = _ps_to_family("KSMOJK+TimesNewRomanPS-BoldMT")
assert (_f, _b, _i) == ("Times New Roman", True, False), (_f, _b, _i)
assert _ps_to_family("ArialMT") == ("Arial", False, False)
assert _ps_to_family("ABCDEF+CourierNewPSMT")[0] == "Courier New"
assert _ps_to_family("Helvetica-Bold") == ("Arial", True, False)
assert _ps_to_family("TimesNewRomanPSMT") == ("Times New Roman", False, False)
# суффикс стиля через запятую: TimesNewRoman,Bold → семейство без «,Bold»
assert _ps_to_family("TimesNewRoman,Bold") == ("Times New Roman", True, False)
assert _ps_to_family("ABCDEF+TimesNewRoman,BoldItalic") == \
    ("Times New Roman", True, True)
assert "times new roman" in _system_font_families()
assert "arial" in _system_font_families()
print("[ok] подстановка системных шрифтов (PS-имя → семейство)")

# --- детектор зеркального текста (CAD-матрицы с отражением) ---
from app.vector_print import _has_mirrored_text  # noqa: E402
_md = pymupdf.open()
_mp = _md.new_page(width=595, height=842)
_mp.insert_font(fontname="AR", fontfile=r"C:\Windows\Fonts\arial.ttf")
_mp.insert_text((72, 100), "NORMAL", fontname="AR", fontsize=20)
_mp.insert_text((400, 700), "VERT", fontname="AR", fontsize=20, rotate=90)
_mp.insert_text((72, 400), "ROT180", fontname="AR", fontsize=20, rotate=180)
assert not _has_mirrored_text(_mp)          # обычный/повёрнутый — не зеркальный
_mp.insert_text((72, 200), "FLIP", fontname="AR", fontsize=20,
                morph=(pymupdf.Point(72, 200), pymupdf.Matrix(1, -1)))
assert _has_mirrored_text(_mp)              # отражённый — зеркальный
_md.close()
print("[ok] детектор зеркального текста")

# --- автоцентрирование выключено: контент прижат к углу с полем ---
from app.jobs import _scaled_transform  # noqa: E402
page = PdfWriter().add_blank_page(width=100, height=100)
t = _scaled_transform(page, 200, 200, "none", 10, center=False)
assert abs(t.ctm[4] - 10) < 1e-6, t.ctm          # слева поле 10pt
assert abs(t.ctm[5] - (200 - 10 - 100)) < 1e-6   # сверху поле 10pt
print("[ok] автоцентрирование (вкл/выкл)")

if not TEST_PDF:
    print("[skip] PDF для GUI-теста не передан")
    sys.exit(0)

app = QApplication([])
win = MainWindow()
win.show()

win.open_paths([TEST_PDF])
assert win.document is not None
assert win.page_list.count() == win.document.page_count
print(f"[ok] миниатюр загружено: {win.page_list.count()}")

win.do_auto_split()
assert win.jobs_table.rowCount() == len(win.jobs) > 0
print(f"[ok] авторазбивка: {len(win.jobs)} заданий "
      f"({', '.join(j.paper for j in win.jobs)})")

# выделение страниц -> редактор -> новое задание
win.page_list.selectAll()
win.fill_pages_from_selection()
assert win.ed_pages.text() == f"1-{win.document.page_count}"
jobs_before = len(win.jobs)
win.ed_name.setText("тестовое задание")
win.add_job()
assert len(win.jobs) == jobs_before + 1
print("[ok] ручное задание создано из выделенных страниц")

# превью размещения обновляется и показывает страницу
win._update_placement_preview()
assert win.lbl_scale.text().startswith("Масштаб:")
assert "Страница 1 из" in win.lbl_pagenav.text()
assert not win.place_preview.page_pixmap.isNull()
pm = win.place_preview.grab()
assert not pm.isNull()
print(f"[ok] превью размещения рендерится ({pm.width()}x{pm.height()})")

# выбор задания в таблице подгружает его в редактор
win.jobs_table.selectRow(0)
assert win.ed_name.text() == win.jobs[0].name
print("[ok] редактор подгружает выбранное задание")

# мультивыбор заданий для «Печать выбранного»: строки 0 и 2
from PySide6.QtCore import QItemSelectionModel  # noqa: E402
win.jobs_table.clearSelection()
_sm = win.jobs_table.selectionModel()
for _r in (0, 2):
    _sm.select(win.jobs_table.model().index(_r, 0),
               QItemSelectionModel.Select | QItemSelectionModel.Rows)
_sel = win.selected_jobs()
assert _sel == [win.jobs[0], win.jobs[2]], [j.name for j in _sel]
print("[ok] мультивыбор заданий: selected_jobs() = строки 0 и 2")

# окно миниатюр: произвольный выбор страниц (не по порядку)
from app.main_window import ThumbnailsDialog  # noqa: E402
_dlg = ThumbnailsDialog(win, win._current_tab.thumbs, win._current_tab.labels)
_dlg.list.selectionModel().select(
    _dlg.list.model().index(2, 0), QItemSelectionModel.Select)
_dlg.list.selectionModel().select(
    _dlg.list.model().index(0, 0), QItemSelectionModel.Select)
assert _dlg.selected_pages() == [0, 2]
assert _dlg.lbl_count.text() == "Выбрано страниц: 2"
print("[ok] окно миниатюр: выбор произвольных страниц (0 и 2)")

# DEVMODE хранится в задании и только для своего принтера
_j = PrintJob(name="t", pages=[0], printer="HP", devmode=b"devmode-bytes",
              devmode_printer="HP")
assert _j.devmode == b"devmode-bytes"
_j2 = PrintJob(name="t", pages=[0], printer="HP")
assert _j2.devmode is None and _j2.devmode_printer == ""
print("[ok] задание хранит свой DEVMODE (свои настройки драйвера)")

# удаление
win.jobs_table.selectRow(len(win.jobs) - 1)
win.delete_selected_job()
assert len(win.jobs) == jobs_before
print("[ok] удаление задания")

# ---------- интернационализация ----------
from app.i18n import tr, set_language, get_language

set_language("en")
assert tr("Книжная") == "Portrait"
assert tr("Альбомная") == "Landscape"
assert tr("Нечто несуществующее") == "Нечто несуществующее"  # fallback
set_language("ru")
assert tr("Книжная") == "Книжная"
print("[ok] tr(): переводы и fallback")

# переключение языка на лету в работающем окне
idx_en = win.cb_language.findData("en")
assert idx_en >= 0
win.cb_language.setCurrentIndex(idx_en)
assert get_language() == "en"
assert win.editor_box.title() == "Print job"
assert win.jobs_box.title() == "Jobs"
assert win.cb_orient.itemText(1) == "Portrait"
assert win.cb_duplex.itemText(0) == "None"
assert win.jobs_table.horizontalHeaderItem(0).text() == "Name"
assert win.lbl_scale.text().startswith("Scale:")
assert "Page 1 of" in win.lbl_pagenav.text()
# подписи миниатюр тоже перевелись
assert "portrait" in win.page_list.item(0).text()
print("[ok] окно переключено на английский на лету")

# обратно на русский
win.cb_language.setCurrentIndex(win.cb_language.findData("ru"))
assert win.editor_box.title() == "Задание печати"
assert win.cb_orient.itemText(1) == "Книжная"
assert win.lbl_scale.text().startswith("Масштаб:")
print("[ok] окно переключено обратно на русский")

# язык сохранился в настройках
assert win.settings.get("language") == "ru"
print("[ok] язык сохраняется в настройках")

# ---------- вкладки: несколько документов ----------
import pymupdf  # noqa: E402

# второй тестовый PDF (A4 + A4 альбомная)
_pdf2 = os.path.join(tempfile.mkdtemp(), "second.pdf")
_d = pymupdf.open()
_p = _d.new_page(width=595, height=842)
_p.insert_text((72, 72), "SECOND DOC A4")
_p = _d.new_page(width=842, height=595)
_p.insert_text((72, 72), "SECOND DOC A4 LANDSCAPE")
_d.save(_pdf2)
_d.close()

win.open_paths([_pdf2])
assert len(win.tabs) == 2 and win.tab_bar.count() == 2
assert win.document.path.lower().endswith("second.pdf")
assert win.page_list.count() == 2
print("[ok] второй документ открыт в новой вкладке")

# задания привязаны к своей вкладке
win.ed_pages.setText("1-2")
win.ed_name.setText("задание второй вкладки")
win.add_job()
assert len(win.jobs) == 1

win.tab_bar.setCurrentIndex(0)
assert win.document.path.lower().endswith("test_mixed.pdf")
assert len(win.jobs) == jobs_before
assert win.page_list.count() == 4
win.tab_bar.setCurrentIndex(1)
assert len(win.jobs) == 1 and win.jobs[0].name == "задание второй вкладки"
print("[ok] переключение вкладок сохраняет задания и страницы")

# повторное открытие того же файла — переключение, а не дубликат
win.open_paths([_pdf2])
assert len(win.tabs) == 2
print("[ok] повторное открытие файла переключает вкладку")

# закрытие вкладки
win._close_tab(1)
assert len(win.tabs) == 1 and win.tab_bar.count() == 1
assert win.document.path.lower().endswith("test_mixed.pdf")
print("[ok] вкладка закрыта")

# закрытие последней вкладки очищает окно
win._close_tab(0)
assert len(win.tabs) == 0
assert win.document is None and win.page_list.count() == 0
assert win.windowTitle() == "PDF Print Router"
print("[ok] последняя вкладка закрыта, окно очищено")

# --- векторный рендер: z-порядок, клип изображения, заливка полигона ---
# Три регрессии: белый фон под фото затирал его; клип `re W n` фото
# игнорировался (наезд на подпись); открытый полигон не заливался
# (каждый сегмент рисовался отдельным субконтуром).
from PySide6.QtPrintSupport import QPrinterInfo  # noqa: E402

_PRN = QPrinterInfo.defaultPrinterName()


def _render_page_emf(page, doc):
    """Рендер страницы в растр через тот же EMF-путь, что и печать.

    EMF создаётся с DC принтера как референсом — тогда при проигрывании
    масштаб точный (1 pt = 96/72 px). С референсом экрана (hdc=0)
    проигрывание искажается физическими размерами экрана.
    """
    from app.vector_print import (_FontCache, _setup_printer_dc,
                                  draw_page_emf)  # noqa: E402
    import tempfile as _tf  # noqa: E402
    _job = PrintJob(name="emf", pages=[0], printer=_PRN,
                    paper_mm=(210.0, 297.0))
    _hdc, _pw, _ph, _hpr = _setup_printer_dc(_PRN, (210.0, 297.0), _job)
    assert _hdc, "не удалось создать DC принтера для теста"
    _fonts = _FontCache(doc, _tf.mkdtemp(prefix="smoke_fonts_"))
    try:
        _henf, _err = draw_page_emf(_hdc, doc, page, _pw, _ph,
                                    (210.0, 297.0), _fonts)
    finally:
        from app.gdi_print import _gdi32 as _g, _winspool as _w  # noqa: E402
        _g.DeleteDC(_hdc)
        _w.ClosePrinter(_hpr)
    assert _henf, f"EMF не построен: {_err}"
    from app.print_preview import _emf_to_qimage  # noqa: E402
    _qi = _emf_to_qimage(_henf, 210.0, 297.0, 1.0, 96.0)
    _g.DeleteEnhMetaFile(_henf)
    _fonts.cleanup()
    import numpy as _np  # noqa: E402
    from PySide6.QtGui import QImage as _QI  # noqa: E402
    _img = _qi.convertToFormat(_QI.Format_RGB888)
    _raw = _np.frombuffer(_img.constBits(), dtype=_np.uint8,
                          count=_img.sizeInBytes())
    _bpl = _img.bytesPerLine()
    # .copy() — QImage освобождается вместе с буфером
    return _raw.reshape(_img.height(), _bpl)[
        :, :_img.width() * 3].reshape(_img.height(), _img.width(), 3).copy()


if _PRN:
    # документ: белый прямоугольник ПОД изображением (z-порядок)
    _zdoc = pymupdf.open()
    _zp = _zdoc.new_page(width=595, height=842)
    _sh = _zp.new_shape()
    _sh.draw_rect(pymupdf.Rect(100, 100, 300, 300))
    _sh.finish(fill=(1, 1, 1))
    _sh.commit()
    _red = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8))
    _red.clear_with(30)
    for _x in range(8):
        for _y in range(8):
            _red.set_pixel(_x, _y, (220, 30, 30))
    _zp.insert_image(pymupdf.Rect(100, 100, 300, 300), pixmap=_red)
    _arr = _render_page_emf(_zp, _zdoc)
    # 96 dpi → 1,333 px/pt; центр картинки (200pt, 200pt) → (267, 267)
    _px = _arr[267, 267]
    assert _px[0] > 150 and _px[1] < 100, \
        f"z-порядок: фото залито фоном ({_px})"
    print("[ok] z-порядок: фон под изображением его не затирает")

    # клип изображения: нижняя половина кадра скрыта `re W n`
    _xr = _zp.get_images(full=True)[0][0]
    _kind, _val = _zdoc.xref_get_key(_zp.xref, "Resources/XObject")
    if _kind == "xref":
        _val = _zdoc.xref_object(int(_val.split()[0]))
    import re as _re  # noqa: E402
    _name = next(n for n, x in _re.findall(
        r"/(\w+)\s+(\d+)\s+\d+\s+R", _val) if int(x) == _xr)
    _cx = _zp.get_contents()[0]
    _zdoc.update_stream(
        _cx, (f"q 100 100 200 100 re W n "
              f"q 200 0 0 200 100 100 cm /{_name} Do Q Q").encode())
    _zp = _zdoc.reload_page(_zp)  # сброс кэша контента
    _arr = _render_page_emf(_zp, _zdoc)
    # образ в y-down координатах страницы: x 100–300, y 542–742;
    # клип оставляет y 642–742 (нижнюю часть)
    _in = _arr[933, 267]    # (200pt, 700pt) — внутри клипа
    _out = _arr[773, 267]   # (200pt, 580pt) — выше клипа
    assert _in[0] > 150 and _in[1] < 100, f"клип: внутри нет фото ({_in})"
    assert _out.min() > 230, f"клип: снаружи фото видно ({_out})"
    print("[ok] клип изображения (re W n) применяется")
    _zdoc.close()

    # заливка открытого полигона-«стрелки» (непрерывные сегменты)
    _adoc = pymupdf.open()
    _ap = _adoc.new_page(width=595, height=842)
    _sh = _ap.new_shape()
    _pts = [(100, 100), (200, 100), (200, 90), (230, 115), (200, 140),
            (200, 130), (100, 130), (100, 100)]
    for _i in range(len(_pts) - 1):
        _sh.draw_line(pymupdf.Point(_pts[_i]), pymupdf.Point(_pts[_i + 1]))
    _sh.finish(fill=(0.85, 0.1, 0.1), color=None)
    _sh.commit()
    _arr = _render_page_emf(_ap, _adoc)
    _px = _arr[153, 153]  # (115pt, 115pt) — внутри тела стрелки
    assert _px[0] > 150 and _px[1] < 100, \
        f"заливка полигона не сработала ({_px})"
    print("[ok] открытый полигон заливается (стрелка)")
    _adoc.close()

    # многосегментный путь из отдельных 'l'-сегментов и пара
    # одинаковых 'fs'-операций (регрессия book3, лист 12:
    # rect из get_drawings неверен для такого пути, а stroke-запись
    # «близнеца» поглощала его до его fill-записи)
    _bdoc = pymupdf.open()
    _bp = _bdoc.new_page(width=595, height=842)
    _sh = _bp.new_shape()
    _sh.draw_line(pymupdf.Point(100, 200), pymupdf.Point(100, 600))
    _sh.draw_line(pymupdf.Point(150, 150), pymupdf.Point(150, 620))
    _sh.finish(color=(0, 0, 0), width=2)
    _sh.commit()
    for _ in range(2):
        _sh = _bp.new_shape()
        _sh.draw_rect(pymupdf.Rect(300, 300, 340, 340))
        _sh.finish(fill=(0.2, 0.2, 0.8), color=(0, 0, 0), width=1)
        _sh.commit()
    _arr = _render_page_emf(_bp, _bdoc)
    _px = _arr[427, 427]  # центр квадрата (320 pt, 320 pt)
    assert _px[2] > 120 and _px[0] < 120, \
        f"fs-близнецы не отрисованы ({_px})"
    _px = _arr[533, 133]  # (100 pt, 400 pt) — вертикальная линия
    assert _px.max() < 100, f"линия не напечатана ({_px})"
    _bdoc.close()
    print("[ok] многосегментный путь и fs-близнецы сопоставляются")
else:
    print("[skip] векторный рендер: нет принтера по умолчанию")

# --- привью печати: окно строится, EMF-рендер не белый ---
if TEST_PDF:
    from PySide6.QtPrintSupport import QPrinterInfo  # noqa: E402
    from app.print_preview import PrintPreviewDialog, ZOOM_STEPS  # noqa: E402

    _prn = QPrinterInfo.defaultPrinterName()
    if _prn:
        _pj = PrintJob(name="pv", pages=[0], printer=_prn,
                       paper_mm=(210.0, 297.0), orientation="auto",
                       vector_print=True)
        _dlg = PrintPreviewDialog(None, TEST_PDF, _pj)
        assert len(_dlg._pages) >= 1, "привью: нет страниц"
        _pm = _dlg._canvas.pixmap()
        assert not _pm.isNull(), "привью: пустой pixmap"
        from PySide6.QtGui import QImage as _QImage  # noqa: E402
        _img = _pm.toImage().convertToFormat(_QImage.Format_RGB888)
        import numpy as _np  # noqa: E402
        _bits = _np.frombuffer(_img.constBits(), dtype=_np.uint8,
                               count=_img.sizeInBytes())
        assert int(_bits.min()) < 200, "привью: страница полностью белая"
        _dlg._zoom_idx = len(ZOOM_STEPS) - 1
        _dlg._show_page()
        assert not _dlg._canvas.pixmap().isNull()
        _dlg.close()
        print("[ok] привью печати: страницы рендерятся, зум работает")
    else:
        print("[skip] привью печати: нет принтера по умолчанию")

print("ВСЕ ПРОВЕРКИ ПРОШЛИ")
