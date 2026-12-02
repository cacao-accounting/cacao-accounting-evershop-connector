# Fase 0C — resultados y límites operativos

**Fecha:** 2026-12-02  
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
`manual_review`. Un timeout de reembolso también queda en revisión manual: la
API de EverShop/proveedor no ofrece una clave de idempotencia estable que haga
seguro repetir una petición ambigua. Los fallos transitorios de cancelación se
reintentan con backoff y consulta remota antes de volver a actuar.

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
  se reintenta automáticamente.
- Unit tests de webhook firmado: deduplicación, saneamiento de PII, payload
  escalar inválido y reconciliación de eventos fuera de orden.
- Prueba live disponible para HTTPS, autenticación, publicación de catálogo y
  consulta GraphQL de SKU único contra el servicio local EverShop v2.4.0.
- En el host de producción se repitió la publicación por `https://kityshop.online`
  y pasó. El checkout real no pasó: EverShop devuelve `cartId` sin guiones,
  pero luego valida el UUID con formato canónico; al normalizarlo para continuar,
  el checkout falla con `Field resolvers returned different value -
  payment_method, cod, null`. Es una incompatibilidad reproducible del runtime
  EverShop instalado; no se parcheó ni se mantiene un fork.
- CI del repositorio: Ruff, Black y suite pytest. El resultado del último
  workflow publicado antes de estos cambios fue verde; el commit de esta
  estabilización requiere su propio workflow después de publicarse.
- Verificación local de esta revisión: `58 passed, 1 skipped` en pytest,
  Ruff y Black sin errores. El caso omitido es la prueba live parametrizada,
  porque requiere una orden externa identificada; el checkout de prueba se
  ejecutó aparte y quedó fallido por el contrato descrito arriba.

La importación y compensación de una orden **no se declara verificada en vivo**:
el checkout actual no permite crear el pedido de prueba. La prueba de catálogo
no sustituye esa evidencia. La certificación queda en No-Go hasta corregir el
contrato de checkout de EverShop y repetir checkout, importación y compensación.

## No-go pendientes para operación de clientes

1. La cola se procesa actualmente desde la acción administrativa «Procesar
   pendientes»; no hay un worker/scheduler del plugin que garantice ejecución
   automática y recuperación sin intervención.
2. El Core no expone una operación pública para cancelar una orden de venta en
   borrador que reservó stock. Por eso, cancelaciones externas posteriores a la
   importación requieren revisión y flujo manual en Cacao para no liberar stock
   ni alterar contabilidad mediante acceso privado a tablas.
3. Falta la prueba concurrente del conector sobre PostgreSQL real y el escenario
   POS vs EverShop de la matriz aprobada. La suite estándar usa SQLite en
   memoria; no constituye esa certificación.
4. No hay prueba live documentada de rechazo por stock, cancelación, reembolso,
   webhook de esos cambios ni recuperación tras reinicio.
5. La actualización de cantidades en EverShop permanece desactivada por
   defecto. La fase 0B observó que las escrituras absolutas pueden restaurar
   unidades vendidas y que la cancelación remota puede incrementar cantidad con
   `manage_stock=false`.
6. El trabajo de compensación depende de la interacción manual de un operador.
   La disponibilidad no debe anunciarse como garantizada en checkout: EverShop
   todavía puede aceptar un pedido que Cacao rechace posteriormente.

Estos límites no introducen cambios al Core ni migraciones productivas. El
incidente utiliza una tabla nueva propiedad del plugin, creada junto con sus
otras tablas al cargar el módulo.

## Referencias

- [Contrato y brechas fase 0](phase-0-contracts-and-gaps.md)
- [Resultados runtime fase 0B](phase-0b-results.md)
- [Estado de entrega anterior](phase-0c-status.md)
- [Issue de compensación](https://github.com/cacao-accounting/cacao-accounting-evershop-connector/issues/1)
