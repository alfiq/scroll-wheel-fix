"""Filtro de rueda para Windows: bloquea saltos al revés de un encoder gastado.
Si giras en una dirección y llega un evento contrario, se descarta.
Un cambio de dirección real se acepta tras N eventos seguidos o tras una pausa.

Modo calibración: alternas arriba/abajo y una optimización bayesiana
(proceso gaussiano + mejora esperada) busca los mejores parámetros.
Al detener, muestra un mapa: azul = menos errores, rojo = más errores.

Requiere: Python 3 y numpy (pip install numpy)
Ejecutar:  python filtro_rueda.py
"""
import ctypes
import threading
import time
import tkinter as tk
from ctypes import wintypes
from math import erf, sqrt, pi, exp

import numpy as np

import json
import os
import sys


def carpeta_app():
    """Carpeta del .exe (o del .py si se corre con Python)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def cargar_config(nombre, defecto):
    try:
        with open(os.path.join(carpeta_app(), nombre), encoding="utf-8") as fh:
            return {**defecto, **json.load(fh)}
    except Exception:
        return dict(defecto)


def guardar_config(nombre, datos):
    try:
        with open(os.path.join(carpeta_app(), nombre), "w", encoding="utf-8") as fh:
            json.dump(datos, fh, indent=2)
    except Exception:
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
WM_MOUSEWHEEL = 0x020A
WM_QUIT = 0x0012
LRESULT = ctypes.c_ssize_t

# Espacio de búsqueda
VMIN, VMAX, VPASO = 0, 1000, 25
CMIN, CMAX = 2, 8
NOTCHES_FASE = 25        # muescas correctas por fase de calibración
PESO_PERDIDO = 0.5       # castigo por bloquear un evento bueno (vs dejar pasar uno malo)
BG = "#f4f4f6"
CONFIG = "filtro_rueda_v1_config.json"


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


# ---------------------------------------------------------------- lógica del filtro
class Logica:
    """Algoritmo puro del filtro (se usa en vivo y para simular en calibración)."""

    def __init__(self, ventana_ms, confirmar):
        self.ventana_ms = ventana_ms
        self.confirmar = confirmar
        self.dir = 0
        self.ultimo = -1e9
        self.contrarios = 0

    def decidir(self, d, ahora):
        if d == self.dir:
            self.contrarios = 0
            self.ultimo = ahora
            return True
        if self.dir == 0 or ahora - self.ultimo > self.ventana_ms:
            self.dir, self.contrarios, self.ultimo = d, 0, ahora
            return True
        self.contrarios += 1
        if self.contrarios >= self.confirmar:
            self.dir, self.contrarios, self.ultimo = d, 0, ahora
            return True
        return False


def costo(eventos, ventana_ms, confirmar):
    """% de error: eventos malos que pasan + PESO_PERDIDO * buenos bloqueados."""
    if not eventos:
        return 0.0
    lg = Logica(ventana_ms, confirmar)
    malos = perdidos = 0
    for t, d, esperado in eventos:
        paso = lg.decidir(d, t)
        if paso and d != esperado:
            malos += 1
        elif not paso and d == esperado:
            perdidos += 1
    return 100 * (malos + PESO_PERDIDO * perdidos) / len(eventos)


# ---------------------------------------------------------------- optimización bayesiana
class Bayes:
    """Proceso gaussiano (kernel RBF) + Expected Improvement sobre una rejilla."""

    def __init__(self):
        vs = np.arange(VMIN, VMAX + 1, VPASO)
        cs = np.arange(CMIN, CMAX + 1)
        self.vs, self.cs = vs, cs
        self.grid = np.array([(v, c) for c in cs for v in vs], dtype=float)
        self.X = []                     # puntos probados (v, c)
        self.rng = np.random.default_rng()

    def _norm(self, P):
        P = np.atleast_2d(P)
        return np.column_stack([(P[:, 0] - VMIN) / (VMAX - VMIN),
                                (P[:, 1] - CMIN) / (CMAX - CMIN)])

    def _k(self, A, B, ls=0.22):
        d = ((A[:, None, :] - B[None, :, :]) ** 2).sum(-1)
        return np.exp(-0.5 * d / ls ** 2)

    def posterior(self, y):
        X = self._norm(np.array(self.X))
        G = self._norm(self.grid)
        y = np.asarray(y, float)
        mu0, sd0 = y.mean(), y.std() or 1.0
        yn = (y - mu0) / sd0
        K = self._k(X, X) + 1e-4 * np.eye(len(X))
        Ks = self._k(G, X)
        L = np.linalg.cholesky(K)
        a = np.linalg.solve(L.T, np.linalg.solve(L, yn))
        mu = Ks @ a
        v = np.linalg.solve(L, Ks.T)
        var = np.clip(1 - (v ** 2).sum(0), 1e-9, None)
        return mu * sd0 + mu0, np.sqrt(var) * sd0

    def siguiente(self, y):
        """Próximo punto a probar."""
        probados = {tuple(p) for p in self.X}
        if len(self.X) < 5:                       # arranque aleatorio
            libres = [g for g in self.grid if tuple(g) not in probados]
            return libres[self.rng.integers(len(libres))]
        mu, sd = self.posterior(y)
        best = min(y)
        z = (best - mu) / sd
        cdf = 0.5 * (1 + np.vectorize(erf)(z / sqrt(2)))
        pdf = np.exp(-0.5 * z ** 2) / sqrt(2 * pi)
        ei = (best - mu) * cdf + sd * pdf
        for i, g in enumerate(self.grid):
            if tuple(g) in probados:
                ei[i] = -1
        return self.grid[int(np.argmax(ei))]


# ---------------------------------------------------------------- hook de Windows
class Filtro:
    def __init__(self):
        self.activo = True
        self.lg = Logica(800, 4)
        self.pasados = 0
        self.bloqueados = 0
        self.grabando = None       # lista de (t, d) durante calibración
        self.hook = None
        self.tid = None
        self._proc = HOOKPROC(self._callback)

    def _callback(self, n, wparam, lparam):
        if n == 0 and wparam == WM_MOUSEWHEEL:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
            if delta:
                d = 1 if delta > 0 else -1
                ahora = time.perf_counter() * 1000
                if self.grabando is not None:
                    self.grabando.append((ahora, d))
                elif self.activo:
                    if self.lg.decidir(d, ahora):
                        self.pasados += 1
                    else:
                        self.bloqueados += 1
                        return 1   # tragar el evento
        return user32.CallNextHookEx(self.hook, n, wparam, lparam)

    def iniciar(self):
        def loop():
            self.tid = kernel32.GetCurrentThreadId()
            self.hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc,
                                                 kernel32.GetModuleHandleW(None), 0)
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
            user32.UnhookWindowsHookEx(self.hook)
        threading.Thread(target=loop, daemon=True).start()

    def detener(self):
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)


# ---------------------------------------------------------------- calibración
class Calibracion:
    def __init__(self, app):
        self.app = app
        self.f = app.f
        self.bayes = Bayes()
        self.eventos = []          # (t, d, esperado)
        self.crudos = []
        self.f.grabando = self.crudos
        self.esperado = 1
        self.fase = 1
        self.buenos_fase = 0
        self.leidos = 0
        self.mejor = None
        self.activa = True

        w = self.win = tk.Toplevel(app.root)
        w.title("Calibración")
        w.geometry("420x380")
        w.configure(bg=BG)
        w.protocol("WM_DELETE_WINDOW", self.detener)
        self.flecha = tk.Label(w, font=("Segoe UI", 64, "bold"), bg=BG)
        self.flecha.pack(pady=(10, 0))
        self.orden = tk.Label(w, font=("Segoe UI", 15, "bold"), bg=BG)
        self.orden.pack()
        self.barra = tk.Canvas(w, width=340, height=16, bg="#ddd", highlightthickness=0)
        self.barra.pack(pady=8)
        self.info = tk.Label(w, font=("Consolas", 10), bg=BG, justify="left")
        self.info.pack(pady=6)
        tk.Button(w, text="Detener y ver resultado", font=("Segoe UI", 11, "bold"),
                  bg="#c33", fg="white", relief="flat",
                  command=self.detener).pack(pady=10)
        self.pintar()
        self.tick()

    def pintar(self):
        arriba = self.esperado == 1
        self.flecha.config(text="▲" if arriba else "▼", fg="#2e6ee0" if arriba else "#e07a2e")
        self.orden.config(text=f"Fase {self.fase}: gira hacia {'ARRIBA' if arriba else 'ABAJO'}")
        self.barra.delete("all")
        self.barra.create_rectangle(0, 0, 340 * self.buenos_fase / NOTCHES_FASE, 16,
                                    fill="#2e9e5b", width=0)
        txt = f"Eventos grabados: {len(self.eventos)}\nPruebas bayesianas: {len(self.bayes.X)}\n"
        if self.mejor:
            v, c, y = self.mejor
            sin = self.sin_filtro()
            txt += (f"Mejor hasta ahora: pausa {v} ms, confirmar {c}\n"
                    f"Error: {y:.1f} %  (sin filtro: {sin:.1f} %)")
        else:
            txt += "Termina la primera fase para empezar a optimizar."
        self.info.config(text=txt)

    def sin_filtro(self):
        if not self.eventos:
            return 0
        return 100 * sum(1 for _, d, e in self.eventos if d != e) / len(self.eventos)

    def tick(self):
        if not self.activa:
            return
        nuevos = self.crudos[self.leidos:]
        self.leidos += len(nuevos)
        cambio = False
        for t, d in nuevos:
            self.eventos.append((t, d, self.esperado))
            if d == self.esperado:
                self.buenos_fase += 1
            if self.buenos_fase >= NOTCHES_FASE:
                self.esperado *= -1
                self.fase += 1
                self.buenos_fase = 0
                cambio = True
        if cambio:
            self.optimizar(6)
        if nuevos:
            self.pintar()
        self.win.after(50, self.tick)

    def ys(self):
        return [costo(self.eventos, int(v), int(c)) for v, c in self.bayes.X]

    def optimizar(self, n):
        for _ in range(n):
            y = self.ys() if self.bayes.X else []
            self.bayes.X.append(tuple(self.bayes.siguiente(y)))
        y = self.ys()
        i = int(np.argmin(y))
        v, c = self.bayes.X[i]
        self.mejor = (int(v), int(c), y[i])

    def detener(self):
        self.activa = False
        self.f.grabando = None
        self.win.destroy()
        if len(self.eventos) < 10:
            self.app.root.after(10, lambda: tk.messagebox.showinfo(
                "Calibración", "Muy pocos datos. Completa al menos una fase arriba y una abajo."))
            return
        self.optimizar(10)
        self.app.aplicar(self.mejor[0], self.mejor[1])
        Mapa(self.app.root, self)


class Mapa:
    """Mapa de calor del error estimado por el proceso gaussiano."""

    def __init__(self, root, cal):
        b = cal.bayes
        y = cal.ys()
        mu, _ = b.posterior(y)
        nv, nc = len(b.vs), len(b.cs)
        M = mu.reshape(nc, nv)
        lo, hi = M.min(), M.max()

        cw, ch, x0, y0 = 16, 44, 70, 40
        W, H = x0 + nv * cw + 120, y0 + nc * ch + 80
        w = tk.Toplevel(root)
        w.title("Resultado de la calibración")
        w.configure(bg=BG)
        cv = tk.Canvas(w, width=W, height=H, bg=BG, highlightthickness=0)
        cv.pack(padx=10, pady=10)

        def color(val):
            t = 0 if hi == lo else (val - lo) / (hi - lo)
            # azul (0) -> blanco (0.5) -> rojo (1)
            if t < 0.5:
                k = t / 0.5
                r, g, bl = int(40 + 215 * k), int(90 + 165 * k), 230 + int(25 * k)
            else:
                k = (t - 0.5) / 0.5
                r, g, bl = 255 - int(25 * k), int(255 - 205 * k), int(255 - 205 * k)
            return f"#{r:02x}{g:02x}{bl:02x}"

        cv.create_text(x0, 18, anchor="w", font=("Segoe UI", 12, "bold"),
                       text="Error estimado  (azul = menos errores, rojo = más)")
        for j, c in enumerate(b.cs):
            yy = y0 + (nc - 1 - j) * ch
            cv.create_text(x0 - 8, yy + ch / 2, anchor="e", text=str(c), font=("Segoe UI", 9))
            for i in range(nv):
                cv.create_rectangle(x0 + i * cw, yy, x0 + (i + 1) * cw, yy + ch,
                                    fill=color(M[j, i]), outline="")
        for i, v in enumerate(b.vs):
            if v % 200 == 0:
                cv.create_text(x0 + i * cw + cw / 2, y0 + nc * ch + 12,
                               text=str(v), font=("Segoe UI", 8))
        cv.create_text(x0 + nv * cw / 2, y0 + nc * ch + 32,
                       text="Pausa para aceptar otra dirección (ms)", font=("Segoe UI", 9))
        cv.create_text(20, y0 + nc * ch / 2, text="Confirmar", angle=90, font=("Segoe UI", 9))

        def pos(v, c):
            return (x0 + (v - VMIN) / VPASO * cw + cw / 2,
                    y0 + (CMAX - c) * ch + ch / 2)

        for v, c in b.X:
            px, py = pos(v, c)
            cv.create_oval(px - 3, py - 3, px + 3, py + 3, fill="black", outline="")
        bv, bc, by = cal.mejor
        px, py = pos(bv, bc)
        cv.create_text(px, py, text="★", font=("Segoe UI", 18, "bold"), fill="#111")

        # barra de escala
        lx = x0 + nv * cw + 30
        for k in range(100):
            cv.create_rectangle(lx, y0 + nc * ch * (1 - (k + 1) / 100), lx + 16,
                                y0 + nc * ch * (1 - k / 100),
                                fill=color(lo + (hi - lo) * k / 100), outline="")
        cv.create_text(lx + 22, y0, anchor="nw", text=f"{hi:.1f} %", font=("Segoe UI", 8))
        cv.create_text(lx + 22, y0 + nc * ch, anchor="sw", text=f"{lo:.1f} %", font=("Segoe UI", 8))

        tk.Label(w, bg=BG, font=("Segoe UI", 10), justify="left",
                 text=f"★ Mejor: pausa {bv} ms, confirmar {bc}  →  error {by:.1f} % "
                      f"(sin filtro {cal.sin_filtro():.1f} %).  Puntos negros = pruebas.\n"
                      f"Ya quedó aplicado al filtro.").pack(pady=(0, 10))


# ---------------------------------------------------------------- ventana principal
class App:
    def __init__(self, root):
        self.f = Filtro()
        self.f.iniciar()
        self.root = root
        root.title("Filtro de rueda")
        root.geometry("390x400")
        root.configure(bg=BG)
        root.resizable(False, False)
        f = ("Segoe UI", 10)

        tk.Label(root, text="Filtro de rueda", font=("Segoe UI", 16, "bold"),
                 bg=BG).pack(pady=(14, 4))
        self.estado = tk.Button(root, font=("Segoe UI", 11, "bold"), width=16,
                                relief="flat", fg="white", command=self.toggle)
        self.estado.pack(pady=6)

        tk.Label(root, text="Pausa para aceptar otra dirección (ms)",
                 font=f, bg=BG).pack(pady=(10, 0))
        self.s_ms = tk.Scale(root, from_=VMIN, to=VMAX, orient="horizontal", length=300,
                             resolution=VPASO, bg=BG, highlightthickness=0,
                             command=lambda v: self.cambio())

        self.s_ms.pack()

        tk.Label(root, text="Eventos contrarios para aceptar cambio de dirección",
                 font=f, bg=BG).pack(pady=(8, 0))
        self.s_conf = tk.Scale(root, from_=CMIN, to=CMAX, orient="horizontal", length=300,
                               bg=BG, highlightthickness=0,
                               command=lambda v: self.cambio())
        cfg = cargar_config(CONFIG, {"pausa_ms": 800, "confirmar": 4})
        self.s_ms.set(cfg["pausa_ms"])
        self.s_conf.set(cfg["confirmar"])
        self.cambio()
        self.s_conf.pack()

        tk.Button(root, text="Calibrar (bayesiano)", font=("Segoe UI", 11, "bold"),
                  bg="#44b", fg="white", relief="flat", width=20,
                  command=self.calibrar).pack(pady=12)

        self.stats = tk.Label(root, font=("Consolas", 10), bg=BG)
        self.stats.pack()

        root.protocol("WM_DELETE_WINDOW", self.salir)
        self.pintar()
        self.refrescar()

    def calibrar(self):
        if self.f.grabando is None:
            Calibracion(self)

    def cambio(self):
        self.f.lg.ventana_ms = int(self.s_ms.get())
        self.f.lg.confirmar = int(self.s_conf.get())
        guardar_config(CONFIG, {"pausa_ms": self.f.lg.ventana_ms,
                                "confirmar": self.f.lg.confirmar})

    def aplicar(self, v, c):
        self.s_ms.set(v)
        self.s_conf.set(c)
        self.f.lg = Logica(v, c)

    def toggle(self):
        self.f.activo = not self.f.activo
        self.pintar()

    def pintar(self):
        if self.f.activo:
            self.estado.config(text="ACTIVO", bg="#2e9e5b")
        else:
            self.estado.config(text="DESACTIVADO", bg="#999")

    def refrescar(self):
        tot = self.f.pasados + self.f.bloqueados
        pct = 100 * self.f.bloqueados / tot if tot else 0
        self.stats.config(text=f"Pasados: {self.f.pasados}   Bloqueados: "
                               f"{self.f.bloqueados}  ({pct:.1f} %)")
        self.root.after(300, self.refrescar)

    def salir(self):
        self.f.detener()
        self.root.destroy()


if __name__ == "__main__":
    import tkinter.messagebox  # noqa: F401
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
