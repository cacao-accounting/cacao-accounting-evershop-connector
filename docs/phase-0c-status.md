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
- Los artículos físicos siguen disponibles en EverShop cuando la sincronización
  de existencias está desactivada; Cacao no envía una cantidad cero que los
  marque agotados. Esto no elimina el riesgo de sobreventa del checkout.

La publicación live de catálogo por HTTPS en `https://kityshop.online` pasó. El
checkout real fue probado y falló por incompatibilidades del runtime EverShop:
la API devuelve un UUID compacto que su ruta de checkout rechaza y, al enviar el
UUID canónico, el checkout falla con `Field resolvers returned different value
- payment_method, cod, null`. Por eso no existe todavía evidencia live de
importación o compensación de pedidos.

La suite del plugin y el workflow de este cambio deben quedar registrados en
`phase-0c-results.md` al cerrar la revisión. El workflow `CI` ejecuta Ruff,
Black y las pruebas unitarias para pushes a `main` y pull requests.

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

El conector aún no está certificado para pedidos de clientes. El estado es
No-Go hasta resolver el checkout real de EverShop, demostrar importación y
compensación, y completar las pruebas PostgreSQL concurrentes y de recuperación
descritas en `phase-0c-results.md`.
