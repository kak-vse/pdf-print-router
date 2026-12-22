"""Векторная печать PDF через Win32 GDI (как Foxit Reader).

Страница разбирается PyMuPDF'ом на составляющие:
- растровые изображения — выводятся битмапами (цвет сохраняется);
- векторные пути (линии, кривые, заливки) — воспроизводятся командами
  GDI (BeginPath/StrokeAndFillPath), поэтому драйвер печатает чёрные
  линии ТОЛЬКО чёрным тонером, а не составным CMYK;
- текст — выводится ExtTextOutW со встроенными в PDF шрифтами
  (подгружаются как временные через AddFontResourceEx) — драйвер
  мапит чёрный текст в K-тонер, как при печати из Foxit.

Если страницу нельзя воспроизвести векторно (незагружаемый шрифт,
повёрнутое изображение, градиентная заливка) — она печатается растром
(прежнее поведение) с пометкой в журнале.
"""

import ctypes
import math
import os
import struct

import numpy as np

from .gdi_print import (_open_printer, _get_devmode, get_printer_forms,
                        _find_form_id, _patch_devmode, _pixmap_to_bgr,
                        _draw_dib, _DOCINFO, _BITMAPINFO,
                        _DIB_RGB_COLORS, _SRCCOPY)
from .i18n import tr

_winspool = ctypes.WinDLL("winspool.drv")
_kernel32 = ctypes.WinDLL("kernel32")

# _gdi32 — общий экземпляр из gdi_print с готовыми сигнатурами:
# ctypes.WinDLL(...) НЕ кэшируется между модулями, свой экземпляр
# получил бы свои (пустые) сигнатуры — и _draw_dib, живущий в
# gdi_print, упал бы с OverflowError на 64-битном HDC.
from .gdi_print import _gdi32  # noqa: E402

# GetDeviceCaps
_LOGPIXELSX = 88
_LOGPIXELSY = 90
_HORZRES = 8
_VERTRES = 10

# GDI константы
_TRANSPARENT = 1
_TA_BASELINE_LEFT = 24          # TA_BASELINE | TA_LEFT
_NULL_BRUSH = 5
_NULL_PEN = 8
_ALTERNATE = 1
_WINDING = 2
_BS_SOLID = 0
_PS_GEOMETRIC = 0x00010000
_PS_USERSTYLE = 7
_FR_PRIVATE = 0x10

_CAP_TO_GDI = {0: 0x200, 1: 0x000, 2: 0x100}      # butt/round/square
_JOIN_TO_GDI = {0: 0x2000, 1: 0x0000, 2: 0x1000}  # miter/round/bevel


class _LOGBRUSH(ctypes.Structure):
    _fields_ = [("lbStyle", ctypes.c_uint),
                ("lbColor", ctypes.c_uint),
                ("lbHatch", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long),
                ("y", ctypes.c_long)]


def _colorref(rgb):
    r = int(round(max(0.0, min(1.0, rgb[0])) * 255))
    g = int(round(max(0.0, min(1.0, rgb[1])) * 255))
    b = int(round(max(0.0, min(1.0, rgb[2])) * 255))
    return r | (g << 8) | (b << 16)


def _colorref_int(srgb):
    return (srgb & 0xFF) | (((srgb >> 8) & 0xFF) << 8) \
        | (((srgb >> 16) & 0xFF) << 16)


class VectorFallback(Exception):
    """Страницу нельзя воспроизвести векторно — печатать растром."""


# ---------- встроенные шрифты PDF → временные GDI-шрифты ----------

def _ttf_names(data):
    """(family, postscript_name) из таблицы 'name' TTF/OTF или (None, None)."""
    fam = ps = None
    try:
        if len(data) < 12:
            return None, None
        num_tables = struct.unpack_from(">H", data, 4)[0]
        for i in range(num_tables):
            off = 12 + i * 16
            if data[off:off + 4] != b"name":
                continue
            toff, tlen = struct.unpack_from(">II", data, off + 8)
            nt = data[toff:toff + tlen]
            count = struct.unpack_from(">H", nt, 2)[0]
            str_off = struct.unpack_from(">H", nt, 4)[0]
            for j in range(count):
                rec = 6 + j * 12
                platform, _enc, _lang, nid, ln, o = struct.unpack_from(
                    ">HHHHHH", nt, rec)
                if nid not in (1, 6):
                    continue
                s = nt[str_off + o:str_off + o + ln]
                txt = (s.decode("utf-16-be", "ignore") if platform in (0, 3)
                       else s.decode("latin-1", "ignore"))
                txt = txt.strip("\x00").strip()
                if not txt:
                    continue
                if nid == 1 and (fam is None or platform == 3):
                    fam = txt
                elif nid == 6 and (ps is None or platform == 3):
                    ps = txt
    except Exception:
        pass
    return fam, ps


def _strip_subset(name):
    """'ABCDEF+ArialMT' → 'ArialMT' (префикс субсета из 6 букв)."""
    if len(name) > 7 and name[6] == "+" and name[:6].isalpha() \
            and name[:6].isupper():
        return name[7:]
    return name


_PS_FAMILY_ALIAS = {"helvetica": "Arial", "times": "Times New Roman",
                    "courier": "Courier New"}


def _ps_to_family(psname):
    """'TimesNewRomanPS-BoldMT' → ('Times New Roman', bold, italic).

    Используется для подстановки системного шрифта Windows, когда
    встроенный в PDF шрифт непригоден для GDI (субсет без таблиц
    name/cmap) или шрифт не встроен вовсе.
    """
    import re
    n = _strip_subset(psname)
    low = n.lower()
    bold = "bold" in low
    italic = "italic" in low or "oblique" in low
    # суффиксы стиля: через дефис (TimesNewRomanPS-BoldMT)
    # и через запятую (TimesNewRoman,Bold / TimesNewRoman,BoldItalic)
    base = re.split(r"[-,]", n, maxsplit=1)[0]
    for tok in ("PSMT", "PS", "MT"):
        base = base.replace(tok, "")
    base = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", base).strip()
    return _PS_FAMILY_ALIAS.get(base.lower(), base), bold, italic


_system_families_cache = None


def _system_font_families():
    """Семейства шрифтов, установленных в Windows: {нижний_регистр: имя}."""
    global _system_families_cache
    if _system_families_cache is not None:
        return _system_families_cache
    import winreg
    fams = {}
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(
                root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
        except OSError:
            continue
        i = 0
        while True:
            try:
                name, _val, _t = winreg.EnumValue(key, i)
            except OSError:
                break
            i += 1
            n = name.lower()
            for suf in (" (truetype)", " (opentype)",
                        " (truetype collection)"):
                if n.endswith(suf):
                    n = n[:-len(suf)]
                    break
            for style in (" bold italic", " bold", " italic", " regular"):
                if n.endswith(style):
                    n = n[:-len(style)]
                    break
            fams.setdefault(n.strip(), name.split(" (")[0])
    _system_families_cache = fams
    return fams


class _FontCache:
    """Встроенные шрифты документа → загруженные временные GDI-шрифты."""

    def __init__(self, doc, tmpdir):
        self.doc = doc
        self.tmpdir = tmpdir
        self.by_xref = {}      # xref -> (family, weight, italic, psname)|None
        self.aliases = {}      # имя шрифта спана -> xref
        self.hfonts = {}       # (family, hpx, esc, weight, italic) -> HFONT
        self._files = []

    def _load(self, xref, basefont):
        """Загружает шрифт: встроенный файл или системная подстановка.

        Возвращает (family, weight, italic, psname) или None.
        """
        if xref in self.by_xref:
            return self.by_xref[xref]
        info = None
        try:
            _name, ext, _type, buf = self.doc.extract_font(xref)
            if buf and ext in ("ttf", "otf"):
                fam, ps = _ttf_names(buf)
                if fam:
                    # полноценный встроенный шрифт — грузим как временный
                    path = os.path.join(self.tmpdir, f"fnt{xref}.{ext}")
                    with open(path, "wb") as f:
                        f.write(buf)
                    self._files.append(path)
                    if _gdi32.AddFontResourceExW(path, _FR_PRIVATE, 0):
                        info = (fam, 400, 0, ps or fam)
        except Exception:
            info = None
        if info is None:
            # субсет без name/cmap или невстроенный шрифт — подставляем
            # системный по имени (как делает Foxit/Acrobat)
            family, bold, italic = _ps_to_family(basefont)
            if family.lower() in _system_font_families():
                info = (family, 700 if bold else 400,
                        1 if italic else 0, basefont)
        self.by_xref[xref] = info
        return info

    def register_page_fonts(self, page):
        """Строит таблицу псевдонимов имён шрифтов страницы → xref."""
        for f in self.doc.get_page_fonts(page.number, full=True):
            xref, basefont = f[0], f[3]
            self.aliases.setdefault(_strip_subset(basefont), xref)
            loaded = self._load(xref, basefont)
            if loaded:
                fam, _w, _i, ps = loaded
                self.aliases.setdefault(_strip_subset(fam), xref)
                self.aliases.setdefault(_strip_subset(ps), xref)

    def family_for_span(self, span_font):
        """(family, weight, italic) для шрифта спана (по его имени)."""
        xref = self.aliases.get(_strip_subset(span_font))
        if xref is None:
            raise VectorFallback(
                tr("шрифт «{f}» не найден среди ресурсов")
                .format(f=span_font))
        loaded = self.by_xref.get(xref)
        if not loaded:
            raise VectorFallback(
                tr("шрифт «{f}» не загружается и нет системной замены")
                .format(f=span_font))
        return loaded[0], loaded[1], loaded[2]

    def hfont(self, family, height_px, escapement, weight=400, italic=0):
        key = (family, height_px, escapement, weight, italic)
        hf = self.hfonts.get(key)
        if not hf:
            hf = _gdi32.CreateFontW(
                -abs(height_px), 0, escapement, 0, weight,
                italic, 0, 0, 1, 0, 0, 0, 0, family)
            if not hf:
                raise VectorFallback(
                    tr("CreateFont не удался для «{f}»").format(f=family))
            self.hfonts[key] = hf
        return hf

    def cleanup(self):
        for hf in self.hfonts.values():
            _gdi32.DeleteObject(hf)
        self.hfonts.clear()
        for path in self._files:
            _gdi32.RemoveFontResourceExW(path, _FR_PRIVATE, 0)


# ---------- воспроизведение страницы ----------

def _pt(origin):
    return getattr(origin, "x", None) if hasattr(origin, "x") else origin[0], \
        getattr(origin, "y", None) if hasattr(origin, "y") else origin[1]


def _draw_image(hdc, doc, xref, smask, rect, k, clip=None):
    """Одно изображение в rect (Pt, y-down). clip — pymupdf.Rect или None:
    видимая часть изображения (клип `re W n` из контент-стрима)."""
    pix = __import__("pymupdf").Pixmap(doc, xref)
    if pix.colorspace is None or pix.colorspace.n != 3:
        # CMYK, оттенки серого, палитры → в RGB
        pix = __import__("pymupdf").Pixmap(
            __import__("pymupdf").csRGB, pix)
    if smask:
        mask = __import__("pymupdf").Pixmap(doc, smask)
        pix = __import__("pymupdf").Pixmap(pix, mask)
    img = np.frombuffer(pix.samples, dtype=np.uint8)
    img = img.reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:  # прозрачность — на белый фон
        rgb = img[:, :, :3].astype(np.float32)
        a = img[:, :, 3:4].astype(np.float32) / 255.0
        img = (rgb * a + 255.0 * (1.0 - a)).astype(np.uint8)
    else:
        img = img[:, :, :3]
    data = _rgb_to_bgr_bytes_np(img)
    x0 = int(round(rect.x0 * k))
    y0 = int(round(rect.y0 * k))
    w = max(1, int(round(rect.width * k)))
    h = max(1, int(round(rect.height * k)))
    if clip is not None:
        # видимая часть: источник обрезается пропорционально клипу
        cl = clip & rect
        if cl.is_empty:
            return
        # клип, покрывающий почти весь кадр, — не клип
        # (защита от ложных срабатываний парсера контент-стрима)
        if cl.get_area() >= 0.99 * rect.get_area():
            cl = None
    else:
        cl = None
    if cl is not None:
        sx0 = int(round((cl.x0 - rect.x0) / rect.width * pix.width))
        sy0 = int(round((cl.y0 - rect.y0) / rect.height * pix.height))
        sw = max(1, int(round(cl.width / rect.width * pix.width)))
        sh = max(1, int(round(cl.height / rect.height * pix.height)))
        x0 = int(round(cl.x0 * k))
        y0 = int(round(cl.y0 * k))
        w = max(1, int(round(cl.width * k)))
        h = max(1, int(round(cl.height * k)))
        # обрезка источника: рисуем подпрямоугольник данных
        sx0 = max(0, min(sx0, pix.width - 1))
        sy0 = max(0, min(sy0, pix.height - 1))
        sw = min(sw, pix.width - sx0)
        sh = min(sh, pix.height - sy0)
        data = _crop_bgr(data, pix.width, pix.height, sx0, sy0, sw, sh)
    else:
        sx0 = sy0 = 0
        sw, sh = pix.width, pix.height
    _stretch(hdc, x0, y0, w, h, sw, sh, data)


def _crop_bgr(data, width, height, x0, y0, w, h):
    """Вырезает подпрямоугольник из BGR24-байтов (строки по 4 байта)."""
    import numpy as _np
    row = (width * 3 + 3) & ~3
    a = _np.frombuffer(data, dtype=_np.uint8).reshape(height, row)
    sub = a[y0:y0 + h, x0 * 3:(x0 + w) * 3]
    out_row = (w * 3 + 3) & ~3
    out = _np.zeros((h, out_row), dtype=_np.uint8)
    out[:, :w * 3] = sub
    return out.tobytes()


def _rgb_to_bgr_bytes_np(img):
    bgr = img[:, :, ::-1]
    row_bytes = img.shape[1] * 3
    stride = (row_bytes + 3) & ~3
    bgr = bgr.reshape(img.shape[0], row_bytes)
    if stride != row_bytes:
        padded = np.zeros((img.shape[0], stride), dtype=np.uint8)
        padded[:, :row_bytes] = bgr
        bgr = padded
    return bgr.tobytes()


def _stretch(hdc, x, y, w, h, sw, sh, data):
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(bmi.bmiHeader)
    bmi.bmiHeader.biWidth = sw
    bmi.bmiHeader.biHeight = -sh
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 24
    bmi.bmiHeader.biCompression = 0
    res = _gdi32.StretchDIBits(hdc, x, y, w, h, 0, 0, sw, sh,
                               data, ctypes.byref(bmi),
                               _DIB_RGB_COLORS, _SRCCOPY)
    return res not in (0, -1)


def _make_pen(color, width_px, dashes, cap, join):
    style = _PS_GEOMETRIC | _CAP_TO_GDI.get(cap, 0x200) \
        | _JOIN_TO_GDI.get(join, 0x2000)
    lb = _LOGBRUSH(_BS_SOLID, color, 0)
    if dashes:
        style |= _PS_USERSTYLE
        arr = (ctypes.c_uint * len(dashes))(*dashes)
        return _gdi32.ExtCreatePen(style, max(1, width_px),
                                   ctypes.byref(lb), len(dashes), arr)
    return _gdi32.ExtCreatePen(style, max(1, width_px),
                               ctypes.byref(lb), 0, None)


def _parse_dashes(dashes_str, k):
    """'[3 2] 0' → [px, px] для ExtCreatePen PS_USERSTYLE."""
    try:
        inner = dashes_str.split("[")[1].split("]")[0]
        return [max(1, int(round(float(v) * k))) for v in inner.split()]
    except Exception:
        return None


def _draw_path(hdc, d, k):
    """Один векторный рисунок (get_drawings item).

    Соседние сегменты 'l'/'c', начинающиеся в текущей точке пера,
    продолжают контур (LineTo без MoveTo) — иначе каждый сегмент
    становится отдельным субконтуром нулевой площади и заливка
    (FillPath) не срабатывает: полигоны вроде стрелок остаются пустыми.
    """
    dtype = d["type"]
    if dtype == "gs":
        raise VectorFallback(tr("градиентная заливка (shading)"))
    saved = _gdi32.SaveDC(hdc)
    hpen = hbrush = 0
    try:
        sc = d.get("scissor")
        if sc is not None:
            _gdi32.IntersectClipRect(
                hdc,
                int(sc.x0 * k), int(sc.y0 * k),
                int(sc.x1 * k) + 1, int(sc.y1 * k) + 1)
        if "s" in dtype:
            width_px = max(1, int(round(d.get("width", 1.0) * k)))
            dashes = _parse_dashes(d.get("dashes") or "", k)
            hpen = _make_pen(_colorref(d["color"] or (0, 0, 0)),
                             width_px, dashes,
                             d.get("lineCap", 0), d.get("lineJoin", 0))
            _gdi32.SelectObject(hdc, hpen)
        else:
            _gdi32.SelectObject(hdc,
                                _gdi32.GetStockObject(_NULL_PEN))
        if "f" in dtype:
            hbrush = _gdi32.CreateSolidBrush(
                _colorref(d["fill"] or (0, 0, 0)))
            _gdi32.SelectObject(hdc, hbrush)
        else:
            _gdi32.SelectObject(hdc,
                                _gdi32.GetStockObject(_NULL_BRUSH))
        _gdi32.SetPolyFillMode(
            hdc, _ALTERNATE if d.get("even_odd") else _WINDING)

        _gdi32.BeginPath(hdc)
        cur = None  # текущая точка пера (pt)
        for item in d["items"]:
            op = item[0]
            if op == "l":
                p1, p2 = item[1], item[2]
                if cur is None or abs(p1.x - cur[0]) > 0.05 \
                        or abs(p1.y - cur[1]) > 0.05:
                    _gdi32.MoveToEx(hdc, int(round(p1.x * k)),
                                    int(round(p1.y * k)), None)
                _gdi32.LineTo(hdc, int(round(p2.x * k)),
                              int(round(p2.y * k)))
                cur = (p2.x, p2.y)
            elif op == "c":
                p1 = item[1]
                if cur is None or abs(p1.x - cur[0]) > 0.05 \
                        or abs(p1.y - cur[1]) > 0.05:
                    _gdi32.MoveToEx(hdc, int(round(p1.x * k)),
                                    int(round(p1.y * k)), None)
                bp = (_POINT * 3)()
                for i, p in enumerate(item[2:5]):
                    bp[i].x = int(round(p.x * k))
                    bp[i].y = int(round(p.y * k))
                _gdi32.PolyBezierTo(hdc, bp, 3)
                last = item[4]
                cur = (last.x, last.y)
            elif op == "re":
                r = item[1]
                _gdi32.Rectangle(
                    hdc,
                    int(round(r.x0 * k)), int(round(r.y0 * k)),
                    int(round(r.x1 * k)), int(round(r.y1 * k)))
                cur = None  # Rectangle — свой субконтур
            elif op == "qu":
                q = item[1]
                pts = [q.ul, q.ur, q.lr, q.ll]
                _gdi32.MoveToEx(hdc, int(round(pts[0].x * k)),
                                int(round(pts[0].y * k)), None)
                for p in pts[1:] + [pts[0]]:
                    _gdi32.LineTo(hdc, int(round(p.x * k)),
                                  int(round(p.y * k)))
                cur = (pts[0].x, pts[0].y)
        if d.get("closePath"):
            _gdi32.CloseFigure(hdc)
        _gdi32.EndPath(hdc)

        if dtype == "f":
            _gdi32.FillPath(hdc)
        elif dtype == "s":
            _gdi32.StrokePath(hdc)
        else:
            _gdi32.StrokeAndFillPath(hdc)
    finally:
        _gdi32.RestoreDC(hdc, -1)
    if hpen:
        _gdi32.DeleteObject(hpen)
    if hbrush:
        _gdi32.DeleteObject(hbrush)


def _iter_text_lines(page):
    """Строки текста страницы (rawdict) в порядке следования."""
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            yield line


def _draw_text_lines(hdc, doc, lines, k, fonts):
    """Рисует заданные строки текста (line dicts из rawdict)."""
    _gdi32.SetBkMode(hdc, _TRANSPARENT)
    _gdi32.SetTextAlign(hdc, _TA_BASELINE_LEFT)
    for line in lines:
        dx, dy = line["dir"]
        # PyMuPDF dir — в системе «Y вниз»; GDI escapement отсчитывает
        # угол против часовой, т.е. в системе «Y вверх» → знак минус
        esc = int(round(math.degrees(math.atan2(-dy, dx)) * 10))
        for span in line["spans"]:
            if span.get("alpha", 255) == 0:
                continue  # невидимый текст (OCR-слои)
            family, weight, italic = fonts.family_for_span(span["font"])
            hpx = max(1, int(round(span["size"] * k)))
            hf = fonts.hfont(family, hpx, esc, weight, italic)
            old = _gdi32.SelectObject(hdc, hf)
            try:
                _gdi32.SetTextColor(hdc, _colorref_int(span["color"]))
                for ch in span["chars"]:
                    c = ch["c"] if isinstance(ch, dict) else ch[0]
                    if not c or c == "\x00":
                        continue
                    origin = (ch["origin"] if isinstance(ch, dict)
                              else ch[2])
                    ox, oy = _pt(origin)
                    _gdi32.ExtTextOutW(
                        hdc,
                        int(round(ox * k)),
                        int(round(oy * k)),
                        0, None, c, len(c), None)
            finally:
                _gdi32.SelectObject(hdc, old)


def _has_mirrored_text(page):
    """True, если на странице есть зеркальный текст (матрица с отражением).

    Так пишут CAD-экспорты (перевёрнутая FontMatrix/Tm): PyMuPDF отдаёт
    origin и dir, но не факт отражения глифов, а GDI через ExtTextOutW
    зеркалить текст не умеет. Признак: центр bbox спана лежит НЕ со стороны
    верха глифов относительно базовой линии (у обычного текста проекция
    на перпендикуляр к dir положительна, у зеркального — отрицательна).
    """
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            ax, ay = dy, -dx  # единица в сторону верха глифов
            for span in line["spans"]:
                if span.get("alpha", 255) == 0:
                    continue
                ox, oy = span["origin"]
                bb = span["bbox"]
                cx = (bb[0] + bb[2]) / 2.0
                cy = (bb[1] + bb[3]) / 2.0
                proj = (cx - ox) * ax + (cy - oy) * ay
                if proj < -0.5:
                    return True
    return False


def _parse_image_clips(doc, page):
    """Клипы изображений из контент-стрима: {xref: pymupdf.Rect}.

    Мини-интерпретатор: отслеживает q/Q, cm, re W n и Do. Так
    генераторы отчётов обрезают фото (re W n перед Do) — без клипа
    изображение печатается целиком и наезжает на подписи.
    При любой неоднозначности возвращает то, что смог распарсить
    (отсутствие клипа безопасно — поведение как раньше).
    """
    import re as _re
    try:
        stream = doc.xref_stream(page.get_contents()[0]) \
            if len(page.get_contents()) == 1 else page.read_contents()
        stream = stream.decode("latin-1", "replace")
        # имена XObject → xref (Resources/XObject может быть
        # встроенным словарём или косвенной ссылкой)
        xobjects = {}
        kind, val = doc.xref_get_key(page.xref, "Resources/XObject")
        xobj_src = None
        if kind == "xref":
            xobj_src = doc.xref_object(int(val.split()[0]))
        elif kind == "dict":
            xobj_src = val
        if xobj_src:
            for name, xr in _re.findall(r"/(\w+)\s+(\d+)\s+\d+\s+R",
                                        xobj_src):
                xobjects[name] = int(xr)
        clips = {}
        ctm_stack = []
        clip_stack = []
        ctm = (1, 0, 0, 1, 0, 0)
        cur_clip = None       # в pdf-координатах (y-up)
        pending = []          # числа перед оператором
        page_h = page.rect.height

        def apply_ctm(m2, m1):
            a, b, c, d, e, f = m1
            g, h, i, j, k2, l2 = m2
            return (g * a + h * c, g * b + h * d,
                    i * a + j * c, i * b + j * d,
                    k2 * a + l2 * c + e, k2 * b + l2 * d + f)

        def tx(m_, x, y):
            return (m_[0] * x + m_[2] * y + m_[4],
                    m_[1] * x + m_[3] * y + m_[5])

        for tok in _re.findall(
                r"/\w+|[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?|[A-Za-z\*]+", stream):
            if tok.startswith("/"):
                pending.append(("name", tok[1:]))
                continue
            try:
                pending.append(float(tok))
                continue
            except ValueError:
                pass
            op = tok
            if op == "q":
                ctm_stack.append(ctm)
                clip_stack.append(cur_clip)
            elif op == "Q":
                if ctm_stack:
                    ctm = ctm_stack.pop()
                    cur_clip = clip_stack.pop()
            elif op == "cm" and len(pending) >= 6:
                m2 = tuple(float(v) for v in pending[-6:])
                ctm = apply_ctm(m2, ctm)
            elif op == "re" and len(pending) >= 4:
                x, y, w, h = (float(v) for v in pending[-4:])
                pending = [("rect", x, y, w, h)]
                continue
            elif op in ("W", "W*"):
                r = next((v for v in reversed(pending)
                          if isinstance(v, tuple) and v
                          and v[0] == "rect"), None)
                if r is not None:
                    _, x, y, w, h = r
                    p1 = tx(ctm, x, y)
                    p2 = tx(ctm, x + w, y + h)
                    rc = (min(p1[0], p2[0]), min(p1[1], p2[1]),
                          max(p1[0], p2[0]), max(p1[1], p2[1]))
                    if cur_clip is None:
                        cur_clip = rc
                    else:
                        cur_clip = (max(cur_clip[0], rc[0]),
                                    max(cur_clip[1], rc[1]),
                                    min(cur_clip[2], rc[2]),
                                    min(cur_clip[3], rc[3]))
            elif op == "Do":
                nm = next((v[1] for v in reversed(pending)
                           if isinstance(v, tuple) and v[0] == "name"),
                          None)
                if nm and nm in xobjects and cur_clip is not None:
                    xr = xobjects[nm]
                    x0, y0, x1, y1 = cur_clip
                    # pdf (y-up) → pymupdf (y-down)
                    clips[xr] = __import__("pymupdf").Rect(
                        x0, page_h - y1, x1, page_h - y0)
            pending = []
        return clips
    except Exception:
        return {}


def _drawing_bbox(d):
    """Точный bbox пути по его элементам.

    d['rect'] из get_drawings бывает неверен, когда путь состоит из
    нескольких отдельных 'l'-сегментов (считается не по всем точкам),
    поэтому для сопоставления с get_bboxlog считаем рамку сами.
    """
    x0 = y0 = float("inf")
    x1 = y1 = float("-inf")
    for it in d["items"]:
        if it[0] == "re":
            pts = ((it[1].x0, it[1].y0), (it[1].x1, it[1].y1))
        elif it[0] == "qu":
            q = it[1]
            pts = ((q.ul.x, q.ul.y), (q.ur.x, q.ur.y),
                   (q.ll.x, q.ll.y), (q.lr.x, q.lr.y))
        else:  # 'l' — 2 точки, 'c' — 4 точки
            pts = tuple((p.x, p.y) for p in it[1:])
        for x, y in pts:
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, x), max(y1, y)
    if x0 > x1:
        return tuple(d["rect"])
    return (x0, y0, x1, y1)


def _ordered_items(page, clips):
    """Элементы страницы в порядке контент-стрима (z-порядок!).

    Источник порядка — page.get_bboxlog() ('fill-image', 'fill-path',
    'stroke-path', 'fill-text'...). Объекты сопоставляются записям
    по типу и прямоугольнику; при рассогласовании — VectorFallback
    (страница уйдёт в растр, что всегда визуально корректно).
    Возвращает список ('image', img) / ('path', drawing) /
    ('text', [lines]).
    """
    try:
        bboxlog = page.get_bboxlog()
    except Exception:
        raise VectorFallback(tr("нет get_bboxlog для z-порядка"))

    # очереди объектов
    images = []
    for info in page.get_images(full=True):
        xref, smask = info[0], info[1]
        for entry in page.get_image_rects(xref, transform=True):
            rect = entry[0]
            mat = entry[1] if len(entry) > 1 else None
            if mat is not None and (abs(mat.b) > 1e-6 or abs(mat.c) > 1e-6):
                raise VectorFallback(
                    tr("повёрнутое изображение xref={xref}")
                    .format(xref=xref))
            images.append({"xref": xref, "smask": smask, "rect": rect,
                           "clip": clips.get(xref), "used": False})
    paths = [dict(d, used=False, bbox=_drawing_bbox(d))
             for d in page.get_drawings()]
    lines = [{"line": ln, "bbox": __import__("pymupdf").Rect(ln["bbox"]),
              "used": False} for ln in _iter_text_lines(page)]

    def rect_close(r1, r2, tol=2.0):
        return (abs(r1[0] - r2[0]) <= tol and abs(r1[1] - r2[1]) <= tol
                and abs(r1[2] - r2[2]) <= tol and abs(r1[3] - r2[3]) <= tol)

    items = []
    for entry in bboxlog:
        kind = entry[0]
        brect = entry[1]
        if kind in ("fill-image", "stroke-image"):
            cand = next((im for im in images if not im["used"]
                         and rect_close(im["rect"], brect)), None)
            if cand is None:
                raise VectorFallback(
                    tr("z-порядок: изображение не найдено"))
            cand["used"] = True
            items.append(("image", cand))
        elif kind in ("fill-path", "stroke-path", "fill-stroke-path"):
            want = "f" if kind != "stroke-path" else "s"
            if kind == "stroke-path":
                # заливка и обводка одного 'fs'-объекта приходят парой:
                # сначала fill-path, потом stroke-path с той же рамкой.
                # Рамка совпала с уже нарисованным 'fs' — это вторая
                # половина той же операции, повторно не рисуем.
                if any(d["used"] and "f" in d["type"] and "s" in d["type"]
                       and rect_close(d["bbox"], brect, tol=10.0)
                       for d in paths):
                    continue
            # берём первый неиспользованный объект нужного типа
            # (порядок get_drawings — контентный); bbox у stroke
            # раздут на половину ширины линии — допуск шире
            cand = next((d for d in paths if not d["used"]
                         and want in d["type"]
                         and rect_close(d["bbox"], brect, tol=10.0)),
                        None)
            if cand is None:
                raise VectorFallback(
                    tr("z-порядок: векторный объект не найден"))
            cand["used"] = True
            items.append(("path", cand))
        elif kind in ("fill-text", "stroke-text", "ignore-text"):
            br = __import__("pymupdf").Rect(brect)
            seg = []
            for ln in lines:
                if ln["used"]:
                    continue
                c = (ln["bbox"].x0 + ln["bbox"].x1) / 2, \
                    (ln["bbox"].y0 + ln["bbox"].y1) / 2
                if br.contains(__import__("pymupdf").Point(c)):
                    ln["used"] = True
                    seg.append(ln["line"])
            if seg:
                items.append(("text", seg))
        # 'clip-path', 'fill-shade' и прочее пропускаем
    # неиспользованные объекты — признак рассогласования
    for d in paths:
        if not d["used"]:
            raise VectorFallback(
                tr("z-порядок: векторный объект не сопоставлен"))
    for im in images:
        if not im["used"]:
            raise VectorFallback(
                tr("z-порядок: изображение не сопоставлено"))
    for ln in lines:
        if not ln["used"]:
            visible = any(sp.get("alpha", 255) != 0
                          for sp in ln["line"].get("spans", []))
            if visible:
                raise VectorFallback(
                    tr("z-порядок: часть текста не сопоставлена"))
    return items


def _draw_page_vector(hdc, doc, page, page_w, page_h, fonts):
    if _has_mirrored_text(page):
        raise VectorFallback(tr("зеркальный текст (матрица с отражением)"))
    k = page_w / float(page.rect.width)
    clips = _parse_image_clips(doc, page)
    items = _ordered_items(page, clips)
    fonts.register_page_fonts(page)
    for kind, payload in items:
        if kind == "image":
            _draw_image(hdc, doc, payload["xref"], payload["smask"],
                        payload["rect"], k, payload["clip"])
        elif kind == "path":
            _draw_path(hdc, payload, k)
        else:
            _draw_text_lines(hdc, doc, payload, k, fonts)


def _setup_printer_dc(printer_name, paper_mm, job, devmode_base=None):
    """DC принтера с DEVMODE задания.

    Возвращает (hdc, page_w, page_h, h_printer). При ошибке hdc=0 —
    ресурсы уже освобождены. Вызывающий закрывает: DeleteDC(hdc),
    ClosePrinter(h_printer).
    """
    h_printer = _open_printer(printer_name)
    try:
        if devmode_base:
            buf = ctypes.create_string_buffer(bytes(devmode_base),
                                              len(devmode_base))
        else:
            buf = _get_devmode(h_printer, printer_name)
        forms = get_printer_forms(printer_name)
        form_id = _find_form_id(forms, paper_mm[0], paper_mm[1])
        _patch_devmode(buf, form_id, paper_mm, 1,
                       job.duplex, None if job.color == "auto" else job.color)
        hdc = _gdi32.CreateDCW("WINSPOOL", printer_name, None, buf)
        if not hdc:
            _winspool.ClosePrinter(h_printer)
            return 0, 0, 0, 0
        page_w = _gdi32.GetDeviceCaps(hdc, _HORZRES)
        page_h = _gdi32.GetDeviceCaps(hdc, _VERTRES)
        if page_w <= 0 or page_h <= 0:
            _gdi32.DeleteDC(hdc)
            _winspool.ClosePrinter(h_printer)
            return 0, 0, 0, 0
        return hdc, page_w, page_h, h_printer
    except Exception:
        _winspool.ClosePrinter(h_printer)
        raise


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def draw_page_emf(hdc, doc, page, page_w, page_h, paper_mm, fonts):
    """Рисует страницу в EMF точно так же, как при печати.

    Шрифты должны быть зарегистрированы (fonts.register_page_fonts) и
    оставаться загруженными всё время жизни EMF — при проигрывании
    GDI разрешает логические шрифты заново.
    Возвращает (henf, ошибка_или_None); henf=0 — страница не
    воспроизводится векторно (при печати уйдёт в растр по той же
    причине). Дескриптор освобождает вызывающий (DeleteEnhMetaFile).
    """
    rc = _RECT(0, 0, int(round(paper_mm[0] * 100)),
               int(round(paper_mm[1] * 100)))
    hdc_emf = _gdi32.CreateEnhMetaFileW(hdc, None, ctypes.byref(rc), None)
    if not hdc_emf:
        return 0, tr("CreateEnhMetaFile: ошибка")
    try:
        _draw_page_vector(hdc_emf, doc, page, page_w, page_h, fonts)
    except VectorFallback as e:
        henf = _gdi32.CloseEnhMetaFile(hdc_emf)
        if henf:
            _gdi32.DeleteEnhMetaFile(henf)
        return 0, str(e)
    return _gdi32.CloseEnhMetaFile(hdc_emf), None


def print_pdf_vector(printer_name, pdf_path, job, paper_mm, dpi_max=300,
                     doc_name="PDF Print Router", devmode_base=None,
                     output_file=None):
    """Векторная печать через GDI. Возвращает (ok, сообщение).

    Страницы, которые не удалось воспроизвести векторно, печатаются
    растром — об этом сообщается в тексте результата.
    """
    import tempfile
    import pymupdf

    warnings = []
    fonts = None
    tmpdir = tempfile.mkdtemp(prefix="pdfprint_fonts_")
    hdc, page_w, page_h, h_printer = _setup_printer_dc(
        printer_name, paper_mm, job, devmode_base)
    if not hdc:
        return False, tr("CreateDCW: драйвер отклонил настройки бумаги")
    try:
        try:
            doc = pymupdf.open(pdf_path)
            fonts = _FontCache(doc, tmpdir)
            try:
                di = _DOCINFO(ctypes.sizeof(_DOCINFO), doc_name, output_file,
                              None, 0)
                if _gdi32.StartDocW(hdc, ctypes.byref(di)) <= 0:
                    return False, tr("StartDoc: задание не создано")
                try:
                    for page in doc:
                        if _gdi32.StartPage(hdc) <= 0:
                            return False, tr("StartPage: ошибка драйвера")
                        try:
                            _draw_page_vector(hdc, doc, page,
                                              page_w, page_h, fonts)
                        except VectorFallback as e:
                            # запасной путь: страницу печатаем растром
                            warnings.append(str(e))
                            dpi_x = _gdi32.GetDeviceCaps(hdc, _LOGPIXELSX)
                            dpi_y = _gdi32.GetDeviceCaps(hdc, _LOGPIXELSY)
                            zoom = min(dpi_max, dpi_x, dpi_y) / 72.0
                            pix = page.get_pixmap(
                                matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                            if not _draw_dib(hdc, page_w, page_h,
                                             pix.width, pix.height,
                                             _pixmap_to_bgr(pix), 24,
                                             None, _SRCCOPY):
                                return False, tr("StretchDIBits: ошибка вывода")
                        if _gdi32.EndPage(hdc) <= 0:
                            return False, tr("EndPage: ошибка драйвера")
                finally:
                    _gdi32.EndDoc(hdc)
            finally:
                doc.close()
        finally:
            _gdi32.DeleteDC(hdc)
    finally:
        if fonts is not None:
            fonts.cleanup()
        _winspool.ClosePrinter(h_printer)
    if warnings:
        return True, tr("отправлено (векторно; растром: {w})").format(
            w="; ".join(warnings[:3]))
    return True, tr("отправлено на печать (векторно)")
