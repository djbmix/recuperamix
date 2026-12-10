# RecuperaMix
Cruza el XML de tu colección de Rekordbox con carpetas de música y COPIA a una carpeta aparte las canciones que coinciden.
Nunca borra ni mueve nada. Genera `informe_recuperamix.csv` y `faltan.txt`.

Uso: abre la app, elige el XML, la carpeta destino y las carpetas de origen. Empieza con "Solo simular".
CLI: `python3 recuperamix.py coleccion.xml ~/Recuperada ~/Downloads/carpeta1 ~/Downloads/carpeta2`

## Cómo decide
Cada archivo candidato recibe puntos: nombre igual al del XML (100), título o artista+título igual al nombre (90), artista y título dentro del nombre (60-80). El tamaño en bytes del XML suma +50 si es idéntico y +15 si está dentro del 1 %. Si hay varias candidatas con puntaje parecido, la pista queda marcada para revisar (revisar.txt, columna "Revisar" del informe).

## Copiar o mover
Por defecto copia. Con "Mover" los archivos coincidentes salen de la carpeta de origen y pasan al destino, de modo que en el origen solo quedan los que no coincidieron. Nunca pisa archivos; entre discos distintos copia, verifica el tamaño y solo entonces quita el original. Guarda `movimientos_FECHA.csv` en el destino y el botón "Deshacer último movimiento" (o `python3 recuperamix.py --deshacer CARPETA_DESTINO`) los devuelve a su sitio. Las alternativas dudosas siempre se copian, nunca se mueven.
