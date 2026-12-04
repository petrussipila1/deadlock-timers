"""Per-pixel-alpha window content via Win32 UpdateLayeredWindow.

Takes a PIL RGBA image and pushes it to a WS_EX_LAYERED window: rounded corners,
soft shadows and real translucency, which Tk widgets cannot draw. The window stays
click-through and no-activate (styles are set by overlay.py).
"""
import ctypes
import ctypes.wintypes as wt

import numpy as np

ULW_ALPHA, AC_SRC_OVER, AC_SRC_ALPHA = 0x2, 0x0, 0x1
BI_RGB, DIB_RGB_COLORS = 0, 0


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def premultiplied_bgra(img):
    """PIL RGBA -> premultiplied BGRA bytes (what ULW_ALPHA requires)."""
    a = np.asarray(img.convert("RGBA"), dtype=np.uint16)
    alpha = a[..., 3:4]
    rgb = (a[..., :3] * alpha + 127) // 255
    out = np.empty(a.shape, dtype=np.uint8)
    out[..., 0], out[..., 1], out[..., 2] = rgb[..., 2], rgb[..., 1], rgb[..., 0]
    out[..., 3] = alpha[..., 0]
    return out.tobytes()


class LayeredSurface:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        u.GetDC.restype = wt.HDC
        u.GetDC.argtypes = [wt.HWND]
        u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        u.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
                                          wt.HDC, ctypes.POINTER(wt.POINT), wt.DWORD,
                                          ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
        g.CreateCompatibleDC.restype = wt.HDC
        g.CreateCompatibleDC.argtypes = [wt.HDC]
        g.CreateDIBSection.restype = wt.HBITMAP
        g.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wt.HANDLE, wt.DWORD]
        g.SelectObject.restype = wt.HGDIOBJ
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        g.DeleteDC.argtypes = [wt.HDC]
        self.u, self.g = u, g

    def show(self, img, x, y, opacity=255):
        """Push an RGBA image to the window at screen (x, y). Returns True on success."""
        w, h = img.size
        data = premultiplied_bgra(img)
        u, g = self.u, self.g
        screen = u.GetDC(None)
        mem = g.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, BI_RGB, 0, 0, 0, 0, 0)  # top-down
        bits = ctypes.c_void_p()
        hbmp = g.CreateDIBSection(screen, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        ok = False
        try:
            if hbmp and bits.value:
                ctypes.memmove(bits, data, len(data))
                old = g.SelectObject(mem, hbmp)
                blend = BLENDFUNCTION(AC_SRC_OVER, 0, max(0, min(255, int(opacity))), AC_SRC_ALPHA)
                ok = bool(u.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wt.POINT(x, y)),
                                                ctypes.byref(wt.SIZE(w, h)), mem, ctypes.byref(wt.POINT(0, 0)),
                                                0, ctypes.byref(blend), ULW_ALPHA))
                g.SelectObject(mem, old)
        finally:
            if hbmp:
                g.DeleteObject(hbmp)
            g.DeleteDC(mem)
            u.ReleaseDC(None, screen)
        return ok
