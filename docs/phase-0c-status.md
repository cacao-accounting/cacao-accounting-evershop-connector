# Estado de entrega del conector EverShop

**Fecha:** 2026-12-02
**EverShop verificado:** v2.4.0, commit `2112081`

## Funcionalidad verificada

- Conexión autenticada por HTTPS con EverShop.
- Publicación del catálogo y asociación de SKU externos.
- Administración de propiedades de artículos y grupos de variantes desde
  **EverShop → Catálogo**, usando los servicios públicos de catálogo de Cacao
  Accounting y registrando cambios en Audit Trail.
- Importación de pedidos a órdenes de venta en borrador de Cacao con reserva
  atómica de existencias. La orden sigue el flujo estándar del core y no se
  aprueba automáticamente.
- Sincronización de inventario desactivada por defecto.

La última prueba live de catálogo pasó contra la instancia de EverShop del POC.
La prueba de importación de pedido requiere `EVERSHOP_LIVE_ORDER_ID`; el pedido
del POC anterior ya no está en la base activa, por lo que no se debe interpretar
la prueba de catálogo como verificación live de importación.

## Límite de inventario pendiente

La prueba runtime documentada en `phase-0b-results.md` encontró que una
publicación absoluta de cantidades puede restaurar stock ya vendido, y que la
cancelación de EverShop puede incrementar cantidad aunque el producto no
gestione existencias. Por eso el conector no publica disponibilidad de forma
automática.

La API de reserva transaccional del core (#2435) ya se usa al importar pedidos.
Una reserva insuficiente revierte en conjunto la orden y el mapeo externo. La
aprobación O2C conserva la reserva existente; el rechazo o la cancelación de la
orden la libera por los flujos normales de Cacao. La sincronización de
disponibilidad permanece desactivada por defecto porque EverShop puede vender
existencias concurrentemente durante el checkout.

## Operación

1. Configurar compañía, usuario técnico, lista de precios, bodega, moneda,
   grupo de atributos y paquete en la pantalla del conector.
2. Probar conexión y seleccionar los artículos que se publicarán.
3. Sincronizar el catálogo y verificar sus mapeos.
4. Configurar el webhook de pedidos y revisar los borradores importados y su
   reserva de existencias en Cacao antes de aprobarlos mediante O2C.
5. Administrar propiedades y variantes desde la pantalla de Catálogo.

El conector está listo para integración de catálogo y recepción de pedidos
bajo revisión operativa. La sincronización bidireccional de inventario y el
ciclo completo de cancelación/reembolso quedan pendientes de la API del core y
de pruebas live específicas.
