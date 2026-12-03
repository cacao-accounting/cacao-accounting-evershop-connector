#!/usr/bin/env bash
set -euo pipefail

interval_minutes="${1:-5}"
if [[ ! "${interval_minutes}" =~ ^[1-9][0-9]*$ ]]; then
  echo "Uso: $0 [intervalo_en_minutos_positivo]" >&2
  exit 2
fi
if [[ "${EUID}" -ne 0 ]]; then
  echo "Ejecute este instalador como root." >&2
  exit 2
fi
if [[ ! -x /opt/cacao-cloud-venv/bin/cacao-evershop-sync-inventory ]]; then
  echo "No existe el comando de inventario en /opt/cacao-cloud-venv; instale primero el paquete del plugin." >&2
  exit 1
fi
if [[ ! -x /opt/cacao-cloud-venv/bin/cacao-evershop-process-compensations ]]; then
  echo "No existe el comando de compensaciones en /opt/cacao-cloud-venv; instale primero el paquete actualizado del plugin." >&2
  exit 1
fi
if [[ ! -r /etc/cacao-accounting-cloud.env ]]; then
  echo "No se puede leer /etc/cacao-accounting-cloud.env." >&2
  exit 1
fi

unit_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -m 0644 "${unit_dir}/cacao-evershop-inventory-sync.service" /etc/systemd/system/
install -m 0644 "${unit_dir}/cacao-evershop-inventory-sync.timer" /etc/systemd/system/
install -m 0644 "${unit_dir}/cacao-evershop-process-compensations.service" /etc/systemd/system/
install -m 0644 "${unit_dir}/cacao-evershop-process-compensations.timer" /etc/systemd/system/
install -d -m 0755 /etc/systemd/system/cacao-evershop-inventory-sync.timer.d
install -d -m 0755 /etc/systemd/system/cacao-evershop-process-compensations.timer.d
cat > /etc/systemd/system/cacao-evershop-inventory-sync.timer.d/interval.conf <<EOF
[Timer]
OnUnitActiveSec=${interval_minutes}min
EOF
cat > /etc/systemd/system/cacao-evershop-process-compensations.timer.d/interval.conf <<EOF
[Timer]
OnUnitActiveSec=${interval_minutes}min
EOF

systemctl daemon-reload
systemctl enable cacao-evershop-inventory-sync.timer cacao-evershop-process-compensations.timer
systemctl restart cacao-evershop-inventory-sync.timer cacao-evershop-process-compensations.timer
printf 'Timers EverShop habilitados cada %s minuto(s).\n' "${interval_minutes}"
systemctl list-timers cacao-evershop-inventory-sync.timer cacao-evershop-process-compensations.timer --no-pager
