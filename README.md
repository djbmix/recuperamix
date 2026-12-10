# RecuperaMix
Cruza el XML de Rekordbox con tus carpetas y copia o mueve las coincidencias. No cambia nombres ni etiquetas.

## Uso
Elige XML, carpetas y destino. Empieza con «Solo simular».
CLI: `python3 recuperamix.py coleccion.xml DESTINO ORIGEN... [--simular] [--mover]`

## Cómo decide
Compara nombre de archivo, título, artista, BPM, tamaño y duración, tolerando errores de tipeo.
Quedan como dudosas: otra versión (remix, edit, intro...), varias candidatas, coincidencia débil o un archivo disputado por dos canciones.

Genera `informe_recuperamix.csv`, `faltan.txt`, `revisar.txt` y, al mover, un registro para deshacer.
