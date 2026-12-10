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
        tracks.append({
            "artist": t.get("Artist", ""),
            "name": t.get("Name", ""),
            "file": base,
            "stem": os.path.splitext(base)[0],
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
        self.by_stem = defaultdict(list)
        self.tokens = {}
        self.inv = defaultdict(set)
        for i, (p, size) in enumerate(files):
            stem = os.path.splitext(os.path.basename(p))[0]
            self.by_stem[norm(stem)].append((p, size))
            toks = set(clean_title(stem).split())
            self.tokens[i] = toks
            for t in toks:
                self.inv[t].add(i)
        self.files = files

    def fuzzy(self, artist, title):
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
            if len(need) / max(len(extra), 1) >= 0.5:
                out.append(self.files[i])
        return out


def best(cands):
    return max(cands, key=lambda c: c[1]) if cands else None


def match_all(tracks, index):
    results = []
    for t in tracks:
        hit, how = None, ""
        c = index.by_stem.get(norm(t["stem"])) if t["stem"] else None
        if c:
            hit, how = best(c), "exacto (nombre de archivo)"
        else:
            c = index.fuzzy(t["artist"], t["name"])
            if c:
                hit, how = best(c), "artista + título"
        results.append((t, hit, how))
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


def run(xml_path, folders, dest, dry_run=False, log=print):
    dest = os.path.abspath(dest)
    for f in folders:
        fr, dr = os.path.realpath(f), os.path.realpath(dest)
        if fr == dr:
            raise ValueError("La carpeta de destino no puede ser una carpeta de origen.")
    log("Leyendo el XML...")
    tracks = read_xml(xml_path)
    log(f"  {len(tracks)} pistas en la colección.")
    log("Buscando archivos de audio en las carpetas...")
    files = scan(folders, dest)
    log(f"  {len(files)} archivos de audio encontrados.")
    log("Cruzando información...")
    results = match_all(tracks, Index(files))
    found = [r for r in results if r[1]]
    missing = [r for r in results if not r[1]]
    log(f"  Coinciden: {len(found)}   Faltan: {len(missing)}")

    if not dry_run:
        os.makedirs(dest, exist_ok=True)
    copied = skipped = 0
    for t, hit, how in found:
        if dry_run:
            continue
        src = hit[0]
        target = unique_dest(dest, os.path.basename(src), hit[1])
        if target is None:
            skipped += 1
            continue
        try:
            shutil.copy2(src, target)
            copied += 1
        except OSError as e:
            log(f"  No se pudo copiar {src}: {e}")
    if not dry_run:
        report = os.path.join(dest, "informe_recuperamix.csv")
        with open(report, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["Artista", "Título", "Estado", "Tipo de coincidencia", "Archivo encontrado"])
            for t, hit, how in results:
                w.writerow([t["artist"], t["name"], "ENCONTRADA" if hit else "FALTA", how, hit[0] if hit else ""])
        with open(os.path.join(dest, "faltan.txt"), "w", encoding="utf-8") as fh:
            for t, _, _ in missing:
                fh.write(f'{t["artist"]} - {t["name"]}\n')
        log(f"Copiadas: {copied}   Ya existían: {skipped}")
        log(f"Informe y lista de faltantes guardados en: {dest}")
    else:
        log("Simulación: no se copió nada.")
    return len(found), len(missing)


def gui():
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    root = tk.Tk()
    root.title("RecuperaMix")
    root.geometry("640x560")
    xml_var, dest_var, dry = tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=True)

    def row(label, var, cmd, r):
        tk.Label(root, text=label).grid(row=r, column=0, sticky="w", padx=8, pady=4)
        tk.Entry(root, textvariable=var, width=52).grid(row=r, column=1, padx=4)
        tk.Button(root, text="Elegir…", command=cmd).grid(row=r, column=2, padx=6)

    row("XML de Rekordbox:", xml_var,
        lambda: xml_var.set(filedialog.askopenfilename(filetypes=[("XML", "*.xml")]) or xml_var.get()), 0)
    row("Carpeta destino:", dest_var,
        lambda: dest_var.set(filedialog.askdirectory() or dest_var.get()), 1)

    tk.Label(root, text="Carpetas con música (origen):").grid(row=2, column=0, columnspan=3, sticky="w", padx=8)
    lb = tk.Listbox(root, height=6, width=80)
    lb.grid(row=3, column=0, columnspan=3, padx=8)

    def add():
        d = filedialog.askdirectory()
        if d:
            lb.insert("end", d)

    def rem():
        for i in reversed(lb.curselection()):
            lb.delete(i)

    bf = tk.Frame(root)
    bf.grid(row=4, column=0, columnspan=3, pady=4)
    tk.Button(bf, text="Añadir carpeta", command=add).pack(side="left", padx=4)
    tk.Button(bf, text="Quitar", command=rem).pack(side="left", padx=4)
    tk.Checkbutton(root, text="Solo simular (no copia nada)", variable=dry).grid(row=5, column=0, columnspan=3)
    out = scrolledtext.ScrolledText(root, height=14, width=80)
    out.grid(row=7, column=0, columnspan=3, padx=8, pady=6)

    def log(m):
        root.after(0, lambda: (out.insert("end", m + "\n"), out.see("end")))

    def go():
        folders = list(lb.get(0, "end"))
        if not (xml_var.get() and dest_var.get() and folders):
            messagebox.showwarning("Faltan datos", "Elige el XML, la carpeta destino y al menos una carpeta de origen.")
            return

        def work():
            try:
                run(xml_var.get(), folders, dest_var.get(), dry.get(), log)
            except Exception as e:
                log(f"ERROR: {e}")
        threading.Thread(target=work, daemon=True).start()

    tk.Button(root, text="Buscar y copiar", command=go, height=2).grid(row=6, column=0, columnspan=3, pady=4)
    root.mainloop()


def main():
    if len(sys.argv) == 1:
        return gui()
    ap = argparse.ArgumentParser(description="Copia las canciones de tu colección Rekordbox encontradas en carpetas.")
    ap.add_argument("xml")
    ap.add_argument("destino")
    ap.add_argument("origen", nargs="+")
    ap.add_argument("--simular", action="store_true")
    a = ap.parse_args()
    run(a.xml, a.origen, a.destino, a.simular)


if __name__ == "__main__":
    main()
