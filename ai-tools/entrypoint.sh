#!/bin/bash
set -e

# Apache im Hintergrund starten
# altes PID-File nach "docker restart" entfernen, sonst startet Apache evtl. nicht
rm -f /run/apache2/httpd.pid
httpd -k start

# Das eigentliche CMD (bash) im Vordergrund ausführen
exec "$@"
