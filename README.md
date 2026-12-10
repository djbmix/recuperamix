# RecuperaMix
Cruza el XML de tu colección de Rekordbox con carpetas de música y lleva a una carpeta aparte las canciones que coinciden.

## Uso
1. Elige el XML, las carpetas con música y la carpeta destino.
2. Elige **Copiar** o **Mover**. Empieza con «Solo simular».
3. «Renombrar» pone como nombre de archivo y como título (etiqueta) el título que tiene la canción en el XML (sin su extensión .mp3 si la trae). Al **mover** siempre se renombra.

## Cómo decide
Cada archivo candidato recibe puntos: nombre de archivo guardado en el XML (100/95), título del XML igual al nombre o a la etiqueta del archivo (90), palabras en común (hasta 85). Suman el BPM inicial del título ("94. ...") o AverageBpm si aparece (+10) y el tamaño idéntico (+50). Se ignoran mayúsculas, acentos, "feat/ft" y "www/com".
Si hay varias candidatas parecidas, o la coincidencia es débil, es **dudosa**: al mover se queda en el origen y aparece en `revisar.txt`; al copiar se copia sin renombrar.

## Seguridad
Nunca pisa archivos. Entre discos distintos copia, verifica y solo entonces quita el original. La etiqueta se escribe en la copia y se verifica. Mover guarda `movimientos_FECHA.csv`; el botón «Deshacer último movimiento» (o `python3 recuperamix.py --deshacer CARPETA_DESTINO`) devuelve todo a su sitio, con su nombre y título anteriores.
Las canciones que ya están en la carpeta destino (de una pasada anterior) se reconocen y no se duplican.

## Archivos que genera en el destino
`informe_recuperamix.csv`, `faltan.txt`, `revisar.txt` y, al mover, `movimientos_FECHA.csv`.

CLI: `python3 recuperamix.py coleccion.xml DESTINO ORIGEN1 ORIGEN2 [--simular] [--mover] [--renombrar]`
Para escribir títulos hace falta `mutagen` (`python3 -m pip install mutagen`); la app compilada ya lo trae.
