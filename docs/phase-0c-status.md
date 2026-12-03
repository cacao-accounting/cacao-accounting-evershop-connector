# Estado de entrega del conector EverShop

**Fecha de validación:** 2026-12-03
**EverShop objetivo:** v2.4.0, commit `2112081`
**Estado:** flujo de catálogo, checkout COD, rechazo por stock y cancelación
validados en vivo; **No-Go para operación desatendida** mientras sigan
pendientes las limitaciones operativas de la fase 0C.

## Funcionalidad verificada

- Conexión administrativa HTTPS con la tienda pública `kityshop.online`.
- Publicación de catálogo y asociación de SKU externos.
- Gestión de propiedades y grupos de variantes desde **EverShop → Catálogo**,
  mediante servicios públicos de catálogo de Cacao Accounting.
- Importación a órdenes de venta en borrador de Cacao y reserva atómica de
  existencias mediante el servicio O2C del Core. La orden no se aprueba
  automáticamente.
- Checkout físico real con pago contra entrega, rechazo simulado por falta de
  existencias en Cacao y cancelación confirmada del pedido en EverShop.
- Publicación manual de disponibilidad: la prueba live actualizó EverShop de 10
  a 7 unidades después de reservar 3 unidades en Cacao.
- Sincronización periódica mediante un comando Python de una sola ejecución y
  timer systemd configurable. Se mantiene el botón **Sincronizar** para operar
  bajo demanda.
- Timer systemd para inventario y compensaciones instalado y activo en este host
  cada 5 minutos. El oneshot de compensaciones terminó correctamente; no hay
  conexiones EverShop activas configuradas en Cacao.
- Dos pedidos EverShop concurrentes por la última unidad y una venta directa
  del Core/POS concurrente con EverShop: PostgreSQL permitió exactamente una
  reserva en cada carrera.

La prueba de checkout normalizó el UUID compacto que EverShop devuelve antes de
llamar las rutas administrativas; las lecturas y la ruta de cancelación
funcionaron con el UUID canónico. El producto de prueba se creó con el
`package_id` existente en la tienda (`1`). La configuración temporal usada por
la prueba (moneda NIO y COD habilitado) se restauró al terminar: USD y COD
deshabilitado.

## Inventario: alcance exacto de la validación

La actualización de cantidades **funciona al ejecutar la sincronización**:
lee disponibilidad desde `StockBin`, descuenta reservas y compromisos externos
conocidos y publica en EverShop solo los campos de inventario. La validación
live comprobó 10 → 7 unidades por HTTPS usando la tarea de inventario.

El timer ejecuta la actualización periódicamente (5 minutos por defecto,
configurable al instalar); no es una actualización instantánea disparada por
cada venta, recepción, ajuste o reserva. Además, EverShop acepta escrituras
absolutas de `qty` que pueden competir con su checkout y restaurar unidades
vendidas; por eso la opción sigue desactivada por defecto. No debe anunciarse
disponibilidad garantizada en checkout.

## Evidencia y comandos

La matriz, resultados completos y límites se registran en
[`phase-0c-results.md`](phase-0c-results.md). Los casos live están en
`tests/test_live_evershop.py`; las carreras PostgreSQL están en
`tests/test_services.py`. Para habilitar los casos live se configuran las
variables `EVERSHOP_LIVE_URL`, `EVERSHOP_LIVE_EMAIL`, `EVERSHOP_LIVE_PASSWORD`,
`EVERSHOP_LIVE_CA`, `EVERSHOP_ATTRIBUTE_GROUP_ID` y `EVERSHOP_PACKAGE_ID`; los
casos que crean checkout y pedidos requieren además `EVERSHOP_LIVE_COMPENSATION=1`.
La prueba de actualización de inventario requiere
`EVERSHOP_LIVE_INVENTORY=1`. Nunca se deben guardar credenciales en el
repositorio.

## No-Go pendiente

No se considera listo para clientes que dependan de automatización desatendida:

1. El timer procesa compensaciones `pending`/`retry` con bloqueo de fila en
   PostgreSQL y el timer de inventario publica solo si la conexión lo habilita.
   Los trabajos generales de catálogo y pedidos aún requieren procesamiento
   desde la pantalla administrativa.
2. Una cancelación externa posterior a la importación requiere revisión manual
   para preservar el flujo O2C y sus reservas.
3. No hay una confirmación live de reembolso de un pago capturado; los métodos
   offline, parciales o estados ambiguos requieren revisión manual.
4. EverShop envía las notificaciones de cancelación/reembolso con sus
   suscriptores nativos, pero este host no tiene servicio de correo registrado,
   por lo que falta verificar entrega al comprador.
5. No existe reconciliación automática de la disponibilidad remota tras una
   compensación.
6. La sincronización de disponibilidad es periódica, no por evento, y el PATCH
   absoluto remoto mantiene una carrera con los checkouts concurrentes.

Estos límites y la decisión de mantener la publicación de disponibilidad
desactivada están detallados en `phase-0c-results.md` y en la sección 9 del
manual.
