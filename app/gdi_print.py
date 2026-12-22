"""Прямая печать PDF через Win32 GDI с собственным DEVMODE.

Нужна там, где SumatraPDF бессильна: размер и ориентация формы бумаги
драйвер берёт только из DEVMODE (плоттеры с рулоном — длинная сторона
поперёк рулона). DEVMODE передаётся при создании DC, поэтому прав
администратора и изменения настроек принтера не требуется.

Форма бумаги подбирается по размеру из списка форм драйвера
(DeviceCapabilities); если точного совпадения нет — передаются
DMPAPER_USER и явные размеры (плоттерные драйверы их принимают).
"""

import ctypes
import struct
from ctypes import wintypes

import numpy as np

from .i18n import tr

_winspool = ctypes.WinDLL("winspool.drv")
_gdi32 = ctypes.WinDLL("gdi32")

# GDI-хендлы 64-битные: без restype=c_void_p ctypes урезает их до int32,
# из-за чего на части систем HDC/HENHMETAFILE/HFONT «бьются» и вызовы молча
# возвращают 0 (например, белый лист при проигрывании EMF).
# Симметрично: функциям, принимающим хендлы, нужен argtypes c_void_p —
# иначе полный 64-битный хендл не влезает в конверсию по умолчанию
# (OverflowError: int too long to convert).
# ВАЖНО: ctypes.WinDLL(...) НЕ кэшируется между модулями — у каждого свой
# экземпляр gdi32 со своими сигнатурами. Поэтому таблица живёт здесь,
# в базовом модуле, а vector_print/print_preview импортируют готовый
# _gdi32 отсюда (иначе _draw_dib получал полный хендл через экземпляр
# без сигнатур — та самая ошибка «argument 1: OverflowError»).
_vp = ctypes.c_void_p
_ci = ctypes.c_int
_cu = ctypes.c_uint
_ws = ctypes.c_wchar_p
_GDI_SIGS = {
    "CreateDCW":        ([_ws, _ws, _ws, _vp], _vp),
    "CreateEnhMetaFileW": ([_vp, _ws, _vp, _ws], _vp),
    "CloseEnhMetaFile": ([_vp], _vp),
    "PlayEnhMetaFile":  ([_vp, _vp, _vp], _ci),
    "DeleteEnhMetaFile": ([_vp], _ci),
    "CreateFontW":      ([_ci] * 5 + [_cu] * 8 + [_ws], _vp),
    "CreateSolidBrush": ([_cu], _vp),
    "ExtCreatePen":     ([_cu, _cu, _vp, _cu, _vp], _vp),
    "GetStockObject":   ([_ci], _vp),
    "SelectObject":     ([_vp, _vp], _vp),
    "DeleteObject":     ([_vp], _ci),
    "DeleteDC":         ([_vp], _ci),
    "SaveDC":           ([_vp], _ci),
    "RestoreDC":        ([_vp, _ci], _ci),
    "GetDeviceCaps":    ([_vp, _ci], _ci),
    "StartDocW":        ([_vp, _vp], _ci),
    "EndDoc":           ([_vp], _ci),
    "AbortDoc":         ([_vp], _ci),
    "StartPage":        ([_vp], _ci),
    "EndPage":          ([_vp], _ci),
    "BeginPath":        ([_vp], _ci),
    "EndPath":          ([_vp], _ci),
    "CloseFigure":      ([_vp], _ci),
    "FillPath":         ([_vp], _ci),
    "StrokePath":       ([_vp], _ci),
    "StrokeAndFillPath": ([_vp], _ci),
    "SetBkMode":        ([_vp, _ci], _ci),
    "SetPolyFillMode":  ([_vp, _ci], _ci),
    "SetTextAlign":     ([_vp, _cu], _cu),
    "SetTextColor":     ([_vp, _cu], _cu),
    "SetGraphicsMode":  ([_vp, _ci], _ci),
    "SetWorldTransform": ([_vp, _vp], _ci),
    "ModifyWorldTransform": ([_vp, _vp, _cu], _ci),
    "IntersectClipRect": ([_vp, _ci, _ci, _ci, _ci], _ci),
    "MoveToEx":         ([_vp, _ci, _ci, _vp], _ci),
    "LineTo":           ([_vp, _ci, _ci], _ci),
    "PolyBezierTo":     ([_vp, _vp, _cu], _ci),
    "Rectangle":        ([_vp, _ci, _ci, _ci, _ci], _ci),
    "ExtTextOutW":      ([_vp, _ci, _ci, _cu, _vp, _ws, _cu, _vp], _ci),
    "StretchDIBits":    ([_vp, _ci, _ci, _ci, _ci, _ci, _ci, _ci, _ci,
                          _vp, _vp, _cu, _cu], _ci),
}
for _fn, (_args, _res) in _GDI_SIGS.items():
    _f = getattr(_gdi32, _fn)
    _f.argtypes = _args
    _f.restype = _res
_winspool.ClosePrinter.argtypes = [_vp]

# Поля DEVMODE (биты dmFields)
_DM_ORIENTATION = 0x00000001
_DM_PAPERSIZE = 0x00000002
_DM_PAPERLENGTH = 0x00000004
_DM_PAPERWIDTH = 0x00000008
_DM_COPIES = 0x00000100
_DM_COLOR = 0x00000800
_DM_DUPLEX = 0x00001000

_DUPLEX_TO_DM = {"none": 1, "long": 2, "short": 3}
_COLOR_TO_DM = {"mono": 1, "color": 2}

# GetDeviceCaps
_LOGPIXELSX = 88
_LOGPIXELSY = 90
_HORZRES = 8
_VERTRES = 10

_DIB_RGB_COLORS = 0
_SRCCOPY = 0x00CC0020
_SRCAND = 0x008800C6


def _split_k_planes(img):
    """RGB (h, w, 3) → (цветная плоскость, битовая маска чёрного).

    Нейтральные тёмные пиксели (R≈G≈B и темнее порога) выносятся в
    монохромную маску — драйвер печатает 1-битное изображение только
    чёрным тонером. В цветной плоскости нейтральные пиксели выбеливаются,
    чтобы драйвер не собирал из них чёрный из CMYK.
    """
    mx = img.max(axis=2).astype(np.int16)
    mn = img.min(axis=2).astype(np.int16)
    neutral = (mx - mn) <= 12
    dark = img.astype(np.int16).mean(axis=2) < 200
    content = neutral & dark
    color = img.copy()
    color[neutral] = 255
    return color, content


def _mask_to_1bpp(content):
    """bool (h, w) → (bytes, stride) 1-битного DIB: 0=чёрный, 1=белый."""
    h, w = content.shape
    stride = ((w + 31) // 32) * 4
    bits = np.ones((h, stride * 8), dtype=np.uint8)
    bits[:, :w] = np.where(content, 0, 1)
    packed = np.packbits(bits, axis=1)
    return packed.tobytes(), stride


class _PRINTER_DEFAULTS(ctypes.Structure):
    _fields_ = [("pDatatype", ctypes.c_wchar_p),
                ("pDevMode", ctypes.c_void_p),
                ("DesiredAccess", wintypes.DWORD)]


class _DOCINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_int),
                ("lpszDocName", ctypes.c_wchar_p),
                ("lpszOutput", ctypes.c_wchar_p),
                ("lpszDatatype", ctypes.c_wchar_p),
                ("fwType", wintypes.DWORD)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3)]


def _open_printer(name):
    h = ctypes.c_void_p()
    pd = _PRINTER_DEFAULTS(None, None, 0x08)  # PRINTER_ACCESS_USE
    if not _winspool.OpenPrinterW(name, ctypes.byref(h), ctypes.byref(pd)):
        raise RuntimeError(tr("Не удалось открыть принтер «{name}»").format(name=name))
    return h


def _get_devmode(h, name):
    """Текущий DEVMODE принтера (сырой буфер, как база для правок)."""
    size = _winspool.DocumentPropertiesW(0, h, name, None, None, 0)
    if size <= 0:
        raise RuntimeError(tr("DocumentProperties: не удалось получить размер DEVMODE"))
    buf = ctypes.create_string_buffer(size)
    rc = _winspool.DocumentPropertiesW(0, h, name, buf, None, 2)  # DM_OUT_BUFFER
    if rc < 0:
        raise RuntimeError(tr("DocumentProperties: не удалось получить DEVMODE"))
    return buf


def get_printer_forms(printer_name):
    """Формы драйвера: [(paper_id, имя, w_mm, h_mm)]."""
    DC_PAPERS = 2
    DC_PAPERNAMES = 16
    DC_PAPERSIZE = 3
    n = _winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERS,
                                      None, None)
    if n <= 0:
        return []
    ids = (wintypes.WORD * n)()
    _winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERS, ids, None)
    names_buf = ctypes.create_unicode_buffer(64 * n)
    _winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERNAMES,
                                  names_buf, None)
    sizes = (wintypes.POINT * n)()
    _winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERSIZE, sizes, None)
    forms = []
    for i in range(n):
        name = names_buf[i * 64:(i + 1) * 64].split("\x00")[0].strip()
        w, h = sizes[i].x / 10.0, sizes[i].y / 10.0
        if name and w > 0 and h > 0:
            forms.append((int(ids[i]), name, round(w, 1), round(h, 1)))
    return forms


def _find_form_id(forms, w_mm, h_mm, tol=1.5):
    """ID формы с размерами w×h мм (без учёта ориентации)."""
    for pid, _name, fw, fh in forms:
        if abs(fw - w_mm) <= tol and abs(fh - h_mm) <= tol:
            return pid
    return None


# Смещения полей в DEVMODEW (dmDeviceName = 32 WCHAR = 64 байта)
_OFF_FIELDS = 72
_OFF_ORIENTATION = 76
_OFF_PAPERSIZE = 78
_OFF_PAPERLENGTH = 80
_OFF_PAPERWIDTH = 82
_OFF_COPIES = 86
_OFF_COLOR = 92
_OFF_DUPLEX = 94
_OFF_ICMMETHOD = 188

_DM_ICMMETHOD = 0x00800000
_DMICMMETHOD_NONE = 1


def _patch_devmode(buf, form_id, paper_mm, copies, duplex, color,
                   icm_off=False):
    fields = struct.unpack_from("<I", buf, _OFF_FIELDS)[0]
    if icm_off:
        # Отключить цветокоррекцию драйвера: чёрный растр уходит как
        # чистый K-тонер (иначе ICM собирает «богатый чёрный» из CMYK)
        struct.pack_into("<I", buf, _OFF_ICMMETHOD, _DMICMMETHOD_NONE)
        fields |= _DM_ICMMETHOD
    # Ориентация всегда «книжная»: лист уже собран в нужных габаритах,
    # форма (ширина × длина) передаётся как есть.
    struct.pack_into("<h", buf, _OFF_ORIENTATION, 1)
    fields |= _DM_ORIENTATION
    if form_id is not None:
        struct.pack_into("<h", buf, _OFF_PAPERSIZE, form_id)
        fields |= _DM_PAPERSIZE
    else:
        # формы нет в списке драйвера — передаём произвольный размер
        struct.pack_into("<h", buf, _OFF_PAPERSIZE, 0)  # DMPAPER_USER
        struct.pack_into("<h", buf, _OFF_PAPERWIDTH,
                         int(round(paper_mm[0] * 10)))
        struct.pack_into("<h", buf, _OFF_PAPERLENGTH,
                         int(round(paper_mm[1] * 10)))
        fields |= _DM_PAPERSIZE | _DM_PAPERWIDTH | _DM_PAPERLENGTH
    if copies:
        struct.pack_into("<h", buf, _OFF_COPIES, copies)
        fields |= _DM_COPIES
    if duplex in _DUPLEX_TO_DM:
        struct.pack_into("<h", buf, _OFF_DUPLEX, _DUPLEX_TO_DM[duplex])
        fields |= _DM_DUPLEX
    if color in _COLOR_TO_DM:
        struct.pack_into("<h", buf, _OFF_COLOR, _COLOR_TO_DM[color])
        fields |= _DM_COLOR
    struct.pack_into("<I", buf, _OFF_FIELDS, fields)


def _rgb_to_bgr_bytes(img):
    """RGB (h, w, 3) → bytes BGR24, строки выровнены до 4 байт."""
    bgr = img[:, :, ::-1]
    row_bytes = img.shape[1] * 3
    stride = (row_bytes + 3) & ~3   # строки DIB выровнены до 4 БАЙТ
    bgr = bgr.reshape(img.shape[0], row_bytes)
    if stride != row_bytes:
        # паддинг — в БАЙТАХ; неверный шаг строки даёт диагональный сдвиг
        # изображения по всей высоте
        padded = np.zeros((img.shape[0], stride), dtype=np.uint8)
        padded[:, :row_bytes] = bgr
        bgr = padded
    return bgr.tobytes()


def _pixmap_to_bgr(pix):
    """PyMuPDF Pixmap (RGB/RGBA) → bytes BGR24, строки выровнены до 4 байт."""
    img = np.frombuffer(pix.samples, dtype=np.uint8)
    img = img.reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    return _rgb_to_bgr_bytes(img)


def _draw_dib(hdc, page_w, page_h, w, h, data, bpp, palette, rop):
    """StretchDIBits на всю страницу. palette — (цвет0, цвет1) для 1 бит."""
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h      # сверху вниз
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = bpp
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    if palette:
        bmi.bmiColors[0] = palette[0]
        bmi.bmiColors[1] = palette[1]
    res = _gdi32.StretchDIBits(hdc, 0, 0, page_w, page_h, 0, 0, w, h,
                               data, ctypes.byref(bmi),
                               _DIB_RGB_COLORS, rop)
    return res not in (0, -1)


def print_pdf_gdi(printer_name, pdf_path, job, paper_mm, dpi_max=300,
                  doc_name="PDF Print Router", devmode_base=None,
                  icm_off=False, k_overlay=False, output_file=None):
    """Печать PDF через GDI с явным DEVMODE.

    paper_mm — (ширина, длина) листа в мм, как подаётся в принтер
    (для альбомного листа ширина > длины). Контент в PDF должен быть
    уже собран под эти габариты. devmode_base — DEVMODE, сохранённый
    в задании диалогом «Свойства» (свои настройки драйвера у каждого
    задания); если None — берётся DEVMODE по умолчанию принтера.
    Возвращает (ok, сообщение).
    """
    import pymupdf

    h_printer = _open_printer(printer_name)
    try:
        if devmode_base:
            buf = ctypes.create_string_buffer(bytes(devmode_base),
                                              len(devmode_base))
        else:
            buf = _get_devmode(h_printer, printer_name)
        forms = get_printer_forms(printer_name)
        form_id = _find_form_id(forms, paper_mm[0], paper_mm[1])
        # Копии уже размножены в самом PDF комплектами 1..N —
        # драйверу передаём одну копию (порядок «123, 123»).
        _patch_devmode(buf, form_id, paper_mm, 1,
                       job.duplex, None if job.color == "auto" else job.color,
                       icm_off=icm_off)

        hdc = _gdi32.CreateDCW("WINSPOOL", printer_name, None, buf)
        if not hdc:
            return False, tr("CreateDCW: драйвер отклонил настройки бумаги")
        try:
            dpi_x = _gdi32.GetDeviceCaps(hdc, _LOGPIXELSX)
            dpi_y = _gdi32.GetDeviceCaps(hdc, _LOGPIXELSY)
            page_w = _gdi32.GetDeviceCaps(hdc, _HORZRES)
            page_h = _gdi32.GetDeviceCaps(hdc, _VERTRES)
            if dpi_x <= 0 or page_w <= 0 or page_h <= 0:
                return False, tr("драйвер вернул некорректные параметры страницы")

            doc = pymupdf.open(pdf_path)
            try:
                di = _DOCINFO(ctypes.sizeof(_DOCINFO), doc_name, output_file,
                              None, 0)
                if _gdi32.StartDocW(hdc, ctypes.byref(di)) <= 0:
                    return False, tr("StartDoc: задание не создано")
                try:
                    for page in doc:
                        zoom = min(dpi_max, dpi_x, dpi_y) / 72.0
                        pix = page.get_pixmap(
                            matrix=pymupdf.Matrix(zoom, zoom), alpha=False)

                        if _gdi32.StartPage(hdc) <= 0:
                            return False, tr("StartPage: ошибка драйвера")
                        if k_overlay:
                            # Две плоскости: цветная (24 бит) + монохромная
                            # маска чёрного (1 бит) поверх через SRCAND —
                            # драйвер печатает маску только чёрным тонером
                            img = np.frombuffer(pix.samples, dtype=np.uint8)
                            img = img.reshape(pix.height, pix.width, pix.n)
                            if pix.n == 4:
                                img = img[:, :, :3]
                            color, content = _split_k_planes(img)
                            ok = _draw_dib(hdc, page_w, page_h,
                                           pix.width, pix.height,
                                           _rgb_to_bgr_bytes(color), 24,
                                           None, _SRCCOPY)
                            if ok:
                                mdata, _ = _mask_to_1bpp(content)
                                ok = _draw_dib(hdc, page_w, page_h,
                                               pix.width, pix.height,
                                               mdata, 1, (0, 0xFFFFFF),
                                               _SRCAND)
                            if not ok:
                                return False, tr("StretchDIBits: ошибка вывода")
                        else:
                            ok = _draw_dib(hdc, page_w, page_h,
                                           pix.width, pix.height,
                                           _pixmap_to_bgr(pix), 24,
                                           None, _SRCCOPY)
                            if not ok:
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
        _winspool.ClosePrinter(h_printer)
    return True, tr("отправлено на печать (GDI)")
