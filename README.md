# RecuperaMix
Cruza el XML de tu colección de Rekordbox con carpetas de música y COPIA a una carpeta aparte las canciones que coinciden.
Nunca borra ni mueve nada. Genera `informe_recuperamix.csv` y `faltan.txt`.

Uso: abre la app, elige el XML, la carpeta destino y las carpetas de origen. Empieza con "Solo simular".
CLI: `python3 recuperamix.py coleccion.xml ~/Recuperada ~/Downloads/carpeta1 ~/Downloads/carpeta2`

## Cómo decide
Cada archivo candidato recibe puntos: nombre igual al del XML (100), título o artista+título igual al nombre (90), artista y título dentro del nombre (60-80). El tamaño en bytes del XML suma +50 si es idéntico y +15 si está dentro del 1 %. Si hay varias candidatas con puntaje parecido, la pista queda marcada para revisar (revisar.txt, columna "Revisar" del informe).

## Copiar o mover
Por defecto copia. Con "Mover" los archivos coincidentes salen de la carpeta de origen y pasan al destino, de modo que en el origen solo quedan los que no coincidieron. Nunca pisa archivos; entre discos distintos copia, verifica el tamaño y solo entonces quita el original. Guarda `movimientos_FECHA.csv` en el destino y el botón "Deshacer último movimiento" (o `python3 recuperamix.py --deshacer CARPETA_DESTINO`) los devuelve a su sitio. Las alternativas dudosas siempre se copian, nunca se mueven.

## Aplicar el título y el nombre del XML
Opciones "Escribir título del XML en la etiqueta" y "Renombrar archivo como en el XML". Solo se aplican a coincidencias seguras (confianza alta o muy alta y sin varias candidatas parecidas). Solo se cambia la etiqueta TITLE (el resto, como el comentario "Energy N", no se toca). Se escribe en la copia del destino, se verifica leyendo de vuelta y, en modo mover, el original solo se quita si todo salió bien. Si la etiqueta falla (formato sin soporte), el archivo pasa sin etiquetar y queda anotado en el informe. Requiere `mutagen` (`python3 -m pip install mutagen`); la app compilada ya lo trae.

## Cruce con BPM y etiquetas
El BPM inicial del título del XML (p. ej. "94. LA BARRIA - ...") y el campo AverageBpm no se exigen, pero suman puntos si aparecen en el nombre o en el título del archivo. Si mutagen está instalado, también se lee la etiqueta de título de cada archivo (casilla "Leer también el título de la etiqueta"). El renombrado usa el título del XML: `94. LA BARRIA - WISIN - BREAK - ROBIN RAMOS.mp3`.
