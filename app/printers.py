"""Принтеры Windows и печать через SumatraPDF CLI."""

import ctypes
import ctypes.wintypes
import json
import os
import shutil
import subprocess
import sys

from .jobs import DUPLEX_TO_SUMATRA

IS_WINDOWS = sys.platform.startswith("win")

SUMATRA_CANDIDATES = [
    os.environ.get("SUMATRA_PDF", ""),
    r"C:\Program Files\SumatraPDF\SumatraPDF.exe",
    r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\SumatraPDF\SumatraPDF.exe"),
]

# Стандартные форматы для передачи в драйвер (имена Windows)
WINDOWS_PAPER_NAMES = {
    "A0": "A0", "A1": "A1", "A2": "A2", "A3": "A3", "A4": "A4",
    "A5": "A5", "A6": "A6", "Letter": "Letter", "Legal": "Legal",
    "Tabloid": "Tabloid",
}


# ---------- свойства драйвера принтера (как «Свойства» в Foxit Reader) ----------

# Биты полей DEVMODE
_DM_ORIENTATION = 0x00000001
_DM_PAPERSIZE = 0x00000002
_DM_PAPERLENGTH = 0x00000004
_DM_PAPERWIDTH = 0x00000008
_DM_COPIES = 0x00000100
_DM_COLOR = 0x00000800
_DM_DUPLEX = 0x00001000
# Режимы DocumentPropertiesW
_DM_IN_BUFFER = 0x08
_DM_IN_PROMPT = 0x04
_DM_OUT_BUFFER = 0x02
_IDOK = 1

_DUPLEX_FROM_DEVMODE = {1: "none", 2: "long", 3: "short"}
_COLOR_FROM_DEVMODE = {1: "mono", 2: "color"}


_winspool_dll = None


def _winspool():
    global _winspool_dll
    if _winspool_dll is None:
        _winspool_dll = ctypes.WinDLL("winspool.drv")
    return _winspool_dll


class _PRINTER_DEFAULTS(ctypes.Structure):
    _fields_ = [("pDatatype", ctypes.c_wchar_p),
                ("pDevMode", ctypes.c_void_p),
                ("DesiredAccess", ctypes.wintypes.DWORD)]


# Смещения полей в DEVMODEW (dmDeviceName = 32 WCHAR = 64 байта)
_OFF_FIELDS = 72
_OFF_ORIENTATION = 76
_OFF_PAPERSIZE = 78
_OFF_PAPERLENGTH = 80
_OFF_PAPERWIDTH = 82
_OFF_COPIES = 86
_OFF_COLOR = 92
_OFF_DUPLEX = 94


def printer_properties_dialog(hwnd, printer_name, devmode=None):
    """Открывает диалог свойств драйвера принтера (как кнопка «Свойства» в Foxit).

    devmode — DEVMODE, сохранённый в задании ранее: диалог откроется
    с настройками этого задания, а не с умолчаниями принтера. Так у
    каждого задания свои настройки драйвера, даже если несколько
    заданий печатаются на один принтер (например, A3 и A4).

    При OK возвращает dict: devmode (байты — сохранить в задании),
    paper_mm, orientation, copies, duplex, color, custom_form.
    None — отмена или ошибка.
    """
    if not IS_WINDOWS:
        return None
    import ctypes
    import struct
    ws = _winspool()
    h = ctypes.c_void_p()
    pd = _PRINTER_DEFAULTS(None, None, 0x08)  # PRINTER_ACCESS_USE
    if not ws.OpenPrinterW(printer_name, ctypes.byref(h), ctypes.byref(pd)):
        return None
    try:
        if devmode:
            buf = ctypes.create_string_buffer(bytes(devmode), len(devmode))
        else:
            size = ws.DocumentPropertiesW(0, h, printer_name, None, None, 0)
            if size <= 0:
                return None
            buf = ctypes.create_string_buffer(size)
            rc = ws.DocumentPropertiesW(0, h, printer_name, buf, None,
                                        _DM_OUT_BUFFER)
            if rc < 0:
                return None
        rc = ws.DocumentPropertiesW(int(hwnd), h, printer_name, buf, buf,
                                    _DM_IN_BUFFER | _DM_IN_PROMPT
                                    | _DM_OUT_BUFFER)
        if rc != _IDOK:
            return None
        raw = buf.raw
        fields = struct.unpack_from("<I", raw, _OFF_FIELDS)[0]
        out = {"devmode": raw}
        if (fields & _DM_PAPERWIDTH) and (fields & _DM_PAPERLENGTH):
            # PaperWidth/PaperLength — в десятых долях миллиметра
            pw = struct.unpack_from("<h", raw, _OFF_PAPERWIDTH)[0]
            pl = struct.unpack_from("<h", raw, _OFF_PAPERLENGTH)[0]
            out["paper_mm"] = (pw / 10.0, pl / 10.0)
            if fields & _DM_PAPERSIZE:
                ps = struct.unpack_from("<h", raw, _OFF_PAPERSIZE)[0]
                if ps >= 0x100:
                    # 0x100+ — пользовательская форма сервера печати
                    out["custom_form"] = True
        if fields & _DM_ORIENTATION:
            o = struct.unpack_from("<h", raw, _OFF_ORIENTATION)[0]
            out["orientation"] = "landscape" if o == 2 else "portrait"
        if fields & _DM_COPIES:
            c = struct.unpack_from("<h", raw, _OFF_COPIES)[0]
            if c > 1:
                out["copies"] = c
        if fields & _DM_DUPLEX:
            d = struct.unpack_from("<h", raw, _OFF_DUPLEX)[0]
            out["duplex"] = _DUPLEX_FROM_DEVMODE.get(d)
        if fields & _DM_COLOR:
            c = struct.unpack_from("<h", raw, _OFF_COLOR)[0]
            out["color"] = _COLOR_FROM_DEVMODE.get(c)
        return out
    except Exception:
        return None
    finally:
        ws.ClosePrinter(h)


def get_printer_papers(printer_name):
    """Список форматов бумаги, поддерживаемых драйвером: [(имя, w_mm, h_mm)]."""
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes

    DC_PAPERNAMES = 16
    DC_PAPERSIZE = 3
    winspool = ctypes.WinDLL("winspool.drv")
    n = winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERNAMES,
                                     None, None)
    if n <= 0:
        return []
    names_buf = ctypes.create_unicode_buffer(64 * n)
    if winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERNAMES,
                                    names_buf, None) <= 0:
        return []
    sizes = (wintypes.POINT * n)()
    winspool.DeviceCapabilitiesW(printer_name, None, DC_PAPERSIZE, sizes, None)
    papers = []
    for i in range(n):
        name = names_buf[i * 64:(i + 1) * 64].split("\x00")[0].strip()
        # POINT в 0.1 мм
        w, h = sizes[i].x / 10.0, sizes[i].y / 10.0
        if name and w > 0 and h > 0:
            papers.append((name, round(w, 1), round(h, 1)))
    return papers


def list_printers():
    """Список имён принтеров. На Windows: win32print, запасной вариант — PowerShell."""
    if not IS_WINDOWS:
        return []
    try:
        import win32print
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        return sorted(p[2] for p in win32print.EnumPrinters(flags))
    except ImportError:
        pass
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Printer | Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=30)
        return sorted(l.strip() for l in out.stdout.splitlines() if l.strip())
    except Exception:
        return []


def default_printer():
    if not IS_WINDOWS:
        return ""
    try:
        import win32print
        return win32print.GetDefaultPrinter()
    except Exception:
        return ""


def find_sumatra(configured=None):
    if configured and os.path.isfile(configured):
        return configured
    exe = shutil.which("SumatraPDF.exe") or shutil.which("sumatrapdf")
    if exe:
        return exe
    for path in SUMATRA_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    return None


def sumatra_settings_string(job, resolved_orientation):
    parts = []
    paper = WINDOWS_PAPER_NAMES.get(job.paper)
    if paper:
        parts.append(f"paper={paper}")
    elif job.paper_mm and job.paper_mm[0] > 0 and job.paper_mm[1] > 0:
        # Нестандартный/пользовательский формат — передаём размер напрямую
        # (SumatraPDF 3.2+ понимает paper=<ширина>x<высота><единицы>).
        w, h = job.paper_mm
        parts.append(f"paper={w:g}x{h:g}mm")
    # Страницы уже собраны точно под формат и повёрнуты как надо —
    # запрещаем Sumatra её авто-поворот и масштабные сюрпризы.
    parts.append("fit")
    parts.append("disable-auto-rotation")
    parts.append(resolved_orientation)
    parts.append(DUPLEX_TO_SUMATRA[job.duplex])
    # Копии размножены в самом PDF (build_job_pdf) комплектами 1..N —
    # драйверу передаём одну копию, порядок «123, 123» гарантирован.
    if job.color == "mono":
        parts.append("monochrome")
    elif job.color == "color":
        parts.append("color")
    return ",".join(parts)


def print_job(sumatra_path, pdf_path, job, resolved_orientation, dry_run=False):
    """Отправляет задание на печать. Возвращает (ok, сообщение)."""
    from .i18n import tr
    if not job.printer:
        return False, tr("не выбран принтер")
    cmd = [sumatra_path, "-print-to", job.printer,
           "-print-settings", sumatra_settings_string(job, resolved_orientation),
           "-silent", "-exit-on-print", pdf_path]
    if dry_run:
        return True, "dry-run: " + subprocess.list2cmdline(cmd)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, tr("таймаут (принтер не отвечает?)")
    if res.returncode == 0:
        return True, tr("отправлено на печать")
    return False, tr("код {code}: {out}").format(
        code=res.returncode, out=(res.stdout + res.stderr).strip())


def job_to_manifest_entry(job, resolved_orientation, file_name):
    return {
        "file": file_name, "name": job.name, "printer": job.printer,
        "paper": WINDOWS_PAPER_NAMES.get(job.paper),
        "paper_mm": list(job.paper_mm),
        "orientation": resolved_orientation,
        "duplex": DUPLEX_TO_SUMATRA[job.duplex],
        # копии уже размножены в экспортированном PDF — печатать в 1 экз.
        "copies": 1, "color": job.color,
        "pages_out": len(job.pages) * max(1, job.copies),
    }


def save_manifest(path, source_name, entries):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"source": source_name, "jobs": entries}, f,
                  ensure_ascii=False, indent=2)
