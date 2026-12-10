#!/usr/bin/env python3
"""RecuperaMix: cruza tu colección de Rekordbox (XML) con carpetas de música
y COPIA a una carpeta aparte las canciones que coinciden.

Seguridad: esta herramienta NUNCA borra, mueve ni modifica archivos de origen.
Solo lee las carpetas de origen y escribe copias en la carpeta de destino.
"""
import argparse
import csv
import os
import re
import shutil
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from urllib.parse import unquote, urlparse

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".aiff", ".aif", ".aac", ".ogg", ".wma", ".alac"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^0-9a-z]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_title(s):
    n = norm(s)
    return re.sub(r"\boriginal mix\b", " ", n).strip()


def read_xml(path):
    root = ET.parse(path).getroot()
    coll = root.find("COLLECTION")
    if coll is None:
        raise ValueError("El XML no tiene <COLLECTION>. ¿Es una exportación de Rekordbox?")
    tracks = []
    for t in coll.findall("TRACK"):
        loc = unquote(urlparse(t.get("Location", "")).path)
        base = os.path.basename(loc.replace("\\", "/"))
        try:
            size = int(t.get("Size") or 0)
        except ValueError:
            size = 0
        tracks.append({
            "artist": t.get("Artist", ""),
            "name": t.get("Name", ""),
            "file": base,
            "stem": os.path.splitext(base)[0],
            "size": size,
        })
    return tracks


def scan(folders, exclude):
    files = []
    exclude = os.path.realpath(exclude) if exclude else None
    for folder in folders:
        for dirpath, dirnames, names in os.walk(folder):
            if exclude and os.path.realpath(dirpath).startswith(exclude):
                dirnames[:] = []
                continue
            for n in names:
                if n.startswith("._"):
                    continue
                if os.path.splitext(n)[1].lower() in AUDIO_EXT:
                    p = os.path.join(dirpath, n)
                    try:
                        files.append((p, os.path.getsize(p)))
                    except OSError:
                        pass
    return files


class Index:
    def __init__(self, files):
        self.files = files
        self.by_stem = defaultdict(list)
        self.by_clean = defaultdict(list)
        self.by_size = defaultdict(list)
        self.tokens = {}
        self.inv = defaultdict(set)
        for i, (p, size) in enumerate(files):
            stem = os.path.splitext(os.path.basename(p))[0]
            self.by_stem[norm(stem)].append(i)
            self.by_clean[clean_title(stem)].append(i)
            self.by_size[size].append(i)
            toks = set(clean_title(stem).split())
            self.tokens[i] = toks
            for t in toks:
                self.inv[t].add(i)

    def fuzzy(self, artist, title):
        """Archivos que contienen todas las palabras del artista y del título."""
        a = set(norm(artist).split())
        t = set(clean_title(title).split())
        need = a | t
        if not t or (not a and len(t) < 3):
            return []
        lists = []
        for tok in need:
            if tok not in self.inv:
                return []
            lists.append(self.inv[tok])
        lists.sort(key=len)
        cand = set(lists[0])
        for l in lists[1:]:
            cand &= l
            if not cand:
                return []
        out = []
        for i in cand:
            extra = {x for x in self.tokens[i] if not x.isdigit() or x in need}
            ratio = len(need) / max(len(extra), 1)
            if ratio >= 0.5:
                out.append((i, ratio))
        return out


def find_candidates(t, ix):
    """Devuelve todas las candidatas con un puntaje, de mejor a peor."""
    found = {}

    def add(i, score, how):
        cur = found.get(i)
        if cur is None or score > cur[0]:
            found[i] = (score, how)

    k = norm(t["stem"])
    if k:
        for i in ix.by_stem.get(k, []):
            add(i, 100, "nombre de archivo original")
    name_c = clean_title(t["name"])
    if name_c:
        for i in ix.by_clean.get(name_c, []):
            add(i, 90, "título = nombre de archivo")
    both = clean_title(f'{t["artist"]} {t["name"]}')
    if t["artist"] and both:
        for i in ix.by_clean.get(both, []):
            add(i, 90, "artista + título = nombre de archivo")
    for i, ratio in ix.fuzzy(t["artist"], t["name"]):
        add(i, 60 + int(20 * ratio), "artista y título dentro del nombre")

    sz = t["size"]
    if sz:
        idxs = ix.by_size.get(sz, [])
        if 0 < len(idxs) <= 5:
            words = {w for w in (set(norm(t["artist"]).split()) | set(clean_title(t["name"]).split()))
                     if len(w) >= 3 and not w.isdigit()}
            for i in idxs:
                if i not in found and words & ix.tokens[i]:
                    add(i, 30, "mismo tamaño y palabras en común")

    out = []
    for i, (score, how) in found.items():
        p, size = ix.files[i]
        sm = ""
        if sz and size == sz:
            score += 50
            sm = "idéntico"
        elif sz and abs(size - sz) / sz <= 0.01:
            score += 15
            sm = "similar (±1%)"
        out.append({"path": p, "size": size, "score": score, "how": how, "size_match": sm})
    out.sort(key=lambda c: (c["score"], c["size"]), reverse=True)

    seen, uniq = {}, []
    for c in out:  # copias idénticas en distintas carpetas cuentan como una
        key = (norm(os.path.splitext(os.path.basename(c["path"]))[0]), c["size"])
        if key in seen:
            seen[key]["copies"] += 1
            continue
        c["copies"] = 1
        seen[key] = c
        uniq.append(c)
    return uniq


def confidence(score):
    if score >= 130:
        return "muy alta"
    if score >= 90:
        return "alta"
    if score >= 65:
        return "media"
    return "baja"


def match_all(tracks, index):
    results = []
    for t in tracks:
        c = find_candidates(t, index)
        best = c[0] if c else None
        review = len(c) >= 2 and c[1]["score"] >= c[0]["score"] - 20
        results.append({
            "track": t, "best": best, "others": c[1:], "review": review,
            "conf": confidence(best["score"]) if best else "",
        })
    return results


def unique_dest(dest_dir, name, size):
    target = os.path.join(dest_dir, name)
    if not os.path.exists(target):
        return target
    if os.path.getsize(target) == size:
        return None  # ya está copiado
    stem, ext = os.path.splitext(name)
    n = 2
    while True:
        cand = os.path.join(dest_dir, f"{stem} ({n}){ext}")
        if not os.path.exists(cand):
            return cand
        n += 1


def _copy(src, size, dest_dir, log):
    os.makedirs(dest_dir, exist_ok=True)
    target = unique_dest(dest_dir, os.path.basename(src), size)
    if target is None:
        return "existia"
    try:
        shutil.copy2(src, target)
        return "copiada"
    except OSError as e:
        log(f"  No se pudo copiar {src}: {e}")
        return "error"


def run(xml_path, folders, dest, dry_run=False, log=print, copy_alternatives=False):
    dest = os.path.abspath(dest)
    for f in folders:
        if os.path.realpath(f) == os.path.realpath(dest):
            raise ValueError("La carpeta de destino no puede ser una carpeta de origen.")
    log("Leyendo el XML...")
    tracks = read_xml(xml_path)
    con_tam = sum(1 for t in tracks if t["size"])
    log(f"  {len(tracks)} pistas en la colección ({con_tam} con tamaño registrado).")
    log("Buscando archivos de audio en las carpetas...")
    files = scan(folders, dest)
    log(f"  {len(files)} archivos de audio encontrados.")
    log("Cruzando información (nombre, título, artista y tamaño)...")
    results = match_all(tracks, Index(files))
    found = [r for r in results if r["best"]]
    missing = [r for r in results if not r["best"]]
    review = [r for r in found if r["review"]]
    size_ok = sum(1 for r in found if r["best"]["size_match"] == "idéntico")
    by_conf = {k: sum(1 for r in found if r["conf"] == k) for k in ("muy alta", "alta", "media", "baja")}

    log("")
    log(f"Coinciden: {len(found)}    Faltan: {len(missing)}")
    log(f"  Confianza  muy alta: {by_conf['muy alta']} · alta: {by_conf['alta']} · "
        f"media: {by_conf['media']} · baja: {by_conf['baja']}")
    log(f"  Con tamaño idéntico al del XML: {size_ok}")
    log(f"  Con VARIAS coincidencias parecidas (conviene revisar): {len(review)}")
    for r in review[:15]:
        t = r["track"]
        log(f'   • {t["artist"]} - {t["name"]}: {1 + len(r["others"])} candidatas, '
            f'elegida {os.path.basename(r["best"]["path"])}')
    if len(review) > 15:
        log(f"   … y {len(review) - 15} más (están en el informe).")

    if dry_run:
        log("")
        log("Simulación: no se copió nada.")
        return len(found), len(missing)

    os.makedirs(dest, exist_ok=True)
    copied = existed = alts = 0
    for r in found:
        res = _copy(r["best"]["path"], r["best"]["size"], dest, log)
        copied += res == "copiada"
        existed += res == "existia"
        if copy_alternatives and r["review"]:
            for c in r["others"]:
                if c["score"] >= r["best"]["score"] - 20:
                    if _copy(c["path"], c["size"], os.path.join(dest, "_revisar"), log) == "copiada":
                        alts += 1

    with open(os.path.join(dest, "informe_recuperamix.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["Artista", "Título", "Estado", "Confianza", "Puntaje", "Motivo", "Tamaño en XML",
                    "Tamaño del archivo", "Tamaño coincide", "Candidatas", "Revisar",
                    "Archivo elegido", "Otras candidatas"])
        for r in results:
            t, b = r["track"], r["best"]
            if b:
                w.writerow([t["artist"], t["name"], "ENCONTRADA", r["conf"], b["score"], b["how"],
                            t["size"] or "", b["size"], b["size_match"] or "no",
                            1 + len(r["others"]), "SÍ" if r["review"] else "", b["path"],
                            " | ".join(c["path"] for c in r["others"][:5])])
            else:
                w.writerow([t["artist"], t["name"], "FALTA", "", "", "", t["size"] or "", "", "", 0, "", "", ""])
    with open(os.path.join(dest, "faltan.txt"), "w", encoding="utf-8") as fh:
        for r in missing:
            fh.write(f'{r["track"]["artist"]} - {r["track"]["name"]}\n')
    with open(os.path.join(dest, "revisar.txt"), "w", encoding="utf-8") as fh:
        for r in review:
            t = r["track"]
            fh.write(f'{t["artist"]} - {t["name"]}  (tamaño XML: {t["size"] or "?"})\n')
            for n, c in enumerate([r["best"]] + r["others"]):
                mark = "ELEGIDA " if n == 0 else "alternativa"
                fh.write(f'   {mark} [{c["score"]} pts, tamaño {c["size"]}'
                         f'{", tamaño " + c["size_match"] if c["size_match"] else ""}] {c["path"]}\n')
            fh.write("\n")

    log("")
    log(f"Copiadas: {copied}   Ya existían: {existed}" + (f"   Alternativas en _revisar: {alts}" if copy_alternatives else ""))
    log(f"Informe, faltan.txt y revisar.txt guardados en: {dest}")
    return len(found), len(missing)


def gui():
    import subprocess
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    BG, CARD, FG, MUTED = "#12141a", "#1c1f29", "#eceef4", "#8b90a3"
    ACC, ACC2, OK, WARN = "#7c5cff", "#6746e6", "#3ddc97", "#ffb454"

    root = tk.Tk()
    root.title("RecuperaMix")
    root.configure(bg=BG)
    root.geometry("800x800")
    root.minsize(740, 700)

    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    st.configure("TFrame", background=BG)
    st.configure("Card.TFrame", background=CARD)
    st.configure("TLabel", background=BG, foreground=FG, font=("Helvetica", 12))
    st.configure("Card.TLabel", background=CARD, foreground=FG, font=("Helvetica", 12))
    st.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("Helvetica", 11))
    st.configure("Title.TLabel", background=BG, foreground=FG, font=("Helvetica", 26, "bold"))
    st.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Helvetica", 12))
    st.configure("Step.TLabel", background=CARD, foreground=ACC, font=("Helvetica", 12, "bold"))
    st.configure("Pick.TButton", background="#2a2e3d", foreground=FG, borderwidth=0,
                 padding=(14, 8), font=("Helvetica", 11))
    st.map("Pick.TButton", background=[("active", "#363b4f")])
    st.configure("Go.TButton", background=ACC, foreground="white", borderwidth=0,
                 padding=(20, 12), font=("Helvetica", 14, "bold"))
    st.map("Go.TButton", background=[("active", ACC2), ("disabled", "#3a3d4a")])
    st.configure("TCheckbutton", background=CARD, foreground=FG, font=("Helvetica", 12))
    st.map("TCheckbutton", background=[("active", CARD)])
    st.configure("TProgressbar", troughcolor=CARD, background=ACC, borderwidth=0, thickness=8)

    xml_var, dest_var = tk.StringVar(), tk.StringVar()
    dry = tk.BooleanVar(value=True)
    alt = tk.BooleanVar(value=False)

    ttk.Label(root, text="RecuperaMix", style="Title.TLabel").pack(anchor="w", padx=24, pady=(20, 0))
    ttk.Label(root, text="Cruza tu colección de Rekordbox con tus carpetas y copia solo lo que ya tenías.",
              style="Sub.TLabel").pack(anchor="w", padx=24, pady=(0, 14))

    def card():
        f = ttk.Frame(root, style="Card.TFrame", padding=14)
        f.pack(fill="x", padx=24, pady=6)
        f.columnconfigure(1, weight=1)
        return f

    def entry(parent, var):
        return tk.Entry(parent, textvariable=var, bg="#12141a", fg=FG, insertbackground=FG,
                        relief="flat", highlightthickness=1, highlightbackground="#2a2e3d",
                        highlightcolor=ACC, font=("Helvetica", 12))

    # Paso 1: XML
    c1 = card()
    ttk.Label(c1, text="1", style="Step.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(c1, text="Archivo XML de Rekordbox", style="Card.TLabel").grid(row=0, column=1, sticky="w")
    entry(c1, xml_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0), ipady=6, padx=(0, 10))

    def pick_xml():
        p = filedialog.askopenfilename(title="Elige el XML de Rekordbox",
                                       filetypes=[("Todos los archivos", "*"), ("XML", "*.xml")])
        if p:
            xml_var.set(p)

    ttk.Button(c1, text="Elegir archivo…", style="Pick.TButton", command=pick_xml).grid(row=1, column=2, pady=(8, 0))
    ttk.Label(c1, text="Puedes elegirlo con el botón o pegar la ruta completa en el recuadro.",
              style="Muted.TLabel").grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
    c1.columnconfigure(0, weight=1)

    # Paso 2: origen
    c2 = card()
    ttk.Label(c2, text="2", style="Step.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(c2, text="Carpetas con música (donde buscar)", style="Card.TLabel").grid(row=0, column=1, sticky="w")
    lb = tk.Listbox(c2, height=4, bg="#12141a", fg=FG, selectbackground=ACC, relief="flat",
                    highlightthickness=1, highlightbackground="#2a2e3d", font=("Helvetica", 12),
                    activestyle="none", selectmode="extended")
    lb.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0), padx=(0, 10))
    side = ttk.Frame(c2, style="Card.TFrame")
    side.grid(row=1, column=2, sticky="n", pady=(8, 0))

    def add():
        d = filedialog.askdirectory(title="Elige una carpeta con música")
        if d and d not in lb.get(0, "end"):
            lb.insert("end", d)

    def rem():
        for i in reversed(lb.curselection()):
            lb.delete(i)

    ttk.Button(side, text="＋ Añadir", style="Pick.TButton", command=add).pack(fill="x")
    ttk.Button(side, text="Quitar", style="Pick.TButton", command=rem).pack(fill="x", pady=(6, 0))
    c2.columnconfigure(0, weight=1)

    # Paso 3: destino
    c3 = card()
    ttk.Label(c3, text="3", style="Step.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(c3, text="Carpeta donde se copiarán las canciones", style="Card.TLabel").grid(row=0, column=1, sticky="w")
    entry(c3, dest_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0), ipady=6, padx=(0, 10))

    def pick_dest():
        d = filedialog.askdirectory(title="Elige la carpeta destino")
        if d:
            dest_var.set(d)

    ttk.Button(c3, text="Elegir carpeta…", style="Pick.TButton", command=pick_dest).grid(row=1, column=2, pady=(8, 0))
    c3.columnconfigure(0, weight=1)

    ttk.Checkbutton(c3, text="Solo simular (no copia nada, solo muestra qué encontraría)",
                    variable=dry).grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))
    ttk.Checkbutton(c3, text="Si hay varias coincidencias parecidas, copiar también las alternativas a «_revisar»",
                    variable=alt).grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))

    # Botón y progreso
    go_btn = ttk.Button(root, text="Buscar y copiar", style="Go.TButton")
    go_btn.pack(fill="x", padx=24, pady=(12, 4))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(fill="x", padx=24, pady=(2, 4))

    out = tk.Text(root, height=7, bg=CARD, fg=FG, relief="flat", font=("Menlo", 11),
                  highlightthickness=0, padx=10, pady=8, wrap="word")
    out.pack(fill="both", expand=True, padx=24, pady=(4, 8))
    out.insert("end", "Elige el XML, las carpetas de origen y el destino. Empieza con «Solo simular».\n")

    open_btn = ttk.Button(root, text="Abrir carpeta destino", style="Pick.TButton")

    def log(m):
        def _w():
            out.insert("end", m + "\n")
            out.see("end")
        root.after(0, _w)

    def open_dest():
        d = dest_var.get()
        if not os.path.isdir(d):
            return
        if sys.platform == "darwin":
            subprocess.run(["open", d])
        elif sys.platform.startswith("win"):
            os.startfile(d)
        else:
            subprocess.run(["xdg-open", d])

    open_btn.configure(command=open_dest)

    def finish(ok_msg):
        bar.stop()
        go_btn.state(["!disabled"])
        if ok_msg and not dry.get():
            open_btn.pack(before=out, pady=(0, 8))

    def go():
        folders = list(lb.get(0, "end"))
        xml = xml_var.get().strip().strip('"')
        dest = dest_var.get().strip().strip('"')
        if not os.path.isfile(xml):
            messagebox.showwarning("Falta el XML", "Elige el archivo XML de Rekordbox (paso 1).")
            return
        if not folders:
            messagebox.showwarning("Faltan carpetas", "Añade al menos una carpeta con música (paso 2).")
            return
        if not dest:
            messagebox.showwarning("Falta el destino", "Elige la carpeta destino (paso 3).")
            return
        out.delete("1.0", "end")
        open_btn.pack_forget()
        go_btn.state(["disabled"])
        bar.start(12)

        def work():
            ok = False
            try:
                run(xml, folders, dest, dry.get(), log, alt.get())
                ok = True
            except Exception as e:
                log(f"ERROR: {e}")
            root.after(0, lambda: finish(ok))

        threading.Thread(target=work, daemon=True).start()

    go_btn.configure(command=go)
    root.mainloop()


def main():
    if len(sys.argv) == 1:
        return gui()
    ap = argparse.ArgumentParser(description="Copia las canciones de tu colección Rekordbox encontradas en carpetas.")
    ap.add_argument("xml")
    ap.add_argument("destino")
    ap.add_argument("origen", nargs="+")
    ap.add_argument("--simular", action="store_true")
    ap.add_argument("--alternativas", action="store_true", help="copia tambien las alternativas dudosas a _revisar")
    a = ap.parse_args()
    run(a.xml, a.origen, a.destino, a.simular, print, a.alternativas)


if __name__ == "__main__":
    main()
