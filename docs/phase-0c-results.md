# Fase 0C — resultados y límites operativos

**Fecha:** 2026-12-03
**EverShop objetivo:** v2.4.0, commit `2112081`  
**Estado:** implementación parcial verificada; **no habilitar aún como flujo contable desatendido**.

## Decisión y garantías implementadas

Cacao Accounting sigue siendo la fuente de verdad del inventario. El conector
crea órdenes mediante `create_sales_order_from_lines(..., reserve_stock=True)`
del Core. Si el Core rechaza la reserva por falta de existencias, la transacción
anidada revierte la orden, no se persiste una venta sin reserva y el plugin
registra un mapeo rechazado más una compensación durable identificada por
conexión y UUID externo. Las entregas repetidas no crean una segunda incidencia.

El procesador de compensaciones relee primero el pedido remoto. Puede cancelar
pedidos con pago pendiente. Para pagos ya cobrados, solo llama al endpoint de
reembolso si EverShop expone `canRefund`; exige la confirmación de reembolso
total en la respuesta. Los métodos offline y estados desconocidos quedan en
`manual_review`. Si una petición de reembolso agota el tiempo, el conector
consulta el pedido una vez: completa la compensación solo si EverShop confirma
un reembolso total; en otro caso queda en revisión manual y nunca repite la
petición ambigua, porque EverShop/proveedor no ofrece una clave de idempotencia
estable. Los fallos transitorios de cancelación se reintentan con backoff y
consulta remota antes de volver a actuar.

Los eventos de estado se reconcilian consultando el estado actual de EverShop,
no confiando en el orden de entrega. Una cancelación o devolución externa de una
orden que ya existe en Cacao se marca `external_review`; el plugin no modifica
documentos ni ledgers del Core.

Los cuerpos de webhook se verifican con su contenido original y luego se
persisten reducidos a identificadores y metadatos de estado. No se retienen
direcciones, nombres ni correo del comprador. JSON firmado que no sea un objeto
se rechaza con error controlado.

## Evidencia de pruebas

- Unit tests del rechazo por falta de stock: rollback de `SalesOrder`, reserva
  sin cambios y creación de incidente idempotente.
- Unit tests de cancelación pendiente y timeout de reembolso; el timeout nunca
  se reintenta automáticamente, y el estado remoto de reembolso total se
  reconcilia sin duplicar la petición.
- El procesador oneshot de compensaciones consulta solo conexiones activas,
  muestra estados manuales en el journal y deja las incidencias durables
  recuperables. PostgreSQL `FOR UPDATE SKIP LOCKED` evita que workers
  concurrentes tomen la misma incidencia.
- Unit tests de webhook firmado: deduplicación, saneamiento de PII, payload
  escalar inválido y reconciliación de eventos fuera de orden.
- PostgreSQL real: el lock `FOR UPDATE SKIP LOCKED` hizo que dos workers
  concurrentes no procesaran la misma compensación. Junto con las dos carreras
  de reserva Core/POS ↔ EverShop, las 3 pruebas enfocadas pasaron.
- Prueba live por HTTPS contra `https://kityshop.online`: conexión autenticada,
  publicación y lectura del producto, checkout de un artículo físico con COD,
  rechazo simulado por `InsufficientStockError` y cancelación del pedido
  confirmada en EverShop. **Pasó.** La configuración temporal de moneda NIO y
  COD se restauró a USD y COD deshabilitado. El UUID compacto de EverShop se
  normalizó a formato canónico antes de leer o cancelar la orden.
- Prueba live de disponibilidad: se publicó un SKU con 10 unidades disponibles
  en Cacao; después de reservar 3 en `StockBin`, la tarea `sync_inventory`
  actualizó únicamente la disponibilidad de EverShop a 7 unidades y el producto
  siguió disponible. **Pasó.** El SKU de prueba se despublicó al terminar.
- La UI ofrece el botón **Sincronizar** para sincronizar el catálogo bajo demanda.
  La prueba de ruta comprobó que, con disponibilidad habilitada, el botón
  publicó las 7 unidades vigentes. El comando `cacao-evershop-sync-inventory`
  y las unidades de systemd ejecutan una sincronización periódica independiente
  del catálogo; el timer usa 5 minutos por defecto y admite configuración en
  minutos al instalarlo.
- Dos pruebas de carrera de reserva sobre PostgreSQL real y bases de prueba desechables:
  (1) dos pedidos EverShop compiten por una unidad y solo uno reserva; (2) una
  operación del Core/POS compite con EverShop y solo una reserva. **2 pasaron**
  contra PostgreSQL real. La suite completa del plugin contra PostgreSQL pasó
  (`62 passed, 2 skipped`) antes de añadir `sync_inventory` y el comando del
  timer; tras esos cambios, las dos carreras y `sync_inventory` se volvieron a
  ejecutar contra PostgreSQL: **3 pasaron**.
- Suite local SQLite actual: `64 passed, 6 skipped`. Ruff y Black sin errores.
- Prueba live de checkout y compensación COD: `1 passed`; la configuración
  temporal de EverShop se restauró a USD y COD deshabilitado.
- Prueba live de actualización de inventario: `1 passed` contra
  `https://kityshop.online`.
- `systemd-analyze verify` validó los cuatro units y `bash -n` validó el
  instalador. El paquete se instaló en `/opt/cacao-cloud-venv`; los timers de
  inventario y compensaciones quedaron habilitados en este host cada 5 minutos.
  El servicio de compensaciones oneshot terminó con éxito. Cacao reporta 0
  conexiones EverShop activas, por lo que no se ejecutaron cancelaciones ni
  reembolsos live; tampoco hay productos cuya disponibilidad publicar.
- Reconciliación del estado remoto de reembolso cubierta por 3 pruebas enfocadas
  (`3 passed`).

La importación y compensación COD **sí tienen evidencia live**. El flujo de
reembolso de un pago capturado aún no tiene confirmación live y conserva revisión
manual ante una respuesta ambigua.

## No-go pendientes para operación de clientes

1. El timer periódico ejecuta compensaciones durables, pero los trabajos
   generales de catálogo y pedidos todavía requieren procesamiento manual.
2. El Core no ofrece a este plugin un servicio backend público para cancelar
   una orden enlazada. El operador puede usar la acción nativa **Cancelar** en
   Cacao cuando el estado y las relaciones lo permiten; las órdenes con
   documentos derivados requieren resolverlos primero mediante O2C.
3. La carrera PostgreSQL entre EverShop y Core/POS ya pasó. Falta probar un PATCH
   de disponibilidad concurrente con checkout; la fase 0B mostró que una
   escritura absoluta puede restaurar una unidad vendida.
4. El checkout físico COD, el rechazo por stock y la cancelación live ya pasaron.
   Falta un reembolso live de pago capturado y una prueba live de webhook de
   cambio de estado. La recuperación tras reinicio queda cubierta por la cola
   durable y el timer, aunque todavía no se ha simulado una caída abrupta live.
5. La actualización de cantidades en EverShop permanece desactivada por
   defecto. La fase 0B observó que las escrituras absolutas pueden restaurar
   unidades vendidas y que la cancelación remota puede incrementar cantidad con
   `manage_stock=false`.
6. La sincronización de disponibilidad es periódica y no garantiza stock en
   checkout: EverShop todavía puede aceptar un pedido que Cacao rechace
   posteriormente.
7. El servicio de correo no está registrado en la tienda publicada. EverShop
   contiene notificaciones nativas, pero falta validar su entrega real al
   comprador y el comportamiento cuando el correo no está disponible.

Estos límites no introducen cambios al Core ni migraciones productivas. El
incidente utiliza una tabla nueva propiedad del plugin, creada junto con sus
otras tablas al cargar el módulo.

## Referencias

- [Contrato y brechas fase 0](phase-0-contracts-and-gaps.md)
- [Resultados runtime fase 0B](phase-0b-results.md)
- [Estado de entrega anterior](phase-0c-status.md)
- [Issue de compensación](https://github.com/cacao-accounting/cacao-accounting-evershop-connector/issues/1)
