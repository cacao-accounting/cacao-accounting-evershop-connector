# Sincronización periódica de disponibilidad

El comando `cacao-evershop-sync-inventory` es una ejecución única. Consulta las
conexiones activas con **Publicar disponibilidad** habilitado y publica solo
`manage_stock`, `qty` y `stock_availability` de los SKU seleccionados. No cambia
precios, descripciones, atributos ni imágenes. El botón **Sincronizar** del
catálogo sigue disponible para una ejecución inmediata bajo demanda.

## Instalación en el servidor Cacao

Instale primero la versión del plugin que contiene el comando en el entorno
Python del servicio Cacao; desde el checkout del repositorio:

```bash
/opt/cacao-cloud-venv/bin/pip install . --no-deps
sudo deploy/systemd/install.sh 5
```

El argumento `5` configura el intervalo en minutos. Si se omite, se usan cinco
minutos. El servicio oneshot reutiliza `/etc/cacao-accounting-cloud.env`, espera
a `cacao-accounting-cloud.service` y registra su salida en el journal de
systemd. Una conexión con disponibilidad deshabilitada no se sincroniza.

Para inspeccionar o ejecutar el trabajo:

```bash
systemctl list-timers cacao-evershop-inventory-sync.timer
sudo systemctl start cacao-evershop-inventory-sync.service
journalctl -u cacao-evershop-inventory-sync.service
```

El intervalo se puede cambiar ejecutando de nuevo el instalador con otro número
positivo, por ejemplo `sudo deploy/systemd/install.sh 10`. Para detenerlo sin
desinstalarlo:

```bash
sudo systemctl disable --now cacao-evershop-inventory-sync.timer
```

## Alcance y seguridad de inventario

El timer da una actualización periódica; el retraso máximo nominal es el
intervalo configurado más el tiempo de ejecución y la precisión del timer. No
es un webhook instantáneo por cada movimiento. La opción **Publicar
disponibilidad** permanece desactivada por defecto porque EverShop usa
actualizaciones absolutas de cantidad que pueden competir con checkout. Cacao
valida y reserva cada pedido importado; la cantidad visible en EverShop no es una
garantía de disponibilidad ni elimina la ventana de sobreventa. Consulte
[`../../docs/phase-0c-results.md`](../../docs/phase-0c-results.md) antes de
activarla.
