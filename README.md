# 🎵 Descargador de YouTube (MP3 / MP4)

Aplicación web local para descargar música y vídeos de YouTube con una cola visual. Pegas enlaces, playlists o una simple lista de canciones y se van descargando solas.

## 🌟 Características

- 📺 Vídeos sueltos y playlists completas (un elemento en la cola por vídeo).
- 📝 Listas de canciones en texto: busca cada una en YouTube y descarga el primer resultado.
- 💿 Álbumes completos con `Álbum: Artista - Nombre`, cada uno en su propia carpeta.
- 🎚️ MP3 (320, 192 o 128 kbps) o MP4 (de 360p a 4K).
- 📊 Progreso, velocidad y tiempo restante, con opción de cancelar o reintentar.
- ▶️ Reproductor integrado y acceso directo a la carpeta (Windows).
- 💾 La cola se guarda y continúa al volver a abrir el programa.

## 🛠️ Requisitos

- Python 3.10 o superior
- [ffmpeg](https://ffmpeg.org/) en el PATH (en Windows: `winget install Gyan.FFmpeg`)

## 📦 Instalación

```bash
git clone https://github.com/d3lion/YoutubePlayListDownloaderMP3.git
cd YoutubePlayListDownloaderMP3
pip install -r requirements.txt
```

## 🚀 Uso

En Windows, doble clic en `Abrir Descargador.bat`. En cualquier sistema:

```bash
python app.py
```

Se abre `http://127.0.0.1:5055` en el navegador. Los archivos se guardan en `descargas/`.

### Ejemplo de lista

```text
Mis canciones:
1. Queen - Bohemian Rhapsody (5:55)
2. Estopa - Como Camarón
Álbum: C. Tangana - El Madrileño
https://www.youtube.com/watch?v=jNQXAC9IVRw
```

Se ignoran numeraciones, viñetas, duraciones, cabeceras y canciones repetidas. Escribir «Artista - Canción» mejora los resultados.

## ❓ Problemas frecuentes

- **Ha dejado de descargar:** actualiza yt-dlp con `pip install -U yt-dlp`.
- **«Sign in to confirm your age»:** los vídeos con restricción de edad no se pueden descargar.

## ⚖️ Aviso

Pensado para uso personal. Descarga solo contenido para el que tengas permiso y respeta los derechos de autor y las condiciones de YouTube.
