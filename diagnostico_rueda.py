"""Diagnóstico de rueda de scroll (mouse) para Windows.
Paso 1: girar la rueda hacia ARRIBA.  Paso 2: hacia ABAJO.
Registra cada evento y detecta saltos al revés, eventos dobles y pausas.
Ejecutar:  python diagnostico_rueda.py
"""
import csv
import time
import tkinter as tk
from tkinter import filedialog, messagebox

EVENTOS_POR_PASO = 60      # muescas a registrar por paso
DOBLE_MS = 8               # eventos más juntos que esto = posible rebote
PAUSA_MS = 400             # hueco grande dentro de una racha = posible muesca perdida

BG = "#f4f4f6"
OK = "#2e9e5b"
BAD = "#d64545"


class App:
    def __init__(self, root):
        self.root = root
        root.title("Diagnóstico de rueda del mouse")
        root.configure(bg=BG)
        root.geometry("820x700")
        root.minsize(760, 660)

        self.paso = 0          # 0 = inicio, 1 = arriba, 2 = abajo, 3 = resultado
        self.eventos = []      # (t_ms, paso, delta, esperado_ok)
        self.offset = 0.0      # animación de la rueda
        self.t0 = None

        izq = tk.Frame(root, bg=BG)
        izq.pack(side="left", fill="y", padx=20, pady=20)
        der = tk.Frame(root, bg=BG)
        der.pack(side="left", fill="both", expand=True, padx=(0, 20), pady=20)

        self.cv = tk.Canvas(izq, width=300, height=620, bg=BG, highlightthickness=0)
        self.cv.pack()
        self.dibujar_mouse()

        self.titulo = tk.Label(der, font=("Segoe UI", 18, "bold"), bg=BG, anchor="w")
        self.titulo.pack(fill="x")
        self.instr = tk.Label(der, font=("Segoe UI", 11), bg=BG, anchor="w",
                              justify="left", wraplength=440)
        self.instr.pack(fill="x", pady=(6, 12))

        self.barra = tk.Canvas(der, height=22, bg="#ddd", highlightthickness=0)
        self.barra.pack(fill="x")
        self.contador = tk.Label(der, font=("Segoe UI", 10), bg=BG, anchor="w")
        self.contador.pack(fill="x", pady=(4, 10))

        self.texto = tk.Text(der, font=("Consolas", 10), height=18, relief="flat",
                             bg="white", wrap="word")
        self.texto.pack(fill="both", expand=True)

        botones = tk.Frame(der, bg=BG)
        botones.pack(fill="x", pady=(10, 0))
        self.btn = tk.Button(botones, text="Empezar", font=("Segoe UI", 11, "bold"),
                             command=self.siguiente, width=14, bg="#44b", fg="white",
                             relief="flat")
        self.btn.pack(side="left")
        self.btn_guardar = tk.Button(botones, text="Guardar log (CSV)",
                                     font=("Segoe UI", 10), command=self.guardar,
                                     relief="flat", state="disabled")
        self.btn_guardar.pack(side="left", padx=8)
        tk.Button(botones, text="Reiniciar", font=("Segoe UI", 10), relief="flat",
                  command=self.reiniciar).pack(side="left")

        root.bind_all("<MouseWheel>", self.on_wheel)
        self.mostrar_paso()

    # ---------- ilustración ----------
    def dibujar_mouse(self):
        c = self.cv
        # cable
        c.create_line(170, 0, 150, 60, 175, 120, 215, 150, 220, 200,
                      smooth=True, width=9, fill="#555", capstyle="round")
        # cuerpo (cápsula) con degradado aproximado
        x0, x1, y0, y1, r = 50, 270, 200, 610, 100
        for i in range(24):
            g = 235 - i * 4
            col = f"#{g:02x}{g:02x}{g:02x}"
            d = i * 3
            self.capsula(x0 + d, y0 + d * 0.6, x1, y1 - d * 0.2, r - d * 0.3, col, "")
        self.capsula(x0, y0, x1, y1, r, "", "#222", w=2)
        # brillo
        c.create_oval(80, 250, 120, 300, fill="#fafafa", outline="")
        # divisiones de botones
        c.create_line(160, 200, 160, 345, fill="#222", width=2)
        c.create_line(52, 345, 268, 352, fill="#222", width=2)
        # hueco de la rueda
        c.create_oval(133, 225, 187, 335, fill="#cfcfd4", outline="#999")
        self.rueda_bg = c.create_oval(143, 240, 177, 320, fill="#55556a", outline="#222")
        self.ranuras = [c.create_line(146, 0, 174, 0, fill="#b8b8c8", width=2)
                        for _ in range(10)]
        self.flecha = c.create_text(160, 380, text="", font=("Segoe UI", 34, "bold"))
        self.animar_rueda()

    def capsula(self, x0, y0, x1, y1, r, fill, outline, w=1):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        self.cv.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=w)

    def animar_rueda(self):
        top, bot = 246, 314
        alto = bot - top
        for i, ln in enumerate(self.ranuras):
            y = top + ((i * alto / len(self.ranuras)) + self.offset) % alto
            # ranuras más cortas cerca de los bordes (efecto cilindro)
            k = 1 - abs((y - (top + bot) / 2) / (alto / 2)) ** 2
            hw = 4 + 10 * max(k, 0)
            self.cv.coords(ln, 160 - hw, y, 160 + hw, y)

    def flash(self, color, texto):
        self.cv.itemconfig(self.rueda_bg, fill=color)
        self.cv.itemconfig(self.flecha, text=texto, fill=color)
        self.root.after(120, lambda: self.cv.itemconfig(self.rueda_bg, fill="#55556a"))

    # ---------- flujo ----------
    def mostrar_paso(self):
        textos = {
            0: ("Diagnóstico de rueda",
                "Esta prueba registra cada muesca de la rueda.\n\n"
                "Paso 1: girarás la rueda solo hacia ARRIBA.\n"
                "Paso 2: solo hacia ABAJO.\n\n"
                "Gira a ritmo normal, sin prisa. Deja el puntero sobre esta ventana."),
            1: ("Paso 1 · Rueda hacia ARRIBA ▲",
                f"Gira la rueda hacia arriba hasta completar {EVENTOS_POR_PASO} muescas. "
                "Prueba despacio y también rápido."),
            2: ("Paso 2 · Rueda hacia ABAJO ▼",
                f"Ahora gira hacia abajo hasta completar {EVENTOS_POR_PASO} muescas."),
            3: ("Resultado", "Diagnóstico basado en los eventos registrados."),
        }
        t, i = textos[self.paso]
        self.titulo.config(text=t)
        self.instr.config(text=i)
        self.btn.config(text={0: "Empezar", 3: "Repetir"}.get(self.paso, "Saltar paso"))
        self.actualizar_barra()

    def siguiente(self):
        if self.paso == 3:
            self.reiniciar()
            return
        self.paso += 1
        if self.paso == 3:
            self.diagnosticar()
        self.mostrar_paso()

    def reiniciar(self):
        self.paso = 0
        self.eventos = []
        self.t0 = None
        self.texto.delete("1.0", "end")
        self.btn_guardar.config(state="disabled")
        self.cv.itemconfig(self.flecha, text="")
        self.mostrar_paso()

    def on_wheel(self, e):
        if e.delta == 0:
            return
        arriba = e.delta > 0
        self.offset += (-6 if arriba else 6)
        self.animar_rueda()
        if self.paso not in (1, 2):
            self.flash("#7777aa", "▲" if arriba else "▼")
            return
        ahora = time.perf_counter() * 1000
        if self.t0 is None:
            self.t0 = ahora
        ok = arriba if self.paso == 1 else not arriba
        self.eventos.append((round(ahora - self.t0, 2), self.paso, e.delta, ok))
        self.flash(OK if ok else BAD, "▲" if arriba else "▼")
        self.texto.insert("end", f"{ahora - self.t0:9.1f} ms  paso {self.paso}  "
                                 f"{'ARRIBA' if arriba else 'ABAJO '}  delta={e.delta:+d}"
                                 f"{'' if ok else '   <-- AL REVÉS'}\n")
        self.texto.see("end")
        self.actualizar_barra()
        if sum(1 for ev in self.eventos if ev[1] == self.paso and ev[3]) >= EVENTOS_POR_PASO:
            self.siguiente()

    def actualizar_barra(self):
        self.barra.delete("all")
        if self.paso not in (1, 2):
            self.contador.config(text="")
            return
        buenos = sum(1 for ev in self.eventos if ev[1] == self.paso and ev[3])
        malos = sum(1 for ev in self.eventos if ev[1] == self.paso and not ev[3])
        w = self.barra.winfo_width() or 440
        self.barra.create_rectangle(0, 0, w * buenos / EVENTOS_POR_PASO, 22, fill=OK, width=0)
        self.contador.config(text=f"Correctos: {buenos}/{EVENTOS_POR_PASO}    "
                                  f"Al revés: {malos}")

    # ---------- análisis ----------
    def analizar_paso(self, p):
        evs = [ev for ev in self.eventos if ev[1] == p]
        if not evs:
            return None
        malos = sum(1 for ev in evs if not ev[3])
        dobles = sum(1 for a, b in zip(evs, evs[1:])
                     if b[0] - a[0] < DOBLE_MS and a[3] and b[3])
        huecos = sum(1 for a, b in zip(evs, evs[1:]) if PAUSA_MS < b[0] - a[0] < 1500)
        multi = sum(1 for ev in evs if abs(ev[2]) > 120)
        return dict(total=len(evs), malos=malos, dobles=dobles, huecos=huecos,
                    multi=multi, pct=100 * malos / len(evs))

    def diagnosticar(self):
        self.btn_guardar.config(state="normal" if self.eventos else "disabled")
        self.texto.delete("1.0", "end")
        nombres = {1: "ARRIBA", 2: "ABAJO"}
        peor = 0
        rebotes = 0
        for p in (1, 2):
            r = self.analizar_paso(p)
            if not r:
                self.texto.insert("end", f"Paso {p} ({nombres[p]}): sin datos\n\n")
                continue
            peor = max(peor, r["pct"])
            rebotes += r["dobles"]
            self.texto.insert("end",
                f"Paso {p} ({nombres[p]})\n"
                f"  Eventos totales:      {r['total']}\n"
                f"  Al revés:             {r['malos']}  ({r['pct']:.1f} %)\n"
                f"  Dobles (<{DOBLE_MS} ms):     {r['dobles']}\n"
                f"  Pausas sospechosas:   {r['huecos']}\n"
                f"  Eventos agrupados:    {r['multi']}  (delta > 120)\n\n")

        self.texto.insert("end", "DIAGNÓSTICO\n")
        if peor == 0 and rebotes == 0:
            msg = ("✔ La rueda se comporta bien en esta prueba. Si el fallo es "
                   "intermitente, repite girando muy despacio, o revisa Synapse/drivers.")
        elif peor < 3:
            msg = ("• Fallos leves. El encoder empieza a desgastarse o tiene polvo. "
                   "Un filtro por software lo puede ocultar bien.")
        elif peor < 15:
            msg = ("⚠ Saltos al revés frecuentes: encoder mecánico desgastado o sucio por "
                   "dentro. Un filtro ayuda; la solución definitiva es cambiar el encoder.")
        else:
            msg = ("✖ Encoder muy dañado. Recomendado: cambiar el encoder o usar la "
                   "garantía. El filtro por software tendrá efecto limitado.")
        if rebotes > 3:
            msg += "\n• Hay eventos dobles: rebote eléctrico del encoder."
        self.texto.insert("end", msg + "\n")
        self.cv.itemconfig(self.flecha, text="✔" if peor == 0 else "!",
                           fill=OK if peor == 0 else BAD)

    def guardar(self):
        ruta = filedialog.asksaveasfilename(defaultextension=".csv",
                                            initialfile="log_rueda.csv",
                                            filetypes=[("CSV", "*.csv")])
        if not ruta:
            return
        with open(ruta, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["tiempo_ms", "paso", "delta", "direccion_correcta"])
            w.writerows(self.eventos)
        messagebox.showinfo("Guardado", f"Log guardado en:\n{ruta}")


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
