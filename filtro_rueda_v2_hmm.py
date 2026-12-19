"""Filtro de rueda v2 para Windows: HMM bayesiano con "mirar adelante".

La dirección real del dedo es un estado oculto (arriba/abajo); cada evento del
encoder es una observación con ruido. Cada evento se retiene RETRASO ms y se
decide con suavizado forward-backward usando también los eventos siguientes.
Los eventos aceptados se reinyectan a Windows.

Calibración: alternas arriba/abajo; una optimización bayesiana busca RETRASO
y TAU. Al detener se muestra un mapa (azul = mejor) y se compara contra el
filtro v1 (histéresis) sobre la misma grabación. La grabación se guarda en CSV.

Requiere: Python 3 y numpy.   Ejecutar:  python filtro_rueda_v2_hmm.py
"""
import csv
import ctypes
import os
import threading
import time
import tkinter as tk
import tkinter.messagebox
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
MOUSEEVENTF_WHEEL = 0x0800
MAGIA = 0x5EED_0A11           # marca de los eventos que reinyectamos
LRESULT = ctypes.c_ssize_t

# Espacio de búsqueda v2
LMIN, LMAX, LPASO = 0, 150, 10        # retraso (ms)
TAUS = [50, 75, 100, 150, 200, 300, 400, 600, 800, 1200, 1600, 2400, 3000]  # tau (ms)
TMIN, TMAX = TAUS[0], TAUS[-1]
COSTO_POR_MS = 0.03                   # % de error equivalente por cada ms de retraso
NOTCHES_FASE = 25
PESO_PERDIDO = 0.5
BG = "#f4f4f6"
CONFIG = "filtro_rueda_v2_config.json"


# ---------------------------------------------------------------- Win32
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def inyectar(delta):
    inp = INPUT(type=0)
    inp.u.mi = MOUSEINPUT(0, 0, delta & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, MAGIA)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ---------------------------------------------------------------- modelo HMM
def p_cambio(dt, tau):
    """Probabilidad de que el usuario haya cambiado de dirección en dt ms."""
    return 0.001 + 0.1 * (1 - exp(-max(dt, 0) / tau))


def decidir_hmm(ts, ds, i, j, alpha_i, tau, e):
    """Posterior del estado en el evento i usando eventos i..j (backward)."""
    b_up, b_dn = 1.0, 1.0
    for k in range(j, i, -1):
        p = p_cambio(ts[k] - ts[k - 1], tau)
        eu = (1 - e) if ds[k] == 1 else e          # P(obs | estado arriba)
        ed = e if ds[k] == 1 else (1 - e)
        mu, md = eu * b_up, ed * b_dn
        b_up, b_dn = (1 - p) * mu + p * md, p * mu + (1 - p) * md
        s = b_up + b_dn
        b_up, b_dn = b_up / s, b_dn / s
    pu = alpha_i[0] * b_up
    pd = alpha_i[1] * b_dn
    return 1 if pu >= pd else -1


class HMM:
    """Forward incremental + decisiones con retraso fijo."""

    def __init__(self, retraso, tau, e):
        self.retraso, self.tau, self.e = retraso, tau, e
        self.reset()

    def reset(self):
        self.ts, self.ds, self.alphas = [], [], []
        self.sig = 0                          # próximo evento por decidir

    def agregar(self, t, d):
        e = self.e
        eu = (1 - e) if d == 1 else e
        ed = e if d == 1 else (1 - e)
        if self.ts:
            p = p_cambio(t - self.ts[-1], self.tau)
            au, ad = self.alphas[-1]
            pu, pd = (1 - p) * au + p * ad, p * au + (1 - p) * ad
        else:
            pu = pd = 0.5
        au, ad = pu * eu, pd * ed
        s = au + ad
        self.ts.append(t)
        self.ds.append(d)
        self.alphas.append((au / s, ad / s))

    def listos(self, ahora):
        """Decide los eventos cuyo retraso ya venció. Devuelve [(idx, pasa)]."""
        out = []
        n = len(self.ts)
        while self.sig < n and ahora - self.ts[self.sig] >= self.retraso:
            i = self.sig
            j = i
            while j + 1 < n and self.ts[j + 1] - self.ts[i] <= self.retraso:
                j += 1
            est = decidir_hmm(self.ts, self.ds, i, j, self.alphas[i], self.tau, self.e)
            out.append((i, est == self.ds[i]))
            self.sig += 1
        if self.sig > 400:                    # recortar historia
            cut = self.sig - 50
            self.ts, self.ds, self.alphas = self.ts[cut:], self.ds[cut:], self.alphas[cut:]
            self.sig -= cut
        return out


def tasa_error(eventos):
    if not eventos:
        return 0.2
    e = sum(1 for _, d, x in eventos if d != x) / len(eventos)
    return min(max(e, 0.02), 0.45)


def costo_v2(eventos, retraso, tau, e=None):
    """Error % (malos que pasan + medio peso por buenos bloqueados)."""
    if not eventos:
        return 0.0
    m = HMM(retraso, tau, tasa_error(eventos) if e is None else e)
    for t, d, _ in eventos:
        m.agregar(t, d)
    malos = perdidos = 0
    for i, pasa in m.listos(float("inf")):
        d, x = eventos[i][1], eventos[i][2]
        if pasa and d != x:
            malos += 1
        elif not pasa and d == x:
            perdidos += 1
    return 100 * (malos + PESO_PERDIDO * perdidos) / len(eventos)


def objetivo(eventos, retraso, tau):
    return costo_v2(eventos, retraso, tau) + COSTO_POR_MS * retraso


# ---------------------------------------------------------------- filtro v1 (para comparar)
def costo_v1(eventos, ventana_ms, confirmar):
    d0, ultimo, contr = 0, -1e9, 0
    malos = perdidos = 0
    for t, d, x in eventos:
        if d == d0:
            contr, ultimo, pasa = 0, t, True
        elif d0 == 0 or t - ultimo > ventana_ms:
            d0, contr, ultimo, pasa = d, 0, t, True
        else:
            contr += 1
            pasa = contr >= confirmar
            if pasa:
                d0, contr, ultimo = d, 0, t
        if pasa and d != x:
            malos += 1
        elif not pasa and d == x:
            perdidos += 1
    return 100 * (malos + PESO_PERDIDO * perdidos) / max(len(eventos), 1)


def mejor_v1(eventos):
    return min((costo_v1(eventos, v, c), v, c)
               for v in range(0, 1001, 25) for c in range(2, 9))


# ---------------------------------------------------------------- optimización bayesiana
class Bayes:
    def __init__(self):
        self.xs = np.arange(LMIN, LMAX + 1, LPASO)
        self.ys_ = np.array(TAUS)
        self.grid = np.array([(l, t) for t in self.ys_ for l in self.xs], dtype=float)
        self.X = []
        self.rng = np.random.default_rng()

    def _norm(self, P):
        P = np.atleast_2d(P)
        return np.column_stack([(P[:, 0] - LMIN) / (LMAX - LMIN),
                                np.searchsorted(TAUS, P[:, 1]) / (len(TAUS) - 1)])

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
        L = np.linalg.cholesky(K)
        Ks = self._k(G, X)
        a = np.linalg.solve(L.T, np.linalg.solve(L, yn))
        v = np.linalg.solve(L, Ks.T)
        var = np.clip(1 - (v ** 2).sum(0), 1e-9, None)
        return Ks @ a * sd0 + mu0, np.sqrt(var) * sd0

    def siguiente(self, y):
        probados = {tuple(p) for p in self.X}
        libres = [g for g in self.grid if tuple(g) not in probados]
        if not libres:
            return None
        if len(self.X) < 5:
            return libres[self.rng.integers(len(libres))]
        mu, sd = self.posterior(y)
        best = min(y)
        z = (best - mu) / sd
        cdf = 0.5 * (1 + np.vectorize(erf)(z / sqrt(2)))
        ei = (best - mu) * cdf + sd * np.exp(-0.5 * z ** 2) / sqrt(2 * pi)
        for i, g in enumerate(self.grid):
            if tuple(g) in probados:
                ei[i] = -1
        return self.grid[int(np.argmax(ei))]


# ---------------------------------------------------------------- hook en vivo
class Filtro:
    def __init__(self):
        self.activo = True
        self.hmm = HMM(100, 400, 0.2)
        self.lock = threading.Lock()
        self.deltas = []
        self.pasados = self.bloqueados = 0
        self.grabando = None
        self.hook = None
        self.tid = None
        self.vivo = True
        self._proc = HOOKPROC(self._callback)

    def configurar(self, retraso, tau, e):
        with self.lock:
            self.hmm = HMM(retraso, tau, e)
            self.deltas = []

    def _callback(self, n, wparam, lparam):
        if n == 0 and wparam == WM_MOUSEWHEEL:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if info.dwExtraInfo == MAGIA:
                return user32.CallNextHookEx(self.hook, n, wparam, lparam)
            delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
            if delta:
                d = 1 if delta > 0 else -1
                ahora = time.perf_counter() * 1000
                if self.grabando is not None:
                    self.grabando.append((ahora, d))
                elif self.activo:
                    with self.lock:
                        if self.hmm.ts and ahora - self.hmm.ts[-1] > 3000:
                            self.hmm.reset()
                            self.deltas = []
                        self.hmm.agregar(ahora, d)
                        self.deltas.append(delta)
                    return 1           # se retiene; el trabajador lo reinyecta
        return user32.CallNextHookEx(self.hook, n, wparam, lparam)

    def _trabajador(self):
        while self.vivo:
            time.sleep(0.003)
            with self.lock:
                # las decisiones salen en orden: cada una consume el delta más antiguo
                res = self.hmm.listos(time.perf_counter() * 1000)
                salida = [(pasa, self.deltas.pop(0)) for _, pasa in res if self.deltas]
            for pasa, delta in salida:
                if pasa and delta:
                    inyectar(delta)
                    self.pasados += 1
                elif delta:
                    self.bloqueados += 1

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
        threading.Thread(target=self._trabajador, daemon=True).start()

    def detener(self):
        self.vivo = False
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)


# ---------------------------------------------------------------- calibración
class Calibracion:
    def __init__(self, app):
        self.app, self.f = app, app.f
        self.bayes = Bayes()
        self.eventos, self.crudos = [], []
        self.f.grabando = self.crudos
        self.esperado, self.fase, self.buenos_fase, self.leidos = 1, 1, 0, 0
        self.mejor = None
        self.activa = True

        w = self.win = tk.Toplevel(app.root)
        w.title("Calibración v2")
        w.geometry("440x400")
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
                  bg="#c33", fg="white", relief="flat", command=self.detener).pack(pady=10)
        self.pintar()
        self.tick()

    def sin_filtro(self):
        if not self.eventos:
            return 0
        return 100 * sum(1 for _, d, x in self.eventos if d != x) / len(self.eventos)

    def pintar(self):
        arriba = self.esperado == 1
        self.flecha.config(text="▲" if arriba else "▼", fg="#2e6ee0" if arriba else "#e07a2e")
        self.orden.config(text=f"Fase {self.fase}: gira hacia {'ARRIBA' if arriba else 'ABAJO'}")
        self.barra.delete("all")
        self.barra.create_rectangle(0, 0, 340 * self.buenos_fase / NOTCHES_FASE, 16,
                                    fill="#2e9e5b", width=0)
        txt = f"Eventos grabados: {len(self.eventos)}\nPruebas bayesianas: {len(self.bayes.X)}\n"
        if self.mejor:
            l, t, _ = self.mejor
            txt += (f"Mejor: retraso {l} ms, tau {t} ms\n"
                    f"Error: {costo_v2(self.eventos, l, t):.1f} %  "
                    f"(sin filtro: {self.sin_filtro():.1f} %)")
        else:
            txt += "Termina la primera fase para empezar a optimizar."
        self.info.config(text=txt)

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
        return [objetivo(self.eventos, int(l), int(t)) for l, t in self.bayes.X]

    def optimizar(self, n):
        for _ in range(n):
            p = self.bayes.siguiente(self.ys() if self.bayes.X else [])
            if p is None:
                break
            self.bayes.X.append(tuple(p))
        y = self.ys()
        i = int(np.argmin(y))
        l, t = self.bayes.X[i]
        self.mejor = (int(l), int(t), y[i])

    def guardar_csv(self):
        carpeta = carpeta_app()
        ruta = os.path.join(carpeta, time.strftime("calibracion_%Y%m%d_%H%M%S.csv"))
        with open(ruta, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["tiempo_ms", "direccion", "esperado"])
            t0 = self.eventos[0][0]
            for t, d, x in self.eventos:
                w.writerow([round(t - t0, 2), d, x])
        return ruta

    def detener(self):
        self.activa = False
        self.f.grabando = None
        self.win.destroy()
        if len(self.eventos) < 10:
            tk.messagebox.showinfo("Calibración",
                                   "Muy pocos datos. Completa al menos una fase arriba y una abajo.")
            return
        self.optimizar(12)
        ruta = self.guardar_csv()
        l, t, _ = self.mejor
        self.app.aplicar(l, t, tasa_error(self.eventos))
        Mapa(self.app.root, self, ruta)


class Mapa:
    def __init__(self, root, cal, ruta):
        b = cal.bayes
        mu, _ = b.posterior(cal.ys())
        nx, ny = len(b.xs), len(b.ys_)
        M = mu.reshape(ny, nx)
        lo, hi = M.min(), M.max()

        cw, ch, x0, y0 = 30, 22, 70, 40
        W, H = x0 + nx * cw + 120, y0 + ny * ch + 60
        w = tk.Toplevel(root)
        w.title("Resultado de la calibración v2")
        w.configure(bg=BG)
        cv = tk.Canvas(w, width=W, height=H, bg=BG, highlightthickness=0)
        cv.pack(padx=10, pady=10)

        def color(val):
            t = 0 if hi == lo else (val - lo) / (hi - lo)
            if t < 0.5:
                k = t / 0.5
                r, g, bl = int(40 + 215 * k), int(90 + 165 * k), 230 + int(25 * k)
            else:
                k = (t - 0.5) / 0.5
                r, g, bl = 255 - int(25 * k), int(255 - 205 * k), int(255 - 205 * k)
            return f"#{r:02x}{g:02x}{bl:02x}"

        cv.create_text(x0, 18, anchor="w", font=("Segoe UI", 12, "bold"),
                       text="Objetivo (error + costo del retraso)   azul = mejor, rojo = peor")
        for j, tv in enumerate(b.ys_):
            yy = y0 + (ny - 1 - j) * ch
            cv.create_text(x0 - 8, yy + ch / 2, anchor="e", text=str(tv), font=("Segoe UI", 8))
            for i in range(nx):
                cv.create_rectangle(x0 + i * cw, yy, x0 + (i + 1) * cw, yy + ch,
                                    fill=color(M[j, i]), outline="")
        for i, lv in enumerate(b.xs):
            if lv % 30 == 0:
                cv.create_text(x0 + i * cw + cw / 2, y0 + ny * ch + 12, text=str(lv),
                               font=("Segoe UI", 8))
        cv.create_text(x0 + nx * cw / 2, y0 + ny * ch + 32, font=("Segoe UI", 9),
                       text="Retraso / mirar adelante (ms)")
        cv.create_text(20, y0 + ny * ch / 2, text="Tau (ms)", angle=90, font=("Segoe UI", 9))

        def pos(l, t):
            return (x0 + (l - LMIN) / LPASO * cw + cw / 2,
                    y0 + (len(TAUS) - 1 - TAUS.index(int(t))) * ch + ch / 2)

        for l, t in b.X:
            px, py = pos(l, t)
            cv.create_oval(px - 3, py - 3, px + 3, py + 3, fill="black", outline="")
        bl_, bt, _ = cal.mejor
        px, py = pos(bl_, bt)
        cv.create_text(px, py, text="★", font=("Segoe UI", 18, "bold"), fill="#111")

        lx = x0 + nx * cw + 30
        for k in range(100):
            cv.create_rectangle(lx, y0 + ny * ch * (1 - (k + 1) / 100), lx + 16,
                                y0 + ny * ch * (1 - k / 100),
                                fill=color(lo + (hi - lo) * k / 100), outline="")
        cv.create_text(lx + 22, y0, anchor="nw", text=f"{hi:.1f}", font=("Segoe UI", 8))
        cv.create_text(lx + 22, y0 + ny * ch, anchor="sw", text=f"{lo:.1f}", font=("Segoe UI", 8))

        ev = cal.eventos
        e2 = costo_v2(ev, bl_, bt)
        e1, v1, c1 = mejor_v1(ev)
        tk.Label(w, bg=BG, font=("Segoe UI", 10), justify="left", text=(
            f"Sin filtro:            {cal.sin_filtro():.1f} %\n"
            f"Filtro v1 (mejor):     {e1:.1f} %   (pausa {v1} ms, confirmar {c1})\n"
            f"Filtro v2 HMM (★):     {e2:.1f} %   (retraso {bl_} ms, tau {bt} ms)\n"
            f"Ya quedó aplicado el v2.  Grabación: {os.path.basename(ruta)}"
        )).pack(pady=(0, 10), padx=10, anchor="w")


# ---------------------------------------------------------------- ventana principal
class App:
    def __init__(self, root):
        self.f = Filtro()
        self.f.iniciar()
        self.root = root
        root.title("Filtro de rueda v2 (HMM)")
        root.geometry("390x420")
        root.configure(bg=BG)
        root.resizable(False, False)
        f = ("Segoe UI", 10)
        tk.Label(root, text="Filtro de rueda v2", font=("Segoe UI", 16, "bold"),
                 bg=BG).pack(pady=(14, 4))
        self.estado = tk.Button(root, font=("Segoe UI", 11, "bold"), width=16,
                                relief="flat", fg="white", command=self.toggle)
        self.estado.pack(pady=6)

        tk.Label(root, text="Retraso / mirar adelante (ms)", font=f, bg=BG).pack(pady=(10, 0))
        self.s_l = tk.Scale(root, from_=LMIN, to=LMAX, resolution=LPASO, orient="horizontal",
                            length=300, bg=BG, highlightthickness=0, command=self.mover)
        self.s_l.pack()
        tk.Label(root, text="Tau: rapidez para aceptar un cambio real (ms)",
                 font=f, bg=BG).pack(pady=(8, 0))
        self.s_t = tk.Scale(root, from_=TMIN, to=TMAX, resolution=25, orient="horizontal",
                            length=300, bg=BG, highlightthickness=0, command=self.mover)
        self.s_t.pack()
        cfg = cargar_config(CONFIG, {"retraso_ms": 100, "tau_ms": 400, "tasa_error": 0.2})
        self.e = cfg["tasa_error"]
        self.s_l.set(cfg["retraso_ms"])
        self.s_t.set(cfg["tau_ms"])

        tk.Button(root, text="Calibrar (bayesiano)", font=("Segoe UI", 11, "bold"),
                  bg="#44b", fg="white", relief="flat", width=20,
                  command=self.calibrar).pack(pady=12)
        self.stats = tk.Label(root, font=("Consolas", 10), bg=BG)
        self.stats.pack()
        root.protocol("WM_DELETE_WINDOW", self.salir)
        self.pintar()
        self.refrescar()

    def mover(self, _=None):
        l, t = int(self.s_l.get()), int(self.s_t.get())
        self.f.configurar(l, t, self.e)
        guardar_config(CONFIG, {"retraso_ms": l, "tau_ms": t, "tasa_error": self.e})

    def aplicar(self, l, t, e):
        self.e = e
        self.s_l.set(l)
        self.s_t.set(t)
        self.mover()

    def calibrar(self):
        if self.f.grabando is None:
            Calibracion(self)

    def toggle(self):
        self.f.activo = not self.f.activo
        self.pintar()

    def pintar(self):
        self.estado.config(text="ACTIVO" if self.f.activo else "DESACTIVADO",
                           bg="#2e9e5b" if self.f.activo else "#999")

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
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
