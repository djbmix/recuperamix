#!/usr/bin/env python3
"""RecuperaMix: cruza tu colección de Rekordbox (XML) con carpetas de música,
y copia o mueve a una carpeta aparte las canciones que coinciden,
poniéndoles el nombre y el título que tienen en el XML.

Seguridad: nunca pisa archivos ni borra nada que no haya llegado antes al destino.
En modo mover guarda un registro para poder deshacer.
"""
import argparse
import csv
import json
import os
import re
import shutil
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime
from urllib.parse import unquote, urlparse

AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".aiff", ".aif", ".aac", ".ogg", ".wma", ".alac"}
# palabras que casi nunca distinguen una canción de otra y estorban al comparar
NOISE = {"www", "com", "net", "org", "feat", "ft", "featuring", "official", "audio", "video",
         "lyrics", "hq", "free", "download",
         "mp3", "wav", "m4a", "flac", "aiff", "aif", "aac", "ogg"}
DUDOSA_MIN = 70  # por debajo de este puntaje la coincidencia se considera dudosa


# ----------------------------------------------------------------------------- texto
def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^0-9a-z]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_title(s):
    n = re.sub(r"\boriginal mix\b", " ", norm(s))
    return " ".join(w for w in n.split() if w not in NOISE)


def display_name(name):
    """Título del XML tal como se muestra, sin la extensión (.mp3, .wav...) que a veces trae al final."""
    n = (name or "").strip()
    n = re.sub(r"\.(mp3|wav|m4a|flac|aiff?|aac|ogg|wma|alac)\s*$", "", n, flags=re.I)
    return n.strip()


def lead_bpm(text):
    """BPM al inicio del texto, p. ej. '94. LA BARRIA - ...' -> 94."""
    m = re.match(r"\s*(\d{2,3})(?!\d)", text or "")
    if m and 50 <= int(m.group(1)) <= 220:
        return int(m.group(1))
    return None


def core(s):
    """Texto normalizado y sin el número inicial (BPM o número de pista)."""
    return re.sub(r"^\d{2,3}(?= )", "", clean_title(s)).strip()


# ----------------------------------------------------------------------------- XML y carpetas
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


def scan(folders, exclude=None):
    files = []
    exclude = os.path.realpath(exclude) if exclude else None
    for folder in folders:
        for dirpath, dirnames, names in os.walk(folder):
            rp = os.path.realpath(dirpath)
            if exclude and (rp == exclude or rp.startswith(exclude + os.sep)):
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


# ----------------------------------------------------------------------------- etiquetas (mutagen)
def _need_mutagen():
    try:
        import mutagen  # noqa: F401
    except ImportError:
        raise ValueError("falta la librería mutagen (python3 -m pip install mutagen)")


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


# ----------------------------------------------------------------------------- cruce
class Index:
    """Indexa cada archivo por su nombre y, si se dispone de ella, por la etiqueta de título."""

    def __init__(self, files, tag_titles=None):
        tag_titles = tag_titles or {}
        self.files = files
        self.by_stem = defaultdict(list)
        self.by_core = defaultdict(list)
        self.by_size = defaultdict(list)
        self.views = []          # (índice de archivo, palabras sin número inicial, todas las palabras)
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
        El número inicial (BPM) no se exige: solo suma puntos si aparece."""
        need = set(core(artist).split()) | set(core(name).split())
        need.discard("")
        if len(need) < 2:
            return []
        known = sorted((tok for tok in need if tok in self.inv), key=lambda x: len(self.inv[x]))
        if len(known) < 2 or len(known) / len(need) < 0.7:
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
            if cov < 0.7:
                continue
            extra = {x for x in toks if not x.isdigit() or x in need}
            prec = m / max(len(extra), 1)
            if prec < 0.4:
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
            add(i, 100, "nombre de archivo del XML")
    sc = core(t["stem"])
    if sc:
        for i in ix.by_core.get(sc, []):
            add(i, 95, "nombre de archivo del XML (sin número inicial)")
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
    if t["stem"]:
        for i, f in ix.fuzzy("", t["stem"]):
            add(i, 50 + int(35 * f), "palabras en común con el nombre de archivo del XML")

    sz = t["size"]
    if sz:
        idxs = ix.by_size.get(sz, [])
        if 0 < len(idxs) <= 5:
            words = {w for w in (set(core(t["artist"]).split()) | set(nc.split()))
                     if len(w) >= 3 and not w.isdigit()}
            for i in idxs:
                if i not in found and words & {x for x in ix.alltok[i] if not x.isdigit()}:
                    add(i, 30, "mismo tamaño y palabras en común")

    bp = {x for b in t.get("bpms", ()) for x in (str(b), f"{b:03d}")}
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
            "conf": confidence(best["score"]) if best else "", "in_dest": None,
        })
    return results


def is_dudosa(r):
    return bool(r["best"]) and (r["review"] or r["best"]["score"] < DUDOSA_MIN)


# ----------------------------------------------------------------------------- transferencia
def target_name(src, track):
    """Nombre final: el título del XML (sin su extensión) más la extensión real del archivo."""
    base = os.path.basename(src)
    ext = os.path.splitext(base)[1]
    stem = display_name(track["name"]) or track["stem"]
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", stem).strip(" .")
    if not stem:
        return base
    while len((stem + ext).encode("utf-8")) > 240:   # límite de macOS: 255 bytes por nombre
        stem = stem[:-1]
    return stem.rstrip(" .") + ext


def unique_dest(dest_dir, name, size, loose=False, created=None):
    """Ruta libre en el destino, o None si ya está ahí.
    loose: al renombrar el tamaño cambia, así que un mismo nombre de una pasada anterior cuenta como ya presente."""
    target = os.path.join(dest_dir, name)
    if not os.path.exists(target):
        return target
    if loose:
        if created is None or target not in created:
            return None
    elif os.path.getsize(target) == size:
        return None
    stem, ext = os.path.splitext(name)
    n = 2
    while True:
        cand = os.path.join(dest_dir, f"{stem} ({n}){ext}")
        if not os.path.exists(cand):
            return cand
        n += 1


def _transfer(src, size, dest_dir, name, move, title, log, loose, created):
    """Copia o mueve src a dest_dir/name sin pisar nada.
    Si title no es None lo escribe en la COPIA y lo verifica; el original solo se quita
    (en modo mover) cuando todo salió bien. Si la etiqueta falla, el archivo pasa igualmente sin etiquetar.
    Devuelve (estado, ruta_destino, titulo_anterior, etiqueta_ok)."""
    os.makedirs(dest_dir, exist_ok=True)
    target = unique_dest(dest_dir, name, size, loose, created)
    if target is None:
        return "existia", os.path.join(dest_dir, name), None, None
    try:
        if move and title is None and os.stat(src).st_dev == os.stat(dest_dir).st_dev:
            os.rename(src, target)
            created.add(target)
            return "movida", target, None, None
        shutil.copy2(src, target)
        created.add(target)
        if os.path.getsize(target) != os.path.getsize(src):
            os.remove(target)
            created.discard(target)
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


def _load_tag_titles(files, log):
    tags = {}
    for n, (p, _) in enumerate(files, 1):
        try:
            tt = read_title(p)
        except Exception:
            tt = None
        if tt:
            tags[p] = tt
        if n % 3000 == 0:
            log(f"  {n}/{len(files)}")
    return tags


# ----------------------------------------------------------------------------- ejecución
def run(xml_path, folders, dest, dry_run=False, log=print, move=False, rename=False):
    dest = os.path.abspath(dest)
    for f in folders:
        if os.path.realpath(f) == os.path.realpath(dest):
            raise ValueError("La carpeta de destino no puede ser una carpeta de origen.")
    rename = rename or move          # al mover siempre se renombra
    try:
        _need_mutagen()
        mutagen_ok = True
    except ValueError:
        mutagen_ok = False

    log("Leyendo el XML...")
    tracks = read_xml(xml_path)
    log(f"  {len(tracks)} pistas en la colección.")
    log("Buscando archivos de audio...")
    src_files = scan(folders, dest)
    dest_files = scan([dest]) if os.path.isdir(dest) else []
    log(f"  {len(src_files)} en las carpetas de origen, {len(dest_files)} ya en la carpeta destino.")
    tag_titles = {}
    if mutagen_ok:
        log("Leyendo el título de las etiquetas (puede tardar un poco)...")
        tag_titles = _load_tag_titles(src_files + dest_files, log)
    elif rename:
        log("  (mutagen no está instalado: se renombrarán los archivos pero no se escribirá el título en la etiqueta.)")

    log("Cruzando información (nombre, título, artista, BPM y tamaño)...")
    results = match_all(tracks, Index(src_files, tag_titles))
    if dest_files:
        dix = Index(dest_files, tag_titles)
        for r in results:
            if not r["best"]:
                c = find_candidates(r["track"], dix)
                if c and c[0]["score"] >= DUDOSA_MIN:
                    r["in_dest"] = c[0]["path"]

    found = [r for r in results if r["best"]]
    dud = [r for r in found if is_dudosa(r)]
    sure = [r for r in found if not is_dudosa(r)]
    in_dest = [r for r in results if not r["best"] and r["in_dest"]]
    missing = [r for r in results if not r["best"] and not r["in_dest"]]
    size_ok = sum(1 for r in found if r["best"]["size_match"] == "idéntico")

    log("")
    log(f"Coinciden: {len(found)}  (seguras: {len(sure)} · dudosas: {len(dud)})")
    log(f"Ya estaban en el destino: {len(in_dest)}      Faltan: {len(missing)}")
    log(f"  Con tamaño idéntico al del XML: {size_ok}")
    for r in dud[:12]:
        t = r["track"]
        motivo = f'{1 + len(r["others"])} candidatas parecidas' if r["review"] else "coincidencia débil"
        log(f'   ? {t["artist"]} - {t["name"]}: {motivo}')
    if len(dud) > 12:
        log(f"   … y {len(dud) - 12} dudosas más (están en revisar.txt).")

    if dry_run:
        n = len({r["best"]["path"] for r in sure})
        log("")
        log(f'Simulación: se {"moverían" if move else "copiarían"} {n} archivos seguros'
            + (" y se renombrarían con el nombre y título del XML" if rename else "")
            + (f"; {len(dud)} dudosos se quedarían en el origen para revisar" if move and dud else "")
            + ". No se tocó nada.")
        return len(found), len(missing)

    os.makedirs(dest, exist_ok=True)
    handled, created, result_txt, final, moves = set(), set(), {}, {}, []
    done = existed = errors = n_ren = n_same = n_tagerr = left = 0
    shown = 0
    for r in found:
        t = r["track"]
        src, size = r["best"]["path"], r["best"]["size"]
        if src in handled:
            continue
        handled.add(src)
        d = is_dudosa(r)
        if d and move:
            result_txt[src] = "NO se movió: coincidencia dudosa, sigue en el origen para revisar"
            left += 1
            continue
        do_ren = rename and not d
        name = target_name(src, t) if do_ren else os.path.basename(src)
        title = None
        want = display_name(t["name"])
        if do_ren and mutagen_ok and want and tag_titles.get(src) != want:
            title = want
        res, target, old, tag_ok = _transfer(src, size, dest, name, move, title, log, do_ren, created)
        final[src] = target
        verb = "movida" if move else "copiada"
        if res in ("movida", "copiada"):
            done += 1
            changed = name != os.path.basename(src) or (title is not None and tag_ok)
            if do_ren and changed:
                n_ren += 1
                txt = f"{verb} y renombrada"
                if shown < 8 and target and os.path.basename(target) != os.path.basename(src):
                    log(f"  {os.path.basename(src)}  →  {os.path.basename(target)}")
                    shown += 1
            elif do_ren:
                n_same += 1
                txt = f"{verb} (ya tenía el nombre y título del XML)"
            else:
                txt = f"{verb} sin cambios (dudosa)" if d else verb
            if tag_ok is False:
                n_tagerr += 1
                txt += " · título NO escrito (error)"
            result_txt[src] = txt
            if res == "movida":
                moves.append((src, target, json.dumps(old) if tag_ok else ""))
        elif res == "existia":
            existed += 1
            result_txt[src] = "ya estaba en el destino (no se duplicó; el original sigue en el origen)"
        else:
            errors += 1
            result_txt[src] = "ERROR (ver mensajes)"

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
                    "Tamaño del archivo", "Tamaño coincide", "Candidatas", "Dudosa",
                    "Archivo encontrado (origen)", "Archivo en destino", "Resultado", "Otras candidatas"])
        for r in results:
            t, b = r["track"], r["best"]
            if b:
                w.writerow([t["artist"], t["name"], "ENCONTRADA", r["conf"], b["score"], b["how"],
                            t["size"] or "", b["size"], b["size_match"] or "no",
                            1 + len(r["others"]), "SÍ" if is_dudosa(r) else "", b["path"],
                            final.get(b["path"]) or "", result_txt.get(b["path"], ""),
                            " | ".join(c["path"] for c in r["others"][:5])])
            elif r["in_dest"]:
                w.writerow([t["artist"], t["name"], "YA EN DESTINO", "", "", "", t["size"] or "", "", "", 0, "",
                            "", r["in_dest"], "ya estaba en el destino", ""])
            else:
                w.writerow([t["artist"], t["name"], "FALTA", "", "", "", t["size"] or "", "", "", 0, "", "", "", "", ""])
    with open(os.path.join(dest, "faltan.txt"), "w", encoding="utf-8") as fh:
        for r in missing:
            fh.write(f'{r["track"]["artist"]} - {r["track"]["name"]}\n')
    with open(os.path.join(dest, "revisar.txt"), "w", encoding="utf-8") as fh:
        for r in dud:
            t = r["track"]
            fh.write(f'{t["artist"]} - {t["name"]}  (tamaño XML: {t["size"] or "?"})\n')
            for n, c in enumerate([r["best"]] + r["others"]):
                mark = "MEJOR       " if n == 0 else "alternativa  "
                fh.write(f'   {mark}[{c["score"]} pts, tamaño {c["size"]}'
                         f'{", tamaño " + c["size_match"] if c["size_match"] else ""}] {c["path"]}\n')
            fh.write("\n")

    log("")
    log(f'{"Movidas" if move else "Copiadas"}: {done}  (renombradas: {n_ren}, sin cambios de nombre: {n_same})'
        f'   Ya estaban en destino: {existed}' + (f"   Errores: {errors}" if errors else ""))
    if n_tagerr:
        log(f"  {n_tagerr} se transfirieron pero sin poder escribir el título en la etiqueta.")
    if move:
        log(f"Quedan en el origen: {left} dudosas para revisar, más todo lo que no coincidió.")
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


# ----------------------------------------------------------------------------- ventana
def gui():
    import subprocess
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    BG, CARD, FG, MUTED = "#12141a", "#1c1f29", "#eceef4", "#8b90a3"
    ACC, ACC2 = "#7c5cff", "#6746e6"

    root = tk.Tk()
    root.title("RecuperaMix")
    root.configure(bg=BG)
    root.geometry("800x740")
    root.minsize(740, 660)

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
    st.map("TCheckbutton", background=[("active", CARD)], foreground=[("disabled", MUTED)])
    st.configure("TRadiobutton", background=CARD, foreground=FG, font=("Helvetica", 12))
    st.map("TRadiobutton", background=[("active", CARD)])
    st.configure("TProgressbar", troughcolor=CARD, background=ACC, borderwidth=0, thickness=8)

    xml_var, dest_var = tk.StringVar(), tk.StringVar()
    dry = tk.BooleanVar(value=True)
    mode = tk.StringVar(value="copiar")
    rename = tk.BooleanVar(value=False)

    ttk.Label(root, text="RecuperaMix", style="Title.TLabel").pack(anchor="w", padx=24, pady=(18, 0))
    ttk.Label(root, text="Cruza tu colección de Rekordbox con tus carpetas y lleva a una carpeta solo lo que ya tenías.",
              style="Sub.TLabel").pack(anchor="w", padx=24, pady=(0, 12))

    def card():
        f = ttk.Frame(root, style="Card.TFrame", padding=14)
        f.pack(fill="x", padx=24, pady=6)
        f.columnconfigure(1, weight=1)
        return f

    def entry(parent, var):
        return tk.Entry(parent, textvariable=var, bg="#12141a", fg=FG, insertbackground=FG,
                        relief="flat", highlightthickness=1, highlightbackground="#2a2e3d",
                        highlightcolor=ACC, font=("Helvetica", 12))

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

    c3 = card()
    ttk.Label(c3, text="3", style="Step.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(c3, text="Carpeta destino y qué hacer", style="Card.TLabel").grid(row=0, column=1, sticky="w")
    entry(c3, dest_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0), ipady=6, padx=(0, 10))

    def pick_dest():
        d = filedialog.askdirectory(title="Elige la carpeta destino")
        if d:
            dest_var.set(d)

    ttk.Button(c3, text="Elegir carpeta…", style="Pick.TButton", command=pick_dest).grid(row=1, column=2, pady=(8, 0))
    c3.columnconfigure(0, weight=1)

    mf = ttk.Frame(c3, style="Card.TFrame")
    mf.grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))
    ttk.Radiobutton(mf, text="Copiar", variable=mode, value="copiar").pack(side="left", padx=(0, 16))
    ttk.Radiobutton(mf, text="Mover (saca las coincidencias de la carpeta de origen)", variable=mode,
                    value="mover").pack(side="left")

    of = ttk.Frame(c3, style="Card.TFrame")
    of.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
    ttk.Checkbutton(of, text="Solo simular (no toca nada)", variable=dry).pack(side="left", padx=(0, 20))
    cb_rename = ttk.Checkbutton(of, text="Renombrar con el título del XML", variable=rename)
    cb_rename.pack(side="left")
    ttk.Label(c3, text="Al mover, el renombrado es obligatorio y lo dudoso se queda en el origen para que lo revises.",
              style="Muted.TLabel").grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))

    go_btn = ttk.Button(root, text="Buscar y copiar", style="Go.TButton")
    go_btn.pack(fill="x", padx=24, pady=(12, 4))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(fill="x", padx=24, pady=(2, 4))

    out = tk.Text(root, height=7, bg=CARD, fg=FG, relief="flat", font=("Menlo", 11),
                  highlightthickness=0, padx=10, pady=8, wrap="word")
    out.pack(fill="both", expand=True, padx=24, pady=(4, 8))
    out.insert("end", "Elige el XML, las carpetas de origen y el destino. Empieza con «Solo simular».\n")

    open_btn = ttk.Button(root, text="Abrir carpeta destino", style="Pick.TButton")

    def on_mode(*_):
        if mode.get() == "mover":
            go_btn.configure(text="Buscar y mover")
            rename.set(True)
            cb_rename.state(["disabled"])
        else:
            go_btn.configure(text="Buscar y copiar")
            cb_rename.state(["!disabled"])

    mode.trace_add("write", on_mode)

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
                    "Modo MOVER: las coincidencias seguras saldrán de tus carpetas de origen y llegarán a la "
                    "carpeta destino con el nombre y el título del XML.\n\nLo dudoso se queda donde está. "
                    "No se pisa nada y se guarda un registro para poder deshacerlo.\n\n¿Continuar?"):
                return
        out.delete("1.0", "end")
        open_btn.pack_forget()
        go_btn.state(["disabled"])
        bar.start(12)

        def work():
            ok = False
            try:
                run(xml, folders, dest, dry.get(), log, mode.get() == "mover", rename.get())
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
                                   "carpeta y nombre originales.\n\n¿Continuar?"):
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
    ap = argparse.ArgumentParser(description="Copia o mueve las canciones de tu colección Rekordbox encontradas en carpetas.")
    ap.add_argument("xml")
    ap.add_argument("destino")
    ap.add_argument("origen", nargs="+")
    ap.add_argument("--simular", action="store_true")
    ap.add_argument("--mover", action="store_true", help="mueve en vez de copiar (renombra siempre; guarda registro para deshacer)")
    ap.add_argument("--renombrar", action="store_true", help="renombra con el nombre y título del XML")
    a = ap.parse_args()
    run(a.xml, a.origen, a.destino, a.simular, print, a.mover, a.renombrar)


if __name__ == "__main__":
    main()
