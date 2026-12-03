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
systemd. El instalador también habilita el procesador oneshot de compensaciones
al mismo intervalo; procesa únicamente incidencias durables `pending`/`retry`
de conexiones activas. No vuelve a enviar reembolsos con resultado ambiguo: los
reconcilia por API y deja revisión manual cuando no puede confirmar un reembolso
total. Los pagos offline y estados desconocidos también requieren revisión.
Una conexión con disponibilidad deshabilitada no se sincroniza.
La primera ejecución ocurre dos minutos después de activar los timers; las
siguientes respetan el intervalo configurado.

Para inspeccionar o ejecutar el trabajo:

```bash
systemctl list-timers cacao-evershop-inventory-sync.timer
systemctl list-timers cacao-evershop-process-compensations.timer
sudo systemctl start cacao-evershop-inventory-sync.service
journalctl -u cacao-evershop-inventory-sync.service
sudo systemctl start cacao-evershop-process-compensations.service
journalctl -u cacao-evershop-process-compensations.service
```

El intervalo se puede cambiar ejecutando de nuevo el instalador con otro número
positivo, por ejemplo `sudo deploy/systemd/install.sh 10`. Para detenerlo sin
desinstalarlo:

```bash
sudo systemctl disable --now cacao-evershop-inventory-sync.timer
sudo systemctl disable --now cacao-evershop-process-compensations.timer
```

El bloqueo `FOR UPDATE SKIP LOCKED` en PostgreSQL evita que dos ejecuciones
tomen la misma incidencia mientras una petición remota está en curso. El
servicio procesa hasta diez incidencias por conexión en cada ejecución; las
siguientes quedan para el próximo ciclo. Una caída del proceso libera el lock y
la incidencia durable sigue disponible para recuperación.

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
