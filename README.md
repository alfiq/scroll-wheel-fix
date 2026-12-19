# scroll-wheel-fix

Diagnóstico y filtro para la **rueda de scroll que salta al revés** en Windows
(encoder gastado o sucio). Probado con un Razer Cobra, pero funciona con cualquier mouse.

*Fix for a mouse scroll wheel that jumps in the wrong direction (worn encoder) on Windows.*

> 🎥 **Video tutorial:** próximamente.

## ¿Qué incluye?

| Programa | Qué hace |
|---|---|
| `diagnostico_rueda.py` | Mide qué tan mal está tu rueda: giras arriba y luego abajo, y te dice el % de eventos al revés. Exporta un log CSV. |
| `filtro_rueda_v1_histeresis.py` | Filtro simple sin retraso. Bloquea saltos sueltos al revés. Ideal para juegos. |
| `filtro_rueda_v2_hmm.py` | Filtro avanzado (modelo oculto de Markov) que mira unos milisegundos adelante para distinguir saltos falsos de cambios reales. Mejor para navegar y leer. |

Los dos filtros tienen **calibración automática**: alternas arriba/abajo y una
optimización bayesiana busca los mejores parámetros para *tu* mouse. Al terminar
muestra un mapa (azul = menos errores, rojo = más) y los guarda en un JSON junto al programa.

## Uso rápido

**Opción 1: ejecutable (sin instalar nada)**
Descarga el `.exe` desde [Releases](../../releases) y ábrelo.

**Opción 2: con Python**
```
pip install -r requirements.txt
python diagnostico_rueda.py
python filtro_rueda_v2_hmm.py
```

1. Corre el **diagnóstico** para ver si tu rueda falla (más de ~3 % = encoder dañado).
2. Abre **un** filtro (no los dos a la vez) y dale a **Calibrar**.
3. Gira hacia donde diga la flecha durante 6–8 fases y pulsa **Detener**.
4. Listo: queda aplicado y guardado. Déjalo abierto o minimizado.

## Notas

- Solo Windows (usa un hook de mouse de bajo nivel).
- Windows SmartScreen puede avisar porque el `.exe` no está firmado: *Más información → Ejecutar de todas formas*.
- Para iniciarlo con Windows: `Win + R` → `shell:startup` → pega un acceso directo.
- El filtro reduce el problema, pero la solución definitiva es **cambiar el encoder**
  (en el Razer Cobra Pro es un TTC de 11 mm; mide el tuyo antes de comprar).

## Licencia

MIT
