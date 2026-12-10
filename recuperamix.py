#!/usr/bin/env python3
"""RecuperaMix: cruza tu colección de Rekordbox (XML) con carpetas de música
y COPIA a una carpeta aparte las canciones que coinciden.

Seguridad: esta herramienta NUNCA borra, mueve ni modifica archivos de origen.
Solo lee las carpetas de origen y escribe copias en la carpeta de destino.
"""
import argparse
import csv
import json
from datetime import datetime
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


def lead_bpm(text):
    """BPM al inicio del texto, p. ej. '94. LA BARRIA - ...' -> 94."""
    m = re.match(r"\s*(\d{2,3})(?!\d)", text or "")
    if m and 50 <= int(m.group(1)) <= 220:
        return int(m.group(1))
    return None


def core(s):
    """Texto normalizado y sin el BPM inicial."""
    c = clean_title(s)
    return re.sub(r"^\d{2,3}(?= )", "", c).strip()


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
        bpms = set()
        b = lead_bpm(t.get("Name", ""))
        if b:
            bpms.add(b)
        try:
            ab = round(float(t.get("AverageBpm") or 0))
            if 50 <= ab <= 220:
                bpms.add(ab)
        except ValueError:
            pass
        tracks.append({
            "artist": t.get("Artist", ""),
            "name": t.get("Name", ""),
            "file": base,
            "stem": os.path.splitext(base)[0],
            "size": size,
            "bpms": bpms,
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
    """Indexa cada archivo por su nombre y, si se dispone de ella, por la etiqueta de título."""

    def __init__(self, files, tag_titles=None):
        tag_titles = tag_titles or {}
        self.files = files
        self.by_stem = defaultdict(list)
        self.by_core = defaultdict(list)
        self.by_size = defaultdict(list)
        self.views = []          # (índice de archivo, palabras sin BPM, todas las palabras)
        self.inv = defaultdict(set)
        self.alltok = {}
        for i, (p, size) in enumerate(files):
            stem = os.path.splitext(os.path.basename(p))[0]
            self.by_stem[norm(stem)].append(i)
            self.by_size[size].append(i)
            texts = [stem]
            if tag_titles.get(p):
                texts.append(tag_titles[p])
            union = set()
            for tx in texts:
                c = core(tx)
                self.by_core[c].append(i)
                ctoks = set(c.split())
                atoks = set(clean_title(tx).split())
                union |= atoks
                v = len(self.views)
                self.views.append((i, ctoks, atoks))
                for tok in ctoks:
                    self.inv[tok].add(v)
            self.alltok[i] = union

    def fuzzy(self, artist, name):
        """Archivos que comparten casi todas las palabras del artista y del título.
        El BPM inicial no se exige: solo suma puntos si aparece."""
        need = set(core(artist).split()) | set(core(name).split())
        need.discard("")
        if len(need) < 2:
            return []
        known = sorted((tok for tok in need if tok in self.inv), key=lambda x: len(self.inv[x]))
        if len(known) < 2 or len(known) / len(need) < 0.75:
            return []
        cand = set()
        for tok in known[:3]:
            cand |= self.inv[tok]
            if len(cand) > 20000:
                break
        best = {}
        for v in cand:
            i, toks, _ = self.views[v]
            m = len(need & toks)
            if m < 2:
                continue
            cov = m / len(need)
            if cov < 0.75:
                continue
            extra = {x for x in toks if not x.isdigit() or x in need}
            prec = m / max(len(extra), 1)
            if prec < 0.5:
                continue
            f = 2 * cov * prec / (cov + prec)
            if f > best.get(i, 0):
                best[i] = f
        return list(best.items())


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
    nc = core(t["name"])
    if nc:
        for i in ix.by_core.get(nc, []):
            add(i, 90, "título del XML = nombre o título del archivo")
    if t["artist"] and nc:
        both = (core(t["artist"]) + " " + nc).strip()
        for i in ix.by_core.get(both, []):
            add(i, 90, "artista + título = nombre o título del archivo")
    for i, f in ix.fuzzy(t["artist"], t["name"]):
        add(i, 50 + int(35 * f), "palabras en común con nombre o título")

    sz = t["size"]
    if sz:
        idxs = ix.by_size.get(sz, [])
        if 0 < len(idxs) <= 5:
            words = {w for w in (set(core(t["artist"]).split()) | set(nc.split()))
                     if len(w) >= 3 and not w.isdigit()}
            for i in idxs:
                if i not in found and words & {x for x in ix.alltok[i] if not x.isdigit()}:
                    add(i, 30, "mismo tamaño y palabras en común")

    bp = {str(b) for b in t.get("bpms", ())}
    out = []
    for i, (score, how) in found.items():
        p, size = ix.files[i]
        notes = []
        if bp and bp & ix.alltok[i]:
            score += 10
            notes.append("BPM coincide")
        sm = ""
        if sz and size == sz:
            score += 50
            sm = "idéntico"
        elif sz and abs(size - sz) / sz <= 0.01:
            score += 15
            sm = "similar (±1%)"
        out.append({"path": p, "size": size, "score": score,
                    "how": how + (" + " + ", ".join(notes) if notes else ""), "size_match": sm})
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


def _need_mutagen():
    try:
        import mutagen  # noqa: F401
    except ImportError:
        raise ValueError("Para escribir etiquetas falta la librería mutagen. "
                         "En la terminal ejecuta: python3 -m pip install mutagen")


def _tags_open(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".wav":
        from mutagen.wave import WAVE
        return "id3", WAVE(path)
    if ext in (".aif", ".aiff"):
        from mutagen.aiff import AIFF
        return "id3", AIFF(path)
    from mutagen import File
    f = File(path, easy=True)
    if f is None:
        raise ValueError("formato sin soporte de etiquetas")
    return "easy", f


def read_title(path):
    kind, f = _tags_open(path)
    if kind == "id3":
        fr = f.tags.getall("TIT2") if f.tags is not None else []
        return str(fr[0]) if fr else None
    cur = f.get("title") if f.tags is not None else None
    return cur[0] if cur else None


def write_title(path, title):
    """Escribe el título (o lo borra si title es None). No toca ninguna otra etiqueta.
    Devuelve el título anterior."""
    kind, f = _tags_open(path)
    if kind == "id3":
        from mutagen.id3 import TIT2
        if f.tags is None:
            f.add_tags()
        fr = f.tags.getall("TIT2")
        old = str(fr[0]) if fr else None
        f.tags.delall("TIT2")
        if title is not None:
            f.tags.add(TIT2(encoding=3, text=[title]))
        f.save()
        return old
    if f.tags is None:
        f.add_tags()
    cur = f.get("title")
    old = cur[0] if cur else None
    if title is None:
        try:
            del f["title"]
        except KeyError:
            pass
    else:
        f["title"] = [title]
    f.save()
    return old


def target_name(src, track, rename_xml):
    """Nombre final del archivo: el título del XML (conservando la extensión real)."""
    base = os.path.basename(src)
    if not rename_xml:
        return base
    stem = track["name"] or track["stem"]
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", stem).strip(" .")
    if not stem:
        return base
    return stem + os.path.splitext(base)[1]


def _copy(src, size, dest_dir, log):
    """Copia sin pisar nada. Devuelve (estado, ruta_en_destino)."""
    os.makedirs(dest_dir, exist_ok=True)
    target = unique_dest(dest_dir, os.path.basename(src), size)
    if target is None:
        return "existia", os.path.join(dest_dir, os.path.basename(src))
    try:
        shutil.copy2(src, target)
        return "copiada", target
    except OSError as e:
        log(f"  No se pudo copiar {src}: {e}")
        return "error", None


def _transfer(src, size, dest_dir, name, move, title, log):
    """Copia o mueve src a dest_dir/name sin pisar nada.
    Si title no es None, lo escribe en la COPIA y lo verifica; el original solo se quita
    (en modo mover) cuando todo salió bien. Si la etiqueta falla, el archivo pasa igualmente sin etiquetar.
    Devuelve (estado, ruta_destino, titulo_anterior, etiqueta_ok)."""
    os.makedirs(dest_dir, exist_ok=True)
    target = unique_dest(dest_dir, name, size)
    if target is None:
        return "existia", os.path.join(dest_dir, name), None, None
    try:
        if move and title is None and os.stat(src).st_dev == os.stat(dest_dir).st_dev:
            os.rename(src, target)
            return "movida", target, None, None
        shutil.copy2(src, target)
        if os.path.getsize(target) != os.path.getsize(src):
            os.remove(target)
            log(f"  No se transfirió {os.path.basename(src)}: el tamaño no coincidió tras copiar. El original sigue en su sitio.")
            return "error", None, None, None
        old, tag_ok = None, None
        if title is not None:
            try:
                _need_mutagen()
                old = write_title(target, title)
                if read_title(target) != title:
                    raise ValueError("la etiqueta no quedó guardada")
                tag_ok = True
            except Exception as e:
                tag_ok = False
                log(f"  No se pudo escribir el título en {os.path.basename(src)} ({e}). Se transfiere sin etiquetar.")
                try:
                    os.remove(target)
                    shutil.copy2(src, target)  # copia limpia, por si el intento dejó algo a medias
                except OSError as e2:
                    log(f"  No se pudo rehacer la copia limpia: {e2}")
                    return "error", None, None, False
    except OSError as e:
        log(f"  No se pudo transferir {src}: {e}")
        return "error", None, None, None
    if move:
        try:
            os.remove(src)
        except OSError as e:
            log(f"  Se copió {os.path.basename(src)} pero no se pudo quitar el original: {e}")
            return "copiada", target, old, tag_ok
        return "movida", target, old, tag_ok
    return "copiada", target, old, tag_ok


def run(xml_path, folders, dest, dry_run=False, log=print, copy_alternatives=False,
        move=False, set_title=False, rename_xml=False, include_medium=False, read_tags=True):
    dest = os.path.abspath(dest)
    for f in folders:
        if os.path.realpath(f) == os.path.realpath(dest):
            raise ValueError("La carpeta de destino no puede ser una carpeta de origen.")
    if set_title:
        _need_mutagen()
    log("Leyendo el XML...")
    tracks = read_xml(xml_path)
    con_tam = sum(1 for t in tracks if t["size"])
    log(f"  {len(tracks)} pistas en la colección ({con_tam} con tamaño registrado).")
    log("Buscando archivos de audio en las carpetas...")
    files = scan(folders, dest)
    log(f"  {len(files)} archivos de audio encontrados.")
    tag_titles = {}
    if read_tags:
        try:
            _need_mutagen()
            log("Leyendo la etiqueta de título de los archivos (puede tardar un poco)...")
            for n, (p, _) in enumerate(files, 1):
                try:
                    tt = read_title(p)
                except Exception:
                    tt = None
                if tt:
                    tag_titles[p] = tt
                if n % 3000 == 0:
                    log(f"  {n}/{len(files)}")
            log(f"  {len(tag_titles)} archivos tienen título en la etiqueta.")
        except ValueError:
            log("  (mutagen no está instalado: se cruza solo por nombre de archivo.)")
    log("Cruzando información (nombre, título, artista, BPM y tamaño)...")
    results = match_all(tracks, Index(files, tag_titles))
    found = [r for r in results if r["best"]]
    missing = [r for r in results if not r["best"]]
    review = [r for r in found if r["review"]]
    size_ok = sum(1 for r in found if r["best"]["size_match"] == "idéntico")
    by_conf = {k: sum(1 for r in found if r["conf"] == k) for k in ("muy alta", "alta", "media", "baja")}

    def is_sure(r):
        ok = ("muy alta", "alta", "media") if include_medium else ("muy alta", "alta")
        return r["conf"] in ok and not r["review"]

    sure = sum(1 for r in found if is_sure(r))
    need_meta = set_title or rename_xml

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
    if need_meta:
        n_rev = sum(1 for r in found if r["review"])
        n_med = sum(1 for r in found if not is_sure(r) and not r["review"] and r["conf"] == "media")
        n_baja = sum(1 for r in found if not is_sure(r) and not r["review"] and r["conf"] == "baja")
        log(f"  Se aplicará el título/nombre del XML a {sure} coincidencias seguras.")
        log(f"  NO se aplicará a: {n_rev} con varias coincidencias parecidas, "
            f"{n_med} de confianza media, {n_baja} de confianza baja"
            + ("" if include_medium else " (marca «Incluir confianza media» si quieres incluir las medias)") + ".")

    verbo = "mover" if move else "copiar"
    if dry_run:
        n = len({r["best"]["path"] for r in found})
        log("")
        log(f"Simulación: se podrían {verbo} {n} archivos"
            + (f" y aplicar el título/nombre del XML a {sure}" if need_meta else "")
            + ". No se tocó nada.")
        return len(found), len(missing)

    os.makedirs(dest, exist_ok=True)
    done = existed = alts = errors = 0
    n_meta = n_doubt = n_tagerr = 0
    renamed_shown = 0
    handled, final, meta, moves = set(), {}, {}, []
    for r in found:
        t = r["track"]
        src, size = r["best"]["path"], r["best"]["size"]
        if src in handled:
            continue
        handled.add(src)
        sure_r = is_sure(r)
        name = target_name(src, t, rename_xml and sure_r)
        title = t["name"] if (set_title and sure_r and t["name"]) else None
        res, target, old, tag_ok = _transfer(src, size, dest, name, move, title, log)
        final[src] = target
        if need_meta:
            if not sure_r:
                meta[src] = "NO (confianza insuficiente o varias coincidencias)"
                n_doubt += 1
            elif tag_ok is False:
                meta[src] = "etiqueta NO (error)" + (", nombre sí" if rename_xml else "")
                n_tagerr += 1
            elif res in ("movida", "copiada"):
                meta[src] = "aplicados"
                n_meta += 1
        if res in ("movida", "copiada") and rename_xml and sure_r and renamed_shown < 8 \
                and target and os.path.basename(target) != os.path.basename(src):
            log(f"  Renombrada: {os.path.basename(src)}  →  {os.path.basename(target)}")
            renamed_shown += 1
        if res == "movida":
            done += 1
            moves.append((src, target, json.dumps(old) if tag_ok else ""))
        elif res == "copiada":
            done += 1
        elif res == "existia":
            existed += 1
        else:
            errors += 1
        if copy_alternatives and r["review"]:
            for c in r["others"]:
                if c["score"] >= r["best"]["score"] - 20:
                    if _copy(c["path"], c["size"], os.path.join(dest, "_revisar"), log)[0] == "copiada":
                        alts += 1

    move_log = None
    if moves:
        move_log = os.path.join(dest, "movimientos_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv")
        with open(move_log, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["origen", "destino", "titulo_anterior"])
            w.writerows(moves)

    with open(os.path.join(dest, "informe_recuperamix.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["Artista", "Título", "Estado", "Confianza", "Puntaje", "Motivo", "Tamaño en XML",
                    "Tamaño del archivo", "Tamaño coincide", "Candidatas", "Revisar",
                    "Archivo elegido (origen)", "Archivo en destino", "Título/nombre del XML aplicados",
                    "Otras candidatas"])
        for r in results:
            t, b = r["track"], r["best"]
            if b:
                w.writerow([t["artist"], t["name"], "ENCONTRADA", r["conf"], b["score"], b["how"],
                            t["size"] or "", b["size"], b["size_match"] or "no",
                            1 + len(r["others"]), "SÍ" if r["review"] else "", b["path"],
                            final.get(b["path"]) or "", meta.get(b["path"], ""),
                            " | ".join(c["path"] for c in r["others"][:5])])
            else:
                w.writerow([t["artist"], t["name"], "FALTA", "", "", "", t["size"] or "", "", "", 0, "", "", "", "", ""])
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
    log(f'{"Movidas" if move else "Copiadas"}: {done}   Ya existían en destino: {existed}'
        + (f"   Errores: {errors}" if errors else "")
        + (f"   Alternativas copiadas a _revisar: {alts}" if copy_alternatives else ""))
    if need_meta:
        log(f"Título/nombre del XML aplicados: {n_meta}   Omitidos por duda: {n_doubt}"
            + (f"   Con error de etiqueta: {n_tagerr}" if n_tagerr else ""))
    if move:
        log("Lo que no coincidió sigue en tus carpetas de origen, para que lo revises.")
        if existed:
            log("Los que 'ya existían en destino' NO se movieron: el original sigue en su carpeta.")
        if move_log:
            log(f"Registro para deshacer: {os.path.basename(move_log)}")
    log(f"Informe, faltan.txt y revisar.txt guardados en: {dest}")
    return len(found), len(missing)


def undo(dest, log=print):
    """Devuelve a su carpeta y nombre originales los archivos del último movimiento
    (y restaura el título anterior si se había cambiado)."""
    from glob import glob
    logs = sorted(p for p in glob(os.path.join(dest, "movimientos_*.csv")) if not p.endswith(".deshecho.csv"))
    if not logs:
        raise ValueError("No hay ningún registro de movimientos en esa carpeta.")
    last = logs[-1]
    log(f"Deshaciendo: {os.path.basename(last)}")
    back = skipped = 0
    with open(last, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            orig, cur = row["origen"], row["destino"]
            if not os.path.exists(cur):
                log(f"  No está en destino (¿lo moviste o borraste?): {os.path.basename(cur)}")
                skipped += 1
                continue
            if os.path.exists(orig):
                log(f"  Ya hay un archivo en el origen, no se pisa: {orig}")
                skipped += 1
                continue
            try:
                os.makedirs(os.path.dirname(orig), exist_ok=True)
                if os.stat(cur).st_dev == os.stat(os.path.dirname(orig)).st_dev:
                    os.rename(cur, orig)
                else:
                    shutil.copy2(cur, orig)
                    if os.path.getsize(orig) != os.path.getsize(cur):
                        os.remove(orig)
                        raise OSError("tamaño distinto tras copiar")
                    os.remove(cur)
                back += 1
            except OSError as e:
                log(f"  No se pudo devolver {os.path.basename(cur)}: {e}")
                skipped += 1
                continue
            prev = row.get("titulo_anterior") or ""
            if prev:
                try:
                    write_title(orig, json.loads(prev))
                except Exception as e:
                    log(f"  Volvió a su sitio, pero no se pudo restaurar el título de {os.path.basename(orig)}: {e}")
    os.rename(last, last[:-4] + ".deshecho.csv")
    log(f"Devueltos a su sitio: {back}   Omitidos: {skipped}")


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
    root.geometry("820x810")
    root.minsize(760, 700)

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
    st.configure("Title.TLabel", background=BG, foreground=FG, font=("Helvetica", 22, "bold"))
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
    st.configure("TRadiobutton", background=CARD, foreground=FG, font=("Helvetica", 12))
    st.map("TRadiobutton", background=[("active", CARD)])
    st.configure("TProgressbar", troughcolor=CARD, background=ACC, borderwidth=0, thickness=8)

    xml_var, dest_var = tk.StringVar(), tk.StringVar()
    dry = tk.BooleanVar(value=True)
    alt = tk.BooleanVar(value=False)
    mode = tk.StringVar(value="copiar")
    settitle = tk.BooleanVar(value=False)
    rename = tk.BooleanVar(value=False)
    inc_med = tk.BooleanVar(value=False)
    readtags = tk.BooleanVar(value=True)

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
    lb = tk.Listbox(c2, height=3, bg="#12141a", fg=FG, selectbackground=ACC, relief="flat",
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

    mf = ttk.Frame(c3, style="Card.TFrame")
    mf.grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))
    ttk.Label(mf, text="Qué hacer con las coincidencias:", style="Card.TLabel").pack(side="left", padx=(0, 10))
    ttk.Radiobutton(mf, text="Copiar", variable=mode, value="copiar").pack(side="left", padx=(0, 10))
    ttk.Radiobutton(mf, text="Mover (las saca de la carpeta de origen)", variable=mode,
                    value="mover").pack(side="left")
    opt = ttk.Frame(c3, style="Card.TFrame")
    opt.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
    ttk.Checkbutton(opt, text="Solo simular (no toca nada)", variable=dry).grid(row=0, column=0, sticky="w", padx=(0, 18))
    ttk.Checkbutton(opt, text="Escribir título del XML en la etiqueta", variable=settitle).grid(row=0, column=1, sticky="w")
    ttk.Checkbutton(opt, text="Alternativas dudosas → _revisar (copia)", variable=alt).grid(row=1, column=0, sticky="w", padx=(0, 18), pady=(4, 0))
    ttk.Checkbutton(opt, text="Renombrar archivo con el título del XML", variable=rename).grid(row=1, column=1, sticky="w", pady=(4, 0))
    ttk.Checkbutton(opt, text="Incluir confianza media al etiquetar/renombrar", variable=inc_med).grid(row=2, column=0, sticky="w", padx=(0, 18), pady=(4, 0))
    ttk.Checkbutton(opt, text="Leer también el título de la etiqueta", variable=readtags).grid(row=2, column=1, sticky="w", pady=(4, 0))


    # Botón y progreso
    go_btn = ttk.Button(root, text="Buscar y copiar", style="Go.TButton")
    go_btn.pack(fill="x", padx=24, pady=(12, 4))
    mode.trace_add("write", lambda *a: go_btn.configure(
        text="Buscar y mover" if mode.get() == "mover" else "Buscar y copiar"))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(fill="x", padx=24, pady=(2, 4))

    out = tk.Text(root, height=5, bg=CARD, fg=FG, relief="flat", font=("Menlo", 11),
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
        if mode.get() == "mover" and not dry.get():
            if not messagebox.askyesno(
                    "Confirmar movimiento",
                    "Modo MOVER: los archivos que coincidan saldrán de tus carpetas de origen y pasarán "
                    "a la carpeta destino.\n\nNo se borra nada ni se pisa nada, y se guarda un registro "
                    "para poder deshacerlo.\n\n¿Continuar?"):
                return
        if (settitle.get() or rename.get()) and not dry.get():
            quien = ("Como estás en modo MOVER, el archivo que llegue al destino será el único y quedará "
                     "con los cambios (el título anterior se guarda en el registro para poder deshacer)."
                     if mode.get() == "mover" else
                     "Los cambios se aplican solo a las COPIAS del destino; tus originales no se tocan.")
            if not messagebox.askyesno(
                    "Confirmar cambios en los archivos",
                    "Se pondrá el título y/o el nombre del archivo como están en el XML, SOLO en las "
                    "coincidencias seguras (confianza alta o muy alta y sin dudas).\n\n" + quien +
                    "\n\n¿Continuar?"):
                return
        out.delete("1.0", "end")
        open_btn.pack_forget()
        go_btn.state(["disabled"])
        bar.start(12)

        def work():
            ok = False
            try:
                run(xml, folders, dest, dry.get(), log, alt.get(), mode.get() == "mover",
                    settitle.get(), rename.get(), inc_med.get(), readtags.get())
                ok = True
            except Exception as e:
                log(f"ERROR: {e}")
            root.after(0, lambda: finish(ok))

        threading.Thread(target=work, daemon=True).start()

    go_btn.configure(command=go)

    def undo_gui():
        d = filedialog.askdirectory(title="Elige la carpeta destino donde hiciste el movimiento")
        if not d:
            return
        if not messagebox.askyesno("Deshacer", "Los archivos del último movimiento volverán a su "
                                   "carpeta original.\n\n¿Continuar?"):
            return
        out.delete("1.0", "end")

        def work():
            try:
                undo(d, log)
            except Exception as e:
                log(f"ERROR: {e}")

        threading.Thread(target=work, daemon=True).start()

    ttk.Button(root, text="Deshacer último movimiento…", style="Pick.TButton",
               command=undo_gui).pack(pady=(0, 10))
    root.mainloop()


def main():
    if len(sys.argv) == 1:
        return gui()
    if len(sys.argv) == 3 and sys.argv[1] == "--deshacer":
        return undo(sys.argv[2])
    ap = argparse.ArgumentParser(description="Copia las canciones de tu colección Rekordbox encontradas en carpetas.")
    ap.add_argument("xml")
    ap.add_argument("destino")
    ap.add_argument("origen", nargs="+")
    ap.add_argument("--simular", action="store_true")
    ap.add_argument("--titulo", action="store_true", help="escribe el titulo del XML en la etiqueta (coincidencias seguras)")
    ap.add_argument("--renombrar", action="store_true", help="renombra el archivo con el titulo del XML (coincidencias seguras)")
    ap.add_argument("--media", action="store_true", help="incluye confianza media al etiquetar/renombrar")
    ap.add_argument("--sin-etiquetas", action="store_true", help="no lee el titulo de la etiqueta de los archivos")
    ap.add_argument("--mover", action="store_true", help="mueve en vez de copiar (guarda registro para deshacer)")
    ap.add_argument("--alternativas", action="store_true", help="copia tambien las alternativas dudosas a _revisar")
    a = ap.parse_args()
    run(a.xml, a.origen, a.destino, a.simular, print, a.alternativas, a.mover, a.titulo, a.renombrar, a.media, not a.sin_etiquetas)


if __name__ == "__main__":
    main()
