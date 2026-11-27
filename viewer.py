"""
Visualizador del plan de escape.

Lee el mismo input que main.py, ejecuta el solver y muestra los recorridos
de Pierre y Amélie en una ventana animada con tkinter (librería estándar).

La vista principal imita un plano de metro: estaciones distribuidas por un
algoritmo de fuerzas y túneles dibujados en tramos horizontales, verticales o
diagonales a 45 grados. Incluye una vista circular alternativa.

Uso:
    python viewer.py
    python viewer.py ruta/input.txt
"""

import math
import random
import sys
import tkinter as tk
from pathlib import Path

from parser import load_input
from reporter import generate_output_report
from solver import synchronize_escape

CANVAS_W = 760
CANVAS_H = 700

PALETTE = [
    "#3f7fdc", "#e0524a", "#22a06b", "#e0902a", "#9257d6", "#1895b0",
    "#c93b7c", "#7d8f22", "#b4602c", "#4d5fc4", "#0e8f80", "#8a6a4f",
]

BG = "#0f141b"
PANEL_BG = "#151c26"
TEXT = "#dbe6f3"
MUTED = "#8d9bb0"
ACCENT = "#243040"
PIERRE_COLOR = "#ffd166"
AMELIE_COLOR = "#7ee0ff"
STATION_FILL = "#eef4fb"
STATION_EDGE = "#0b0f14"


# --------------------------------------------------------------------- tiempos


def _transfer_time(graph, station_id, incoming_line, outgoing_line):
    if incoming_line is None or outgoing_line is None or incoming_line == outgoing_line:
        return 0
    return graph.stations[station_id].transfer_time


def build_timeline(graph, path, delay):
    """Convierte una ruta en segmentos con inicio y fin absolutos (minutos).

    Cada segmento es de estación (espera o transbordo) o de túnel (viaje).
    """
    segments = []
    for i, node in enumerate(path):
        next_line = path[i + 1].line if i + 1 < len(path) else None
        transfer = _transfer_time(graph, node.station, node.line, next_line)
        arrival = delay + node.cost
        departure = arrival + transfer
        start = 0 if i == 0 else arrival
        segments.append({
            "start": start,
            "end": departure,
            "kind": "station",
            "station": node.station,
            "line": node.line,
            "arrival": arrival,
            "transfer_to": next_line if transfer else None,
            "waiting": start < arrival,
            "destination": i == len(path) - 1,
        })
        if i + 1 < len(path):
            next_node = path[i + 1]
            segments.append({
                "start": departure,
                "end": delay + next_node.cost,
                "kind": "edge",
                "src": node.station,
                "dest": next_node.station,
                "line": next_node.edge.line,
            })
    return segments


def position_at(segments, positions, t):
    """Devuelve ((x, y), segmento) para el minuto t de la animación.

    En los instantes exactos de llegada se prefiere el segmento de estación,
    para que la ficha aparezca sobre la estación y no a mitad de túnel.
    """
    if not segments:
        return None, None

    for seg in segments:
        if seg["kind"] == "station" and seg["start"] <= t <= seg["end"]:
            return positions[seg["station"]], seg

    for seg in segments:
        if seg["kind"] == "station":
            continue
        if seg["start"] <= t <= seg["end"]:
            duration = seg["end"] - seg["start"]
            frac = 0.0 if duration <= 0 else (t - seg["start"]) / duration
            frac = min(1.0, max(0.0, frac))
            x1, y1 = positions[seg["src"]]
            x2, y2 = positions[seg["dest"]]
            return (x1 + (x2 - x1) * frac, y1 + (y2 - y1) * frac), seg

    last = segments[-1]
    station = last.get("dest", last.get("station"))
    if station is None:
        station = last["station"]
    return positions[station], last


def point_on_polyline(points, frac):
    """Punto a una fracción de la longitud total de una polilínea."""
    if not points:
        return None
    if len(points) == 1:
        return points[0]

    lengths = [
        math.hypot(b[0] - a[0], b[1] - a[1])
        for a, b in zip(points, points[1:])
    ]
    total = sum(lengths)
    if total <= 1e-9:
        return points[0]

    target = min(1.0, max(0.0, frac)) * total
    walked = 0.0
    for start, end, length in zip(points, points[1:], lengths):
        if walked + length >= target:
            local = 0.0 if length <= 1e-9 else (target - walked) / length
            return (
                start[0] + (end[0] - start[0]) * local,
                start[1] + (end[1] - start[1]) * local,
            )
        walked += length
    return points[-1]


def state_text(seg, t):
    if seg is None:
        return ""
    if seg["kind"] == "station":
        if seg["waiting"] and t < seg["arrival"]:
            return f"Esperando en la estación {seg['station']} para salir"
        if seg.get("destination"):
            return f"Llegó a la estación {seg['station']} (destino)"
        if seg["transfer_to"]:
            return f"Transbordo en la estación {seg['station']} a {seg['transfer_to']}"
        return f"En la estación {seg['station']}"
    return f"Viajando en {seg['line']}: {seg['src']} → {seg['dest']}"


# -------------------------------------------------------------------- dibujo


def _shade(color, factor):
    """Oscurece (factor < 1) o aclara (factor > 1) un color hexadecimal."""
    color = color.lstrip("#")
    parts = [int(color[i:i + 2], 16) for i in (0, 2, 4)]
    parts = [max(0, min(255, int(value * factor))) for value in parts]
    return "#{:02x}{:02x}{:02x}".format(*parts)


def octilinear(start, end):
    """Convierte un tramo recto en uno con codo horizontal/vertical + 45°."""
    x1, y1 = start
    x2, y2 = end
    dx, dy = x2 - x1, y2 - y1
    if abs(dx) < 1e-6 or abs(dy) < 1e-6:
        return [start, end]

    if abs(dx) >= abs(dy):
        knee = (x1 + math.copysign(abs(dx) - abs(dy), dx), y1)
    else:
        knee = (x1, y1 + math.copysign(abs(dy) - abs(dx), dy))

    if (
        math.hypot(knee[0] - x1, knee[1] - y1) < 2.0
        or math.hypot(knee[0] - x2, knee[1] - y2) < 2.0
    ):
        return [start, end]
    return [start, knee, end]


def _rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1,
        x2, y1 + radius, x2, y2 - radius, x2, y2,
        x2 - radius, y2, x1 + radius, y2, x1, y2,
        x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


# -------------------------------------------------------------------- layout


def layout_circular(stations, width=CANVAS_W, height=CANVAS_H):
    stations = list(stations)
    count = max(1, len(stations))
    center_x = width / 2
    center_y = height / 2 + 18
    radius = min(245.0, 70.0 + 17.0 * count)

    positions = {}
    for index, station_id in enumerate(stations):
        angle = -math.pi / 2 + 2 * math.pi * index / count
        positions[station_id] = (
            center_x + radius * math.cos(angle),
            center_y + radius * math.sin(angle),
        )
    return positions


def layout_force(stations, edges, width=CANVAS_W, height=CANVAS_H, seed=7):
    """Layout dirigido por fuerzas (Fruchterman-Reingold) determinista."""
    stations = list(stations)
    count = len(stations)
    if count == 0:
        return {}
    if count == 1:
        return {stations[0]: (width / 2, height / 2 + 20)}

    rnd = random.Random(seed)
    positions = {}
    for index, station_id in enumerate(stations):
        angle = 2 * math.pi * index / count + 0.35
        positions[station_id] = [
            width / 2 + (width / 3.2) * math.cos(angle) + rnd.uniform(-8, 8),
            height / 2 + (height / 3.2) * math.sin(angle) + rnd.uniform(-8, 8),
        ]

    neighbors = {station: set() for station in stations}
    for u, v in edges:
        if u in neighbors and v in neighbors:
            neighbors[u].add(v)
            neighbors[v].add(u)

    ideal = math.sqrt((width * height) / count) * 0.85
    temperature = width / 9.0
    left, right = 55.0, width - 45.0
    top, bottom = 100.0, height - 45.0

    for _ in range(260):
        disp = {station: [0.0, 0.0] for station in stations}

        for i, a in enumerate(stations):
            ax, ay = positions[a]
            for b in stations[i + 1:]:
                bx, by = positions[b]
                dx, dy = ax - bx, ay - by
                d2 = dx * dx + dy * dy
                if d2 < 1e-4:
                    dx, dy = rnd.uniform(-1, 1), rnd.uniform(-1, 1)
                    d2 = dx * dx + dy * dy
                distance = math.sqrt(d2)
                force = ideal * ideal / distance
                ux, uy = dx / distance, dy / distance
                disp[a][0] += ux * force
                disp[a][1] += uy * force
                disp[b][0] -= ux * force
                disp[b][1] -= uy * force

        for a, b in edges:
            if a not in positions or b not in positions:
                continue
            dx = positions[a][0] - positions[b][0]
            dy = positions[a][1] - positions[b][1]
            distance = math.hypot(dx, dy) or 0.01
            force = distance * distance / ideal
            ux, uy = dx / distance, dy / distance
            disp[a][0] -= ux * force
            disp[a][1] -= uy * force
            disp[b][0] += ux * force
            disp[b][1] += uy * force

        for station in stations:
            dx, dy = disp[station]
            distance = math.hypot(dx, dy)
            if distance > 1e-9:
                step = min(distance, temperature)
                positions[station][0] += dx / distance * step
                positions[station][1] += dy / distance * step
            positions[station][0] = min(right, max(left, positions[station][0]))
            positions[station][1] = min(bottom, max(top, positions[station][1]))

        temperature = max(0.8, temperature * 0.985)

    # Escalar el resultado al área disponible dentro del canvas.
    xs = [point[0] for point in positions.values()]
    ys = [point[1] for point in positions.values()]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)
    box_w, box_h = width - 110.0, height - 155.0
    scale = min(box_w / span_x, box_h / span_y)

    result = {}
    for station in stations:
        x = 55 + (positions[station][0] - min_x) * scale
        y = 100 + (positions[station][1] - min_y) * scale
        x += (box_w - span_x * scale) / 2
        y += (box_h - span_y * scale) / 2
        result[station] = (x, y)
    return result


def _orientation(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(a, b, c, d):
    o1 = _orientation(a, b, c)
    o2 = _orientation(a, b, d)
    o3 = _orientation(c, d, a)
    o4 = _orientation(c, d, b)
    return o1 * o2 < 0 and o3 * o4 < 0


def layout_score(positions, edges):
    """Menor es mejor: cruces de túneles y estaciones demasiado juntas."""
    crossings = 0
    for i, (a, b) in enumerate(edges):
        if a not in positions or b not in positions:
            continue
        for c, d in edges[i + 1:]:
            if c not in positions or d not in positions:
                continue
            if len({a, b, c, d}) < 4:
                continue
            if _segments_cross(positions[a], positions[b], positions[c], positions[d]):
                crossings += 1

    overlap = 0.0
    stations = list(positions)
    for i, a in enumerate(stations):
        for b in stations[i + 1:]:
            distance = math.hypot(
                positions[a][0] - positions[b][0],
                positions[a][1] - positions[b][1],
            )
            if distance < 55.0:
                overlap += (55.0 - distance) * 2.0

    return crossings * 10.0 + overlap


def best_schematic_layout(stations, edges, width=CANVAS_W, height=CANVAS_H, seeds=8):
    best = None
    for seed in range(1, seeds + 1):
        positions = layout_force(stations, edges, width, height, seed)
        score = layout_score(positions, edges)
        if best is None or score < best[0]:
            best = (score, positions)
    return best[1]


class ViewerApp:
    def __init__(self, root, graph, mission, result, input_path=None, output_path=None):
        self.root = root
        self.input_path = input_path
        self.output_path = output_path
        self.graph = graph
        self.mission = mission
        self.result = result

        self.time = 0.0
        self.rate = 1.0
        self.playing = False
        self._job = None
        self._last_minute = None
        self.layout_mode = "map"

        root.title("Escape Metro Paris · Visualizador de rutas")
        root.geometry("1140x740")
        root.configure(bg=BG)
        root.minsize(980, 660)

        self._build_ui()
        self.load(graph, mission, result)

    # ---------------------------------------------------------------- interfaz

    def _build_ui(self):
        top = tk.Frame(self.root, bg=PANEL_BG, padx=14, pady=10)
        top.pack(side="top", fill="x")

        tk.Label(
            top, text="Escape Metro Paris", bg=PANEL_BG, fg=TEXT,
            font=("Segoe UI", 14, "bold"),
        ).pack(side="left")

        self.path_label = tk.Label(
            top, text="", bg=PANEL_BG, fg=MUTED, font=("Segoe UI", 9),
        )
        self.path_label.pack(side="left", padx=(14, 0))

        tk.Button(
            top, text="Abrir input…", command=self._open_input,
            bg=ACCENT, fg=TEXT, activebackground="#31415a",
            activeforeground=TEXT, relief="flat", padx=12, pady=4,
            cursor="hand2",
        ).pack(side="right")

        body = tk.Frame(self.root, bg=BG)
        body.pack(side="top", fill="both", expand=True)

        self.canvas = tk.Canvas(
            body, width=CANVAS_W, height=CANVAS_H, bg=BG,
            highlightthickness=0,
        )
        self.canvas.pack(side="left", padx=(12, 0), pady=12, fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self._resize_job = None

        side = tk.Frame(body, bg=PANEL_BG, width=340, padx=14, pady=14)
        side.pack(side="right", fill="y", padx=12, pady=12)
        side.pack_propagate(False)

        self.clock = tk.Label(
            side, text="Minuto 0", bg=PANEL_BG, fg=TEXT,
            font=("Segoe UI", 22, "bold"),
        )
        self.clock.pack(anchor="w")

        self.status = tk.Label(
            side, text="", bg=PANEL_BG, fg=MUTED,
            font=("Segoe UI", 9), justify="left", wraplength=300,
        )
        self.status.pack(anchor="w", pady=(2, 10))

        controls = tk.Frame(side, bg=PANEL_BG)
        controls.pack(fill="x")

        self.play_button = tk.Button(
            controls, text="▶  Reproducir", command=self.toggle_play,
            bg="#2c6bed", fg="white", activebackground="#3d78ff",
            activeforeground="white", relief="flat", padx=10, pady=6,
            cursor="hand2",
        )
        self.play_button.pack(side="left")

        tk.Button(
            controls, text="Paso +1", command=self.step,
            bg=ACCENT, fg=TEXT, activebackground="#31415a",
            activeforeground=TEXT, relief="flat", padx=10, pady=6,
            cursor="hand2",
        ).pack(side="left", padx=6)

        tk.Button(
            controls, text="Reiniciar", command=self.reset,
            bg=ACCENT, fg=TEXT, activebackground="#31415a",
            activeforeground=TEXT, relief="flat", padx=10, pady=6,
            cursor="hand2",
        ).pack(side="left")

        view_row = tk.Frame(side, bg=PANEL_BG)
        view_row.pack(fill="x", pady=(8, 0))

        self.layout_button = tk.Button(
            view_row, text="Vista: Mapa", command=self.toggle_layout,
            bg=ACCENT, fg=TEXT, activebackground="#31415a",
            activeforeground=TEXT, relief="flat", padx=10, pady=5,
            cursor="hand2",
        )
        self.layout_button.pack(side="left")

        speed_row = tk.Frame(side, bg=PANEL_BG)
        speed_row.pack(fill="x", pady=(10, 6))
        tk.Label(
            speed_row, text="Velocidad", bg=PANEL_BG, fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left")
        self.speed = tk.Scale(
            speed_row, from_=0.25, to=4.0, resolution=0.25, orient="horizontal",
            bg=PANEL_BG, fg=TEXT, troughcolor="#243040", highlightthickness=0,
            activebackground=ACCENT, length=190, showvalue=True,
            command=self._set_rate,
        )
        self.speed.set(1.0)
        self.speed.pack(side="left", padx=(8, 0))

        self.pierre_label = tk.Label(
            side, text="", bg=PANEL_BG, fg=PIERRE_COLOR,
            font=("Segoe UI", 10, "bold"), anchor="w", justify="left",
            wraplength=300,
        )
        self.pierre_label.pack(fill="x", pady=(10, 0))

        self.amelie_label = tk.Label(
            side, text="", bg=PANEL_BG, fg=AMELIE_COLOR,
            font=("Segoe UI", 10, "bold"), anchor="w", justify="left",
            wraplength=300,
        )
        self.amelie_label.pack(fill="x", pady=(6, 10))

        tk.Label(
            side, text="Itinerario", bg=PANEL_BG, fg=MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w")

        log_frame = tk.Frame(side, bg=PANEL_BG)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))

        scrollbar = tk.Scrollbar(log_frame)
        scrollbar.pack(side="right", fill="y")

        self.log = tk.Text(
            log_frame, bg="#0d1219", fg=TEXT, insertbackground=TEXT,
            relief="flat", wrap="word", font=("Consolas", 9),
            padx=8, pady=8, yscrollcommand=scrollbar.set,
        )
        self.log.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.log.yview)
        self.log.config(state="disabled")

    # ------------------------------------------------------------------ datos

    def load(self, graph, mission, result):
        self.graph = graph
        self.mission = mission
        self.result = result
        self.playing = False
        self._cancel_job()
        self.play_button.config(text="▶  Reproducir")
        self.time = 0.0
        self._last_minute = None

        if self.input_path is not None:
            self.path_label.config(text=str(self.input_path))
        else:
            self.path_label.config(text="")

        if not result.get("success"):
            self.canvas.delete("all")
            self.canvas.create_text(
                CANVAS_W / 2, CANVAS_H / 2,
                text="No se pudo generar un plan de escape.\n\n"
                     + str(result.get("message", "Error desconocido.")),
                fill="#ff8a80", font=("Segoe UI", 12), width=CANVAS_W - 120,
                justify="center",
            )
            self.clock.config(text="Sin plan")
            self.status.config(text="")
            self.pierre_label.config(text="")
            self.amelie_label.config(text="")
            self._write_log(["(No hay itinerario)"])
            return

        self.t_max = result["t_max"]
        self.pierre = result["pierre"]
        self.amelie = result["amelie"]
        self.speed.configure(to=max(1.0, self.t_max / 4))

        self.root.update_idletasks()
        self._compute_layout()
        self._segments_p = build_timeline(graph, self.pierre["path"], self.pierre["delay"])
        self._segments_a = build_timeline(graph, self.amelie["path"], self.amelie["delay"])
        self._draw()

        self.status.config(
            text=(
                f"Operación: {result['t_max']} minutos · "
                f"Pierre sale en el minuto {self.pierre['delay']} · "
                f"Amélie sale en el minuto {self.amelie['delay']}"
            )
        )
        self._update_tokens()

    def _canvas_dimensions(self):
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if width < 100 or height < 100:
            return CANVAS_W, CANVAS_H
        return width, height

    def _on_canvas_configure(self, event):
        if not self.result.get("success"):
            return
        if not hasattr(self, "_segments_p"):
            return
        if (
            abs(event.width - self.view_width) < 20
            and abs(event.height - self.view_height) < 20
        ):
            return
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(140, self._relayout)

    def _relayout(self):
        self._resize_job = None
        if not self.result.get("success") or not hasattr(self, "_segments_p"):
            return
        self._compute_layout()
        self._draw()
        self._update_tokens()

    def _compute_layout(self):
        stations = sorted(self.graph.stations)

        width, height = self._canvas_dimensions()
        self.view_width, self.view_height = width, height

        pairs = set()
        for edge in self.graph.edges():
            pairs.add(tuple(sorted((edge.src, edge.destination))))
        self.pairs = sorted(pairs)

        if self.layout_mode == "map":
            self.positions = best_schematic_layout(stations, self.pairs, width, height)
        else:
            self.positions = layout_circular(stations, width, height)

        lines = sorted({edge.line for edge in self.graph.edges()})
        self.line_colors = {
            line: PALETTE[index % len(PALETTE)] for index, line in enumerate(lines)
        }
        self.lines = lines

        self.station_lines = {station: set() for station in stations}
        for edge in self.graph.edges():
            self.station_lines[edge.src].add(edge.line)
            self.station_lines[edge.destination].add(edge.line)

        groups = {}
        for edge in self.graph.edges():
            key = tuple(sorted((edge.src, edge.destination)))
            groups.setdefault(key, set()).add(edge.line)

        self.edge_offsets = {}
        for key, key_lines in groups.items():
            ordered = sorted(key_lines)
            for index, line in enumerate(ordered):
                self.edge_offsets[(key, line)] = (
                    index - (len(ordered) - 1) / 2
                ) * 5.5

    # ----------------------------------------------------------------- dibujo

    def _draw(self):
        self.canvas.delete("all")
        self._draw_tunnels()
        self._draw_routes()
        self._draw_stations()
        self._draw_legend()

        px, py = self.positions[self.pierre["path"][0].station]
        ax, ay = self.positions[self.amelie["path"][0].station]
        self.pierre_token = self._make_token(px, py, PIERRE_COLOR, "P")
        self.amelie_token = self._make_token(ax, ay, AMELIE_COLOR, "A")

    def _make_token(self, x, y, color, letter):
        oval = self.canvas.create_oval(
            x - 9, y - 9, x + 9, y + 9, fill=color,
            outline=STATION_EDGE, width=2,
        )
        text = self.canvas.create_text(
            x, y, text=letter, fill="#11161d",
            font=("Segoe UI", 8, "bold"),
        )
        return (oval, text)

    def _edge_points(self, src, dest, line):
        """Polilínea de un túnel, con desplazamiento si comparte estaciones."""
        key = tuple(sorted((src, dest)))
        x1, y1 = self.positions[key[0]]
        x2, y2 = self.positions[key[1]]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        offset = self.edge_offsets.get((key, line), 0.0)
        ox, oy = -dy / length * offset, dx / length * offset

        start = (x1 + ox, y1 + oy)
        end = (x2 + ox, y2 + oy)
        if self.layout_mode == "map":
            return octilinear(start, end)
        return [start, end]

    def _draw_tunnels(self):
        self.edge_paths = {}
        groups = {}
        for edge in self.graph.edges():
            key = tuple(sorted((edge.src, edge.destination)))
            groups.setdefault(key, set()).add(edge.line)

        for key, lines in groups.items():
            for line in sorted(lines):
                points = self._edge_points(key[0], key[1], line)
                self.edge_paths[(key, line)] = points
                flat = [coordinate for point in points for coordinate in point]
                self.canvas.create_line(
                    *flat, fill=_shade(self.line_colors.get(line, MUTED), 0.45),
                    width=3.5, capstyle="round", joinstyle="round",
                )

    def _draw_routes(self):
        drawn = set()
        for segments in (self._segments_p, self._segments_a):
            for seg in segments:
                if seg["kind"] != "edge":
                    continue
                key = (tuple(sorted((seg["src"], seg["dest"]))), seg["line"])
                if key in drawn:
                    continue
                drawn.add(key)
                points = self.edge_paths.get(key)
                if not points:
                    continue
                flat = [coordinate for point in points for coordinate in point]
                self.canvas.create_line(
                    *flat, fill=BG, width=11,
                    capstyle="round", joinstyle="round",
                )
                self.canvas.create_line(
                    *flat, fill=self.line_colors.get(seg["line"], MUTED),
                    width=6, capstyle="round", joinstyle="round",
                )

    def _draw_stations(self):
        origin_p = self.mission["origin_p"]
        origin_a = self.mission["origin_a"]
        dest_p = self.mission["bunker_p"]
        dest_a = self.mission["bunker_a"]

        center_x = self.view_width / 2
        center_y = self.view_height / 2

        for station_id, (x, y) in self.positions.items():
            interchange = len(self.station_lines.get(station_id, set())) >= 2
            radius = 7 if interchange else 5
            self.canvas.create_oval(
                x - radius, y - radius, x + radius, y + radius,
                fill=STATION_FILL, outline=STATION_EDGE,
                width=3 if interchange else 2,
            )

            dx, dy = x - center_x, y - center_y
            norm = math.hypot(dx, dy) or 1.0
            ux, uy = dx / norm, dy / norm
            label_x = min(self.view_width - 14, max(14, x + ux * (radius + 12)))
            label_y = min(self.view_height - 12, max(12, y + uy * (radius + 12)))
            anchor = "center"
            if ux > 0.45:
                anchor = "w"
            elif ux < -0.45:
                anchor = "e"
            self.canvas.create_text(
                label_x, label_y, text=str(station_id), fill="#b3c2d6",
                font=("Segoe UI", 8, "bold"), anchor=anchor,
            )

        for station_id, color in (
            (origin_p, PIERRE_COLOR), (origin_a, AMELIE_COLOR),
            (dest_p, "#54e0a3"), (dest_a, "#54e0a3"),
        ):
            x, y = self.positions[station_id]
            radius = 12 if len(self.station_lines.get(station_id, set())) >= 2 else 10
            self.canvas.create_oval(
                x - radius, y - radius, x + radius, y + radius,
                outline=color, width=2,
            )

        for station_id, label in ((dest_p, "D1"), (dest_a, "D2")):
            if station_id == dest_p == dest_a:
                label = "D1/D2"
            x, y = self.positions[station_id]
            radius = 12 if len(self.station_lines.get(station_id, set())) >= 2 else 10
            self.canvas.create_text(
                x, y + radius + 12, text=label, fill="#54e0a3",
                font=("Segoe UI", 8, "bold"),
            )

    def _draw_legend(self):
        for index, line in enumerate(self.lines):
            row, column = divmod(index, 6)
            x = 16 + column * 78
            y = 14 + row * 24
            _rounded_rect(
                self.canvas, x, y, x + 38, y + 18, 8,
                fill=self.line_colors[line], outline="",
            )
            self.canvas.create_text(
                x + 19, y + 9, text=line, fill="white",
                font=("Segoe UI", 8, "bold"),
            )

    # -------------------------------------------------------------- animación

    def toggle_layout(self):
        if not self.result.get("success"):
            return
        self.layout_mode = "circle" if self.layout_mode == "map" else "map"
        self.layout_button.config(
            text="Vista: Mapa" if self.layout_mode == "map" else "Vista: Círculo"
        )
        self._compute_layout()
        self._draw()
        self._update_tokens()

    def _token_position(self, segments, t):
        """Posición sobre la polilínea dibujada, no sobre la recta ideal."""
        position, seg = position_at(segments, self.positions, t)
        if seg is None or seg["kind"] != "edge":
            return position, seg

        key = tuple(sorted((seg["src"], seg["dest"])))
        points = self.edge_paths.get((key, seg["line"]))
        if not points:
            return position, seg

        duration = seg["end"] - seg["start"]
        frac = 0.0 if duration <= 0 else (t - seg["start"]) / duration
        frac = min(1.0, max(0.0, frac))
        if key[0] != seg["src"]:
            points = list(reversed(points))
        return point_on_polyline(points, frac), seg

    def _set_rate(self, value):
        try:
            self.rate = float(value)
        except (TypeError, ValueError):
            self.rate = 1.0

    def _cancel_job(self):
        if self._job is not None:
            self.root.after_cancel(self._job)
            self._job = None

    def toggle_play(self):
        if not self.result.get("success"):
            return
        if self.playing:
            self.playing = False
            self._cancel_job()
            self.play_button.config(text="▶  Reproducir")
        else:
            if self.time >= self.t_max:
                self.time = 0.0
            self.playing = True
            self.play_button.config(text="⏸  Pausa")
            self._tick()

    def step(self):
        if not self.result.get("success"):
            return
        if self.playing:
            self.toggle_play()
        self.time = min(self.t_max, math.floor(self.time) + 1)
        self._update_tokens()

    def reset(self):
        if not self.result.get("success"):
            return
        if self.playing:
            self.toggle_play()
        self.time = 0.0
        self._update_tokens()

    def _tick(self):
        if not self.playing:
            return
        self.time += self.rate * 0.05
        if self.time >= self.t_max:
            self.time = float(self.t_max)
            self.playing = False
            self.play_button.config(text="▶  Reproducir")
        self._update_tokens()
        if self.playing:
            self._job = self.root.after(50, self._tick)

    def _update_tokens(self):
        if not self.result.get("success"):
            return

        minute = int(round(self.time))
        self.clock.config(text=f"Minuto {minute}")
        self.status.config(
            text=(
                f"Operación: {self.t_max} minutos · "
                f"Pierre sale en el minuto {self.pierre['delay']} · "
                f"Amélie sale en el minuto {self.amelie['delay']}"
            )
        )

        entries = []
        for token, segments, label, name in (
            (self.pierre_token, self._segments_p, self.pierre_label, "Pierre"),
            (self.amelie_token, self._segments_a, self.amelie_label, "Amélie"),
        ):
            position, segment = self._token_position(segments, self.time)
            if position is None:
                continue
            entries.append([token, position, segment, label, name])

        # Si ambos comparten estación (mismo búnker), separar las fichas un
        # poco para que se vean los dos círculos y no uno encima del otro.
        if len(entries) == 2:
            (x1, y1), (x2, y2) = entries[0][1], entries[1][1]
            if math.hypot(x1 - x2, y1 - y2) < 1.0:
                entries[0][1] = (x1 - 9, y1 - 9)
                entries[1][1] = (x2 + 9, y2 + 9)

        for (oval, text), position, segment, label, name in entries:
            x, y = position
            self.canvas.coords(oval, x - 9, y - 9, x + 9, y + 9)
            self.canvas.coords(text, x, y)
            self.canvas.tag_raise(oval)
            self.canvas.tag_raise(text)
            label.config(text=f"{name}: {state_text(segment, self.time)}")

        if minute != self._last_minute:
            self._last_minute = minute
            self._render_log(minute)

    def _write_log(self, lines):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("1.0", "\n".join(lines))
        self.log.config(state="disabled")

    def _render_log(self, minute):
        lines = []
        for title, person in (("PIERRE", self.pierre), ("AMÉLIE", self.amelie)):
            lines.append(f"[RUTA DE {title} · {person['cost']} min]")
            shown = False
            for event_minute, station, label in person["events"]:
                if event_minute <= minute:
                    lines.append(f"Minuto {event_minute}: Estación {station} ({label})")
                    shown = True
            if not shown:
                lines.append("  (todavía no inicia)")
            lines.append("")

        lines.append(f"Sincronización: llegada simultánea en el minuto {self.t_max}.")
        self._write_log(lines)

    # ------------------------------------------------------------ abrir input

    def _open_input(self):
        from tkinter import filedialog

        options = {
            "title": "Selecciona un input.txt",
            "filetypes": [("Texto", "*.txt"), ("Todos", "*.*")],
        }
        if self.input_path is not None:
            options["initialdir"] = str(self.input_path.parent)
        chosen = filedialog.askopenfilename(**options)
        if not chosen:
            return

        try:
            graph, mission, restrictions = load_input(chosen)
        except (OSError, ValueError) as exc:
            self.status.config(text=f"Error: {exc}")
            return

        result = synchronize_escape(graph, mission, restrictions)
        self.input_path = Path(chosen)
        if self.output_path is not None:
            try:
                generate_output_report(result, self.output_path)
            except OSError:
                pass
        self.load(graph, mission, result)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    base_dir = Path(__file__).resolve().parent

    input_path = Path(argv[0]) if len(argv) >= 1 else base_dir / "input.txt"
    output_path = Path(argv[1]) if len(argv) >= 2 else base_dir / "output.txt"

    try:
        graph, mission, restrictions = load_input(input_path)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    result = synchronize_escape(graph, mission, restrictions)
    try:
        generate_output_report(result, output_path)
    except OSError as exc:
        print(f"Aviso: no se pudo escribir {output_path}: {exc}", file=sys.stderr)

    root = tk.Tk()
    ViewerApp(root, graph, mission, result, input_path, output_path)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
