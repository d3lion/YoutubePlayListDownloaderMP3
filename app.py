"""Descargador de YouTube con cola (MP3 / MP4).

Ejecuta:  python app.py   -> abre http://127.0.0.1:5055
Requiere: pip install flask yt-dlp   y ffmpeg en el PATH.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote_plus

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
import yt_dlp

BASE = Path(__file__).resolve().parent
CARPETA_DESCARGAS = BASE / "descargas"
ARCHIVO_COLA = BASE / "cola.json"
PUERTO = 5055
DESCARGAS_SIMULTANEAS = 2
PREFIJO_ALBUM = "ytmalbum:"

CARPETA_DESCARGAS.mkdir(exist_ok=True)

app = Flask(__name__, static_folder=str(BASE / "static"))
lock = threading.Lock()
hay_trabajo = threading.Condition(lock)
trabajos: dict[str, dict] = {}
orden: list[str] = []
cancelados: set[str] = set()
metadatos = ThreadPoolExecutor(max_workers=3)


class Cancelado(Exception):
    pass


# ---------------------------------------------------------------- persistencia
def guardar():
    with lock:
        datos = [trabajos[i] for i in orden]
    tmp = ARCHIVO_COLA.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ARCHIVO_COLA)


def cargar():
    if not ARCHIVO_COLA.exists():
        return
    try:
        datos = json.loads(ARCHIVO_COLA.read_text(encoding="utf-8"))
    except Exception:
        return
    for t in datos:
        # lo que se quedó a medias al cerrar vuelve a la cola
        if t["estado"] in ("descargando", "convirtiendo"):
            t.update(estado="en_cola", progreso=0, velocidad="", eta="")
        trabajos[t["id"]] = t
        orden.append(t["id"])


# ---------------------------------------------------------------- utilidades
def nuevo_trabajo(url, formato, calidad, titulo=None, miniatura=None):
    t = {
        "id": uuid.uuid4().hex[:10],
        "url": url,
        "formato": formato,
        "calidad": calidad,
        "titulo": titulo or url,
        "miniatura": miniatura,
        "duracion": None,
        "canal": None,
        "estado": "en_cola",
        "progreso": 0.0,
        "velocidad": "",
        "eta": "",
        "tamano": "",
        "archivo": None,
        "error": None,
        "creado": time.time(),
    }
    trabajos[t["id"]] = t
    orden.append(t["id"])
    return t


def fmt_bytes(n):
    if not n:
        return ""
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_eta(s):
    if s is None:
        return ""
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


RE_URL = re.compile(r"https?://\S+")
RE_PREFIJO = re.compile(r"^\s*(?:[-*•·>#]+|\(?\d{1,4}[.)\-:]+|\d{1,4}\s+-)\s*")
RE_DURACION = re.compile(r"[\[(]?\b\d{1,2}:\d{2}(?::\d{2})?\b[\])]?")
RE_RUIDO = re.compile(r"^(canciones|lista|playlist|tracklist|temas|songs?)\s*:?\s*$", re.I)
RE_ALBUM = re.compile(r"^\s*(?:[-*•·]\s*)?(?:álbum|album|disco|lp)\s*:\s*(.+)$", re.I)
RE_META = re.compile(r"\s*\[[^\]]*\]\s*$")          # "[nombre · fecha]" al final
RE_SECCION = re.compile(r"^\s*(==.*==|peticiones de música\b.*)\s*$", re.I)


def interpretar(texto):
    """Convierte texto libre en una lista de ('url', enlace) o ('buscar', canción).

    Acepta enlaces, listas numeradas o con viñetas ("1. Artista - Canción",
    "• Canción (3:45)"), y también canciones separadas por ';' en una sola línea.
    """
    entradas, vistas = [], set()
    for linea in texto.replace("\r", "\n").split("\n"):
        if RE_SECCION.match(linea):
            continue
        linea = RE_META.sub("", linea)
        m = RE_ALBUM.match(linea)
        if m:
            nombre = m.group(1).strip()
            if nombre.lower() not in vistas:
                vistas.add(nombre.lower())
                entradas.append(("album", nombre))
            continue
        urls = RE_URL.findall(linea)
        if urls:
            entradas += [("url", u.rstrip(".,;)>\"'")) for u in urls]
            continue
        if linea.strip().endswith(":"):  # cabeceras tipo "Mis canciones:"
            continue
        for trozo in linea.split(";"):
            s = RE_PREFIJO.sub("", trozo)
            s = RE_DURACION.sub("", s)
            s = s.strip(" \t\"'“”«»–—-·.,")
            s = re.sub(r"\s{2,}", " ", s)
            if len(s) < 2 or RE_RUIDO.match(s) or s.lower() in vistas:
                continue
            vistas.add(s.lower())
            entradas.append(("buscar", s))
    return entradas


def nombre_carpeta(texto):
    limpio = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", texto).strip(" .")
    return limpio[:100] or "Álbum"


class LoggerMudo:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def opciones_formato(formato, calidad, subcarpeta=None):
    carpeta = CARPETA_DESCARGAS / subcarpeta if subcarpeta else CARPETA_DESCARGAS
    plantilla = str(carpeta / "%(title).150B [%(id)s].%(ext)s")
    base = {
        "outtmpl": plantilla,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "windowsfilenames": True,
        "overwrites": False,
    }
    if formato == "mp3":
        base.update(
            format="bestaudio/best",
            postprocessors=[
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                 "preferredquality": calidad or "192"},
                {"key": "FFmpegMetadata"},
                {"key": "EmbedThumbnail"},
            ],
            writethumbnail=True,
        )
    else:
        h = "" if calidad in (None, "", "mejor") else f"[height<={int(calidad)}]"
        base.update(
            format=(f"bv*{h}[ext=mp4]+ba[ext=m4a]/b{h}[ext=mp4]/bv*{h}+ba/b{h}/b"),
            merge_output_format="mp4",
            postprocessors=[{"key": "FFmpegMetadata"}],
        )
    return base


# ---------------------------------------------------------------- metadatos
def rellenar_metadatos(tid):
    """Obtiene título/miniatura mientras espera en la cola; expande playlists."""
    with lock:
        t = trabajos.get(tid)
        if not t:
            return
        url = t["url"]
    es_album = url.startswith(PREFIJO_ALBUM)
    opciones = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
                "skip_download": True, "logger": LoggerMudo()}
    try:
        with yt_dlp.YoutubeDL(opciones) as ydl:
            if es_album:
                # busca el álbum oficial en YouTube Music y abre su lista de pistas
                consulta = url[len(PREFIJO_ALBUM):]
                res = ydl.extract_info("https://music.youtube.com/search?q="
                                       + quote_plus(consulta) + "#albums", download=False)
                primero = next((x for x in res.get("entries") or [] if x and x.get("url")), None)
                if not primero:
                    raise RuntimeError(f"No se encontró el álbum «{consulta}» en YouTube Music")
                info = ydl.extract_info(primero["url"], download=False)
            else:
                info = ydl.extract_info(url, download=False)
    except Exception as e:
        if es_album:
            with lock:
                if tid in trabajos:
                    trabajos[tid].update(estado="error", pendiente=False,
                                         error=str(e).replace("ERROR: ", "")[:400])
            guardar()
        return  # en lo demás, el error real se mostrará al descargar

    entradas = info.get("entries") if info.get("_type") == "playlist" else None
    if entradas is not None:
        entradas = list(entradas)
    with lock:
        t = trabajos.get(tid)
        if not t:
            return
        if es_album and not entradas:
            t.update(estado="error", pendiente=False, error="El álbum no tiene pistas disponibles")
        elif url.startswith("ytsearch"):
            # búsqueda: el mismo trabajo pasa a apuntar al primer resultado
            e = next((x for x in entradas or [] if x), None)
            if not e:
                if t["estado"] == "en_cola":
                    t.update(estado="error", error=f"No se encontró nada para «{t.get('busqueda')}»")
            else:
                vid = e.get("id")
                thumbs = e.get("thumbnails") or []
                if t["estado"] == "en_cola" and vid:
                    t["url"] = f"https://www.youtube.com/watch?v={vid}"
                t["titulo"] = e.get("title") or t["titulo"]
                t["miniatura"] = t["miniatura"] or (thumbs[-1]["url"] if thumbs else None)
                t["duracion"] = e.get("duration")
                t["canal"] = e.get("channel") or e.get("uploader")
        elif entradas is not None:
            # sustituye el trabajo de la playlist por un trabajo por vídeo
            pos = orden.index(tid)
            orden.remove(tid)
            del trabajos[tid]
            nuevos = []
            album = None
            if es_album:
                encontrado = re.sub(r"^Album - ", "", info.get("title") or "")
                album = {"carpeta": nombre_carpeta(t["busqueda"]),
                         "nota": f"Álbum: {encontrado}" if encontrado else t["busqueda"]}
            for e in entradas:
                if not e:
                    continue
                u = e.get("url") or e.get("webpage_url")
                if not u:
                    continue
                if not u.startswith("http"):
                    u = f"https://www.youtube.com/watch?v={u}"
                thumbs = e.get("thumbnails") or []
                n = nuevo_trabajo(u, t["formato"], t["calidad"], e.get("title"),
                                  thumbs[-1]["url"] if thumbs else None)
                n["duracion"] = e.get("duration")
                n["canal"] = e.get("channel") or e.get("uploader")
                if album:
                    n["subcarpeta"] = album["carpeta"]
                    n["busqueda"] = album["nota"]
                orden.remove(n["id"])
                nuevos.append(n["id"])
            orden[pos:pos] = nuevos
            hay_trabajo.notify_all()
        else:
            if t["titulo"] == t["url"]:
                t["titulo"] = info.get("title") or t["url"]
            t["miniatura"] = t["miniatura"] or info.get("thumbnail")
            t["duracion"] = info.get("duration")
            t["canal"] = info.get("channel") or info.get("uploader")
    guardar()


# ---------------------------------------------------------------- descarga
def siguiente_trabajo():
    with hay_trabajo:
        while True:
            for tid in orden:
                t = trabajos[tid]
                if t["estado"] == "en_cola" and not t.get("pendiente"):
                    t["estado"] = "descargando"
                    return tid
            hay_trabajo.wait()


def descargar(tid):
    with lock:
        t = trabajos[tid]
        url, formato, calidad = t["url"], t["formato"], t["calidad"]
        subcarpeta = t.get("subcarpeta")

    def progreso(d):
        if tid in cancelados:
            raise Cancelado()
        with lock:
            t = trabajos[tid]
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                hecho = d.get("downloaded_bytes") or 0
                frag = d.get("fragment_index"), d.get("fragment_count")
                if total:
                    t["progreso"] = round(hecho * 100 / total, 1)
                elif frag[0] and frag[1]:
                    t["progreso"] = round(frag[0] * 100 / frag[1], 1)
                t["velocidad"] = fmt_bytes(d.get("speed")) + "/s" if d.get("speed") else ""
                t["eta"] = fmt_eta(d.get("eta"))
                t["tamano"] = fmt_bytes(total)
            elif d["status"] == "finished":
                t["progreso"] = 100.0
                t["estado"] = "convirtiendo"
                t["velocidad"] = t["eta"] = ""

    def post(d):
        if d["status"] == "started":
            with lock:
                trabajos[tid]["estado"] = "convirtiendo"

    opts = opciones_formato(formato, calidad, subcarpeta)
    opts["progress_hooks"] = [progreso]
    opts["postprocessor_hooks"] = [post]

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info.get("entries") is not None:  # resultado de una búsqueda
                info = next((x for x in info["entries"] if x), None)
                if not info:
                    raise RuntimeError("No se encontró ningún vídeo para esa búsqueda")
            ruta = None
            descargas = info.get("requested_downloads") or []
            if descargas:
                ruta = descargas[-1].get("filepath")
            if not ruta:
                ruta = ydl.prepare_filename(info)
            if formato == "mp3":
                ruta = str(Path(ruta).with_suffix(".mp3"))
        with lock:
            t = trabajos[tid]
            t.update(estado="completado", progreso=100.0, velocidad="", eta="",
                     archivo=ruta, titulo=info.get("title") or t["titulo"],
                     miniatura=t["miniatura"] or info.get("thumbnail"),
                     duracion=info.get("duration"))
            if ruta and os.path.exists(ruta):
                t["tamano"] = fmt_bytes(os.path.getsize(ruta))
    except Cancelado:
        with lock:
            trabajos[tid].update(estado="cancelado", velocidad="", eta="")
    except Exception as e:
        msg = str(e).replace("ERROR: ", "")
        with lock:
            if tid in cancelados:
                trabajos[tid].update(estado="cancelado", velocidad="", eta="")
            else:
                trabajos[tid].update(estado="error", error=msg[:400], velocidad="", eta="")
    finally:
        cancelados.discard(tid)
        guardar()


def trabajador():
    while True:
        tid = siguiente_trabajo()
        descargar(tid)


# ---------------------------------------------------------------- API
@app.get("/")
def inicio():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/cola")
def ver_cola():
    with lock:
        return jsonify({"trabajos": [trabajos[i] for i in orden],
                        "carpeta": str(CARPETA_DESCARGAS)})


@app.post("/api/cola")
def anadir():
    datos = request.get_json(force=True)
    formato = "mp3" if datos.get("formato") == "mp3" else "mp4"
    calidad = str(datos.get("calidad") or ("192" if formato == "mp3" else "mejor"))
    entradas = interpretar(str(datos.get("urls", "")))
    if not entradas:
        return jsonify({"error": "No he encontrado enlaces ni canciones en el texto"}), 400
    nuevos = []
    with hay_trabajo:
        for tipo, valor in entradas:
            if tipo == "url":
                nuevos.append(nuevo_trabajo(valor, formato, calidad)["id"])
            elif tipo == "album":
                t = nuevo_trabajo(f"{PREFIJO_ALBUM}{valor}", formato, calidad,
                                  titulo=f"Álbum: {valor} (buscando pistas…)")
                t["busqueda"] = valor
                t["pendiente"] = True  # no se descarga hasta conocer sus pistas
                nuevos.append(t["id"])
            else:
                t = nuevo_trabajo(f"ytsearch1:{valor}", formato, calidad, titulo=valor)
                t["busqueda"] = valor
                nuevos.append(t["id"])
        hay_trabajo.notify_all()
    for tid in nuevos:
        metadatos.submit(rellenar_metadatos, tid)
    guardar()
    return jsonify({"anadidos": len(nuevos)})


@app.post("/api/cola/<tid>/cancelar")
def cancelar(tid):
    with lock:
        t = trabajos.get(tid) or abort(404)
        if t["estado"] == "en_cola":
            t["estado"] = "cancelado"
        elif t["estado"] in ("descargando", "convirtiendo"):
            cancelados.add(tid)
    guardar()
    return jsonify(ok=True)


@app.post("/api/cola/<tid>/reintentar")
def reintentar(tid):
    with hay_trabajo:
        t = trabajos.get(tid) or abort(404)
        if t["estado"] in ("error", "cancelado"):
            t.update(estado="en_cola", progreso=0, error=None)
            hay_trabajo.notify_all()
    guardar()
    return jsonify(ok=True)


@app.delete("/api/cola/<tid>")
def quitar(tid):
    with lock:
        t = trabajos.get(tid) or abort(404)
        if t["estado"] in ("descargando", "convirtiendo"):
            return jsonify({"error": "Cancélalo primero"}), 409
        orden.remove(tid)
        del trabajos[tid]
    guardar()
    return jsonify(ok=True)


@app.post("/api/limpiar")
def limpiar():
    with lock:
        for tid in [i for i in orden if trabajos[i]["estado"] in ("completado", "cancelado", "error")]:
            orden.remove(tid)
            del trabajos[tid]
    guardar()
    return jsonify(ok=True)


@app.post("/api/abrir")
def abrir():
    """Abre la carpeta de descargas (o selecciona el archivo) en el Explorador."""
    tid = (request.get_json(silent=True) or {}).get("id")
    ruta = None
    if tid:
        with lock:
            t = trabajos.get(tid)
            ruta = t and t.get("archivo")
    if sys.platform == "win32":
        if ruta and os.path.exists(ruta):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(ruta)])
        else:
            os.startfile(CARPETA_DESCARGAS)
    return jsonify(ok=True)


@app.get("/archivo/<tid>")
def archivo(tid):
    with lock:
        t = trabajos.get(tid)
        ruta = t and t.get("archivo")
    if not ruta or not os.path.exists(ruta):
        abort(404)
    # solo se sirven archivos de la carpeta de descargas
    if not Path(ruta).resolve().is_relative_to(CARPETA_DESCARGAS.resolve()):
        abort(403)
    return send_file(ruta, conditional=True)


if __name__ == "__main__":
    cargar()
    for tid in list(orden):  # álbumes que quedaron sin resolver al cerrar
        if trabajos[tid].get("pendiente") and trabajos[tid]["estado"] == "en_cola":
            metadatos.submit(rellenar_metadatos, tid)
    for _ in range(DESCARGAS_SIMULTANEAS):
        threading.Thread(target=trabajador, daemon=True).start()
    url = f"http://127.0.0.1:{PUERTO}"
    if "--sin-navegador" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"Descargador de YouTube en {url}  (Ctrl+C para salir)")
    app.run(host="127.0.0.1", port=PUERTO, threaded=True)
