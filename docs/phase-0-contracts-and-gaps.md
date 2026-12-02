# Phase 0 — Contratos EverShop y brechas del core Cacao

**Proyecto:** `cacao-accounting-evershop-connector`  
**Fecha:** 2026-12-02  
**Estado:** Borrador de partida — verificación estática completada; POC runtime pendiente  
**Alcance:** Fase 0 del `plan.md`. Sin código productivo. Sin modificar la semántica O2C/I2F/R2R/CTM.  
**POC operativo:** ver `docs/phase-0b-runtime-poc.md`.

---

## 1. Resumen ejecutivo

La integración es viable en su dirección general: Cacao publica catálogo, precios y disponibilidad; EverShop administra la tienda, el carrito, el checkout y la experiencia del comprador; Cacao importa pedidos y crea órdenes de venta mediante sus servicios O2C.

Pero hay **tres hallazgos que cambian el plan**:

1. **EverShop v2.4.0 no garantiza prevención de sobreventa.** La validación de stock ocurre al agregar/actualizar líneas del carrito, sin lock; el descuento real es un trigger SQL que resta sin comprobar `qty >= cantidad`. Dos checkouts concurrentes pueden dejar stock negativo. Un escritor externo que publique `qty` absoluta puede pisar descuentos ya confirmados.
2. **No existe un endpoint REST para importar pedidos externos.** El único camino público es crear un pedido desde un `cart_id`. Para Cacao, la importación debe basarse en webhooks + consultas GraphQL y en la creación de una `SalesOrder` interna, no en “crear el pedido en EverShop”.
3. **El core Cacao no tiene catálogo eCommerce ni una API interna de catálogo/precio/disponibilidad.** Además, la creación de órdenes de venta está acoplada a `request.form`. Ambos son cambios genéricos previos al plugin.

**Decisión propuesta:** continuar con el diseño y los cambios genéricos del core, pero **no declarar la integración apta para producción** hasta resolver el POC de concurrencia de inventario. Si el POC confirma sobreventa no mitigable dentro de las restricciones actuales, se requiere una decisión de negocio/técnica (aceptar el riesgo, cambiar el alcance o aprobar una extensión mínima del lado EverShop).

---

## 2. Método, versiones y entorno

| Elemento | Valor | Estado |
|---|---|---|
| EverShop auditado | `v2.4.0`, commit `2112081444dbf7f54b98639d5ea55b0db4a2c1dc` | Confirmado en código |
| Cacao auditado | rama `main`, commit `e925d901` | Confirmado en código |
| Especificación | `/root/cacao-accounting-evershop-connector/plan.md` | Confirmado |
| Instancia EverShop en ejecución | No disponible al redactar | Bloqueado |
| Host actual | ~1.9 GiB RAM, ~662 MiB disponibles, 9.9 GiB swap, Node 24.22.3, PostgreSQL local, sin Docker | Confirmado |
| Host objetivo del POC | 4 GB RAM + swap, PostgreSQL local, sin Docker | Propuesto |

**Método:** lectura directa de código fuente, migraciones, esquemas JSON y `route.json`; contraste puntual con documentación pública. Cada afirmación se marca como:

- **[V]** verificada en código.
- **[I]** inferida de documentación o del diseño.
- **[?]** no verificada / requiere runtime.

> **Corrección respecto a borradores previos:** el endpoint GraphQL administrativo real es **`/api/admin/graphql`** (las rutas declaradas se montan bajo `/api`). No existen las queries `productBySku`, `productByUuid` ni `orderByNumber` en esta versión.

---

## 3. Contrato EverShop v2.4.0

### 3.1 Autenticación y autorización

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Login admin | `POST /api/user/tokens`; devuelve `accessToken` y `refreshToken` | `packages/evershop/src/modules/auth/api/getUserToken/route.json`, `generateToken.ts:36-49` | [V] |
| Refresh admin | `POST /api/user/token/refresh`; recibe `refreshToken`, devuelve **solo** `accessToken` | `.../refreshUserToken/route.json`, `refreshToken.ts:45-55` | [V] |
| Sesión admin | `POST /api/user/session/tokens`; devuelve access + refresh | `.../sessionTokens/route.json`, `sessionTokens.ts:43-50` | [V] |
| Transporte | `Authorization: Bearer <token>` | middleware `auth/api/global/[context]jwtUserAuth[getCurrentUser].ts` | [V] |
| Claims | `tokenType=admin`, `tokenKind=access|refresh`, `iss` (`JWT_ISSUER`, default `evershop`), `aud=admin` | `lib/util/jwt.ts:17-22,80-92,153-165` | [V] |
| Expiración | Access admin 900 s; refresh admin 54 000 s por defecto | `lib/util/jwt.ts:17-22` | [V] |
| Rotación de refresh | No rota: el refresh devuelve solo un access nuevo | `refreshToken.ts:45-55` | [V] |
| Revocación de refresh | No se observa denylist; solo se revalida `admin_user.status = 1` | `refreshToken.ts:26-55` | [V] / riesgo |
| Permisos | Autorización por `route.id` contra el rol; rol `*` concede todo | `auth/api/global/[getCurrentUser]auth.ts:33-50` | [V] |
| GraphQL admin | `GET|POST /api/admin/graphql`, `access: private` | `graphql/api/adminGraphql/route.json:1-5` | [V] |

**Implicación:** el conector necesita un `admin_user` dedicado. El token de acceso dura 15 minutos; hay que refrescar con el refresh token y reutilizarlo. No se debe asumir rotación ni revocación inmediata. El alcance real de permisos debe inventariarse antes de producción; si no hay granularidad suficiente, se documenta el riesgo y se solicita decisión (plan §10, §12).

### 3.2 Convenciones de la API

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Prefijo | Toda ruta declarada en `route.json` se monta bajo `/api` | `lib/router/scanForRoutes.js:46-48` | [V] |
| Validación | JSON Schema/Ajv por ruta; `additionalProperties` decide si acepta campos extra | `scanForRoutes.js:35-68` | [V] |
| Envelope éxito | `{ "data": { ...recurso, "links": [...] } }`, HTTP 200 | `catalog/api/createProduct/finish[apiResponse].ts:16-41`; `updateProduct/finish[apiResponse].ts:16-41` | [V] |
| Envelope error | `{ "error": { "status": <int>, "message": "<texto>" } }` | `oms/api/cancelOrder/cancelOrder.js:12-19`; `checkout/api/createOrder/placeOrder.js:78-86` | [V] |
| Filtros | `filters: [{ key, operation, value }]`; operadores `eq, neq, gt, gteq, lt, lteq, like, nlike, in, nin` | `lib/util/filterOperationMap.ts:1-25` | [V] |

### 3.3 Catálogo REST

| Operación | Endpoint | Notas | Evidencia | Estado |
|---|---|---|---|---|
| Crear producto | `POST /api/products` | Requiere `name,url_key,status,sku,qty,price,group_id,visibility`; si es enviable, `package_id` | `catalog/api/createProduct/route.json`; `catalog/services/product/createProduct.ts:55-87` | [V] |
| Actualizar producto | `PATCH /api/products/:id` | Parcial real: `required=[]`, `useDefaults=false`; un PATCH de precio no borra otros campos | `catalog/api/updateProduct/route.json`; `catalog/services/product/updateProduct.ts:34-51` | [V] |
| Borrar producto | `DELETE /api/products/:id` | — | `catalog/api/deleteProduct/route.json` | [V] |
| Crear atributo | `POST /api/attributes` | Requiere `attribute_code,attribute_name,type,is_required,display_on_frontend,groups` | `catalog/api/createAttribute/route.json`; `catalog/services/attribute/attributeDataSchema.json:103-121` | [V] |
| Actualizar/borrar atributo | `PATCH|DELETE /api/attributes/:id` | — | `catalog/api/updateAttribute/route.json`, `deleteAttribute/route.json` | [V] |
| Crear grupo de atributos | `POST /api/attributeGroups` | — | `catalog/api/createAttributeGroup/route.json` | [V] |
| Actualizar/borrar grupo | `PATCH|DELETE /api/attributeGroups/:id` | — | `catalog/api/updateAttributeGroup/route.json`, `deleteAttributeGroup/route.json` | [V] |
| Crear grupo de variantes | `POST /api/variantGroups` | `attribute_group_id` + `attribute_codes` (1–5 atributos tipo `select`) | `catalog/api/createVariantGroup/route.json`; `catalog/services/variant/createVariantGroup.ts:9-31` | [V] |
| Añadir ítem a grupo | `POST /api/variantGroups/:id/items` | Payload mínimo `{ "product_id": "<id>" }` | `catalog/api/addVariantItem/route.json`, `payloadSchema.json:1-10` | [V] |
| Desvincular variante | `DELETE /api/variants/:id` | — | `catalog/api/unlinkVariant/route.json` | [V] |
| Buscar variantes | `GET /api/variants` | — | `catalog/api/variantSearch/route.json` | [V] |
| Categorías/colecciones | `POST|PATCH|DELETE /api/categories...`, `/api/collections...` | Incluye agregar/quitar productos | `catalog/api/*Category*`, `*Collection*` | [V] |

**Reglas de producto [V]:**
- `price` y `extra_price` exigen máximo 2 decimales (`productDataSchema.json:376-386`).
- `sku` y `url_key` son únicos; las colisiones se traducen a errores legibles (`createProduct.ts:44-52`).
- Los productos variantes se crean como productos normales y luego se enlazan al grupo.

### 3.4 Inventario — hallazgo crítico

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Endpoint dedicado | **No existe** endpoint REST de inventario | No hay `*/inventory/route.json` | [V] |
| Lectura | `Product.inventory { qty, manageStock, stockAvailability, isInStock }` | `catalog/graphql/types/Product/Inventory/Inventory.graphql:1-12`; `Inventory.admin.graphql:1-3`; `Inventory.resolvers.js:3-9` | [V] |
| Escritura | Solo mediante `POST /api/products` y `PATCH /api/products/:id` (`qty`, `manage_stock`, `stock_availability`) | `createProduct.ts:91-97`; `updateProduct.ts:54-66` | [V] |
| Tipo de escritura | `update('product_inventory').given(...).where(product_inventory_product_id = ...)`; **absoluta, sin versión/CAS** | `updateProduct.ts:54-66` | [V] |
| Representación | `isInStock = (qty > 0 && stockAvailability) || manageStock === false` | `Inventory.resolvers.js:3-9` | [V] |
| Constraint de no negativo | La migración inicial define `qty INT NOT NULL DEFAULT 0` sin `CHECK (qty >= 0)` | `catalog/migration/Version-1.0.2.js:209-217` | [V] |

**Descuento en checkout [V]:**
- La validación ocurre al fijar la cantidad del carrito: si `manage_stock` y `product.qty < 1` → “out of stock”; si `product.qty < qty` → “not enough stock” (`checkout/services/cart/registerCartItemBaseFields.js:295-310`). Es una **lectura sin lock**.
- El descuento real ocurre en un trigger `AFTER INSERT` sobre `order_item`:
  ```sql
  UPDATE product_inventory
     SET qty = qty - NEW.qty
   WHERE product_inventory_product_id = NEW.product_id
     AND manage_stock = TRUE;
  ```
  (`checkout/migration/Version-1.0.13.ts:36-43`; original en `Version-1.0.2.js:7-30`).
- El trigger **no comprueba** `qty >= NEW.qty`, no usa `SELECT ... FOR UPDATE` ni CAS. Dos checkouts concurrentes que pasaron la validación pueden dejar `qty` negativo.
- No hay reserva de stock al añadir al carrito; el stock solo se descuenta al insertar el pedido.

**Cancelación/restock [V]:**
- `reStockAfterCancel` ejecuta `UPDATE product_inventory SET qty = qty + orderItem.qty ...` **sin comprobar `manage_stock`** (`oms/services/cancelOrder.ts:115-129`). Esto puede inflar stock de productos que no gestionan inventario.
- La cancelación es cancelable según flags de payment status y rollup de envío (`cancelOrder.ts:57-78`).

**Evento de inventario [V]:**
- Cualquier `UPDATE` sobre `product_inventory` dispara el evento `inventory_updated` (trigger en `catalog/migration/Version-1.0.17.ts:18-69`). Esto incluye las actualizaciones que haga el propio conector desde Cacao: hay que evitar bucles de eco y deduplicar.

**Conclusión:** EverShop v2.4.0 **no garantiza no-sobreventa bajo concurrencia**. El stock de EverShop debe tratarse como “best effort” y la fuente de verdad debe ser Cacao. La publicación de cantidades absolutas desde el ERP puede pisar descuentos ya confirmados. La mitigación no puede ser solo “reconciliación posterior”.

### 3.5 Pedidos y OMS

| Operación | Endpoint | Auth | Notas | Evidencia | Estado |
|---|---|---|---|---|---|
| Checkout completo | `POST /api/carts/:cart_id/checkout` | pública | Recibe datos de cliente/direcciones/pago/envío; `customer_id` se toma de la sesión, no del body | `checkout/api/cartCheckout/route.json`; `checkout.ts:14-74` | [V] |
| Crear pedido desde carrito | `POST /api/orders` | pública | Body mínimo `{ cart_id }` | `checkout/api/createOrder/route.json`, `payloadSchema.json` | [V] |
| Cancelar pedido | `POST /api/orders/:id/cancel` | privada | `reason` obligatorio | `oms/api/cancelOrder/route.json`, `payloadSchema.json:1-15` | [V] |
| Reembolsar | `POST /api/orders/:id/refunds` | privada | `amount` obligatorio, máximo 2 decimales | `oms/api/createOrderRefund/route.json`, `payloadSchema.json:1-19` | [V] |
| Capturar pago | `POST /api/orders/:id/capture` | privada | Depende de handler del método de pago | `oms/api/captureOrder/route.json` | [V] |
| Crear envío | `POST /api/orders/:id/shipments` | privada | `items[{order_item_id,qty}]` + `carrier` | `oms/api/createShipment/route.json`, `payloadSchema.json:1-22` | [V] |
| Actualizar envío | `PATCH /api/orders/:order_id/shipments/:shipment_id` | privada | `carrier`, `tracking_number` | `oms/api/updateShipment/route.json` | [V] |
| Marcar entregado | `POST /api/shipments/:shipment_uuid/markDelivered` | privada | — | `oms/api/markShipmentDelivered/route.json` | [V] |
| Cancelar envío | `POST /api/shipments/:uuid/cancel` | privada | — | `oms/api/cancelShipment/route.json` | [V] |

**Creación de pedido [V]:**
- `createOrder` abre transacción, valida el carrito, guarda `order`, guarda `order_item` (aquí dispara el trigger de stock), recomputa `shipment_status`, registra actividad, desactiva el carrito y hace commit/rollback (`checkout/services/orderCreator.ts:184-231`).
- `order_number = 10000 + last_order_id + 1` calculado dentro de la transacción, sin secuencia dedicada (`orderCreator.ts:134-151`). El constraint único no se verificó: **[?]** riesgo de colisión bajo concurrencia.
- `validateBeforeCreateOrder` solo comprueba `cart.hasError()`, carrito no vacío, direcciones, país, envío y guest checkout (`checkout/services/orderValidator.ts:9-161`). **No revalida stock contra `product_inventory` dentro de la transacción.**

**Estados [V]:**
- `order.status` se resuelve por `psoMapping` (payment status + shipment status → order status), con clamp para evitar retrocesos y salida de estados terminales (`oms/services/updateOrderStatus.ts:68-186,196-281`).
- `shipment_status` es un rollup: `pending`, `partially_shipped`, `shipped`, `partially_delivered`, `delivered`, `canceled` (`oms/services/updateShipmentStatus.ts:23-31`).
- Fases de envío: `shipped`, `delivered`, `canceled`; un envío nuevo nace en `shipped` (`updateShipmentStatus.ts:32-48`; `createShipment.ts:230-236`).
- `createShipment` usa `pg_advisory_xact_lock(hashtext('shipment:<orderId>'))` para serializar envíos del mismo pedido (`createShipment.ts:77-90`). Es el único control de concurrencia fuerte observado en OMS.

**Eventos de pedido [V]:**
- `order_created`: trigger DB al insertar `order` (`checkout/migration/Version-1.0.13.ts:45-57`). Puede ocurrir antes del pago.
- `order_placed`: se emite cuando el pago se acepta o el método es offline (`oms/services/markOrderPlaced.ts`, referenciado desde Stripe/PayPal).
- `order_status_updated`, `order_canceled`, `order_refunded`, `shipment_*`: ver §3.7.

### 3.6 GraphQL administrativo

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Endpoint | `GET|POST /api/admin/graphql`, privado | `graphql/api/adminGraphql/route.json:1-5` | [V] |
| Ejecución | Middleware parsea `{ query, variables }`, valida esquema y ejecuta; devuelve `{ data }` o primer error | `graphql/services/graphqlMiddleware.js:8-55` | [V] |
| Introspección | No se deshabilita explícitamente | middleware | [V] |
| Producto | `product(id: ID): Product` | `catalog/graphql/types/Product/Product.graphql:42-47` | [V] |
| Productos | `products(filters: [FilterInput]): ProductCollection` | ídem | [V] |
| Búsqueda | `productSearch: ProductSearch` | ídem | [V] |
| Pedido | `order(uuid: String!): Order` | `oms/graphql/types/Order/Order.graphql:216-224` | [V] |
| Pedidos admin | `orders(filters: [FilterInput]): OrderCollection` | `oms/graphql/types/Order/Order.admin.graphql:60-62` | [V] |
| Webhooks | `webhooks`, `webhook(id)`, `webhookDeliveries(...)` | `webhook/graphql/types/Webhook/Webhook.admin.graphql:57-70` | [V] |

**No existen [V]:** `productBySku`, `productByUuid`, `orderByNumber`. Para resolver SKU se usa `products(filters: [{ key: "sku", operation: "in", value: "SKU1,SKU2" }])`; para número de pedido, `orders(filters: [{ key: "number", operation: "eq", value: "..." }])`.

**Filtros de producto [V]** (`catalog/services/registerDefaultProductCollectionFilters.js:9-285`):
- `keyword` (`eq`, full-text), `min_price`/`max_price` (`eq` como comparadores), `name` (`like`), `qty` (`eq|gteq|lteq`), `sku` (`like|in`), `status` (`eq`), `type` (`simple|configurable`), `cat` (`eq|in|nin`), `ob` (`price|name|qty|status`), y atributos `select` filtrables (`in|eq`).
- Paginación global `page` + `od` (`ASC|DESC`); tamaño de página `CONSTANTS.ADMIN_COLLECTION_SIZE`, no configurable por request en los filtros por defecto (`lib/util/defaultPaginationFilters.js:4-30`).
- `ProductCollection` expone `items`, `currentPage`, `total`, `currentFilters` (`ProductCollection.js:161-198`).

**Filtros de pedido [V]** (`oms/services/registerDefaultOrderCollectionFilters.js:6-118`):
- `keyword`, `number` (`eq|like`), `email` (`eq|like`), `shipment_status` (`eq`), `payment_status` (`eq`), `ob` (`number|payment_status|shipment_status|total|created_at`).
- `OrderCollection` expone `items`, `currentPage`, `total`, `currentFilters` (`OrderCollection.js:5-53`).

### 3.7 Webhooks

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Envelope | `{ id, event_id, topic, created_at, data }`; `id` es el delivery uuid, estable entre reintentos | `webhook/types/index.ts:25-33` | [V] |
| Headers | `Content-Type: application/json`, `User-Agent: EverShop-Webhook/1.0`, `X-EverShop-Topic`, `X-EverShop-Delivery`, `X-EverShop-Signature` | `webhook/services/deliverWebhook.ts:43-55` | [V] |
| Firma | `v1 = HMAC-SHA256(secret, "<t>.<body>")` en hex; header `t=<unix_s>,v1=<hex>` | `webhook/services/sign.ts:3-27` | [V] |
| Verificación receptor | **No implementada en EverShop**; el ERP debe verificar HMAC, timestamp y deduplicar | grep sin resultados | [V] |
| Reintentos | 5 intentos totales; backoff 1, 5, 30, 120 minutos; timeout 10 s | `webhook/services/constants.ts:1-42`, `backoff.ts` | [V] |
| Límites | Máx. 10 webhooks; 10 000 pendientes por webhook; retención de fallidos 30 días; log 10–1000, default 100 | `constants.ts` | [V] |
| Orden | No garantizado; cola + cron | `processDeliveries.ts`, `retryDelivery.ts` | [I] |
| Deduplicación | Responsabilidad del ERP; usar `X-EverShop-Delivery`/`envelope.id` | `types/index.ts:26-27` | [V] |

**Tópicos disponibles [V]** (`webhook/services/coreWebhookTopics.ts:9-165`):

| Grupo | Tópicos | Payload |
|---|---|---|
| Orders | `order_placed` | Pedido completo |
| Orders | `order_created` | Pedido completo |
| Orders | `order_status_updated` | `order_id`, estado anterior y nuevo |
| Orders | `order_canceled` | `order_id`, razón |
| Orders | `order_refunded` | `order_id`, importe, moneda, full/partial, transaction id, método |
| Shipments | `shipment_created`, `shipment_status_changed`, `shipment_delivered`, `shipment_label_created`, `shipment_label_voided` | IDs, estado, tracking/label según evento |
| Products | `product_created`, `product_updated`, `product_deleted` | Producto |
| Products | `inventory_updated` | `product_id`, `product_uuid`, `sku`, `old`, `new` |
| Products | `product_back_in_stock` | `product_id`, `product_uuid`, `sku`, `qty`, `manage_stock`, `stock_availability` |
| Categories | `category_created/updated/deleted` | Categoría |
| Customers | `customer_created/registered/updated/deleted` | Cliente (sin password) |
| Carts | `cart_email_added` | `cart_id`, `customer_email`, `customer_id` |

**Implicaciones:**
- Usar `order_placed` para “pedido nuevo pagado”; `order_created` puede llegar antes del pago.
- Responder 2xx rápido (timeout 10 s); persistir el evento antes de confirmar y procesar fuera del request.
- Deduplicar por `X-EverShop-Delivery`; no confiar en orden ni en entrega única.
- `inventory_updated` se dispara también por las actualizaciones que haga el conector: filtrar el origen o usar una marca para evitar bucles.

### 3.8 Impuestos, precios y moneda

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Defaults fiscales | `rounding=round`, `precision=2`, `round_level=total`, `price_including_tax=true` | `tax/bootstrap.js:42-50` | [V] |
| Cálculo | `tax = price * pct / 100` si precio excluye impuesto; `price * pct / (100 + pct)` si incluye | `tax/services/calculateTaxAmount.js:7-61` | [V] |
| Tasas | `getTaxPercent` suma tasas; `getTaxRates(taxClassId, country, region, postalCode)` | `tax/services/getTaxPercent.js:1-14`; `getTaxRates.ts:29-63` | [V] |
| Campos de ítem | `productPrice`, `productPriceInclTax`, `finalPrice`, `finalPriceInclTax`, `taxPercent`, `taxAmount`, `taxAmountBeforeDiscount`, `discountAmount`, `lineTotal*` | `oms/graphql/types/Order/Order.graphql:28-75` | [V] |
| Moneda | `currency` en cart/order; no se encontró lógica de conversión multi-moneda en el flujo | `Cart.graphql`; `orderCreator.ts:146-159` | [V] / [?] |
| `priceIncludingTax` | Expuesto en GraphQL `TaxSetting` | `tax/graphql/types/TaxSetting/TaxSetting.graphql:1-3` | [V] |

**Implicación:** Cacao debe decidir si publica precios con o sin impuesto según `TaxSetting.priceIncludingTax`; los importes del pedido ya vienen calculados. No recalcular en el ERP salvo para validación.

---

## 4. Core Cacao — mecanismos y brechas

### 4.1 Mecanismo de plugins

| Contrato | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| Descubrimiento | Paquetes `cacao_accounting_modulo_*` o `cacao_accounting_module_*` detectados con `iter_modules()` | `cacao_accounting/modulos/__init__.py:64-99` | [V] |
| Registro en BD | `Modules` con `module/default/enabled`; los plugins se registran deshabilitados por defecto | `modulos/__init__.py:121-133,192-206` | [V] |
| Blueprint | El paquete debe exponer `blueprint`; se registra en la app | `modulos/__init__.py:215-229`; `cacao_accounting/__init__.py:156` | [V] |
| Orden de registro | Plugins antes de los módulos estándar | `cacao_accounting/__init__.py:152-169` | [V] |
| Cloud/Desktop | `is_cloud_mode()` = no desktop; `force_single_entity()` | `cacao_accounting/runtime_mode.py:38-45` | [V] |
| CSRF | `CSRFProtect` global; instancia local en `iniciar_extenciones()` | `cacao_accounting/__init__.py:91-96` | [V] |

### 4.2 Datos y servicios reutilizables

| Elemento | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| `Item` | Artículo con código, nombre, stock, UOM, etc. | `database/__init__.py:1410` | [V] |
| `StockBin` | `actual_qty`, `reserved_qty` por compañía/artículo/bodega | `database/__init__.py:1785`; `ventas/services.py:396-426` | [V] |
| `SalesOrder` | Orden de venta con `docstatus/status/company/...` | `database/__init__.py:2779` | [V] |
| `PriceList`, `ItemPrice` | Listas y precios por artículo/UOM/moneda/vigencia | `database/__init__.py:5023,5040` | [V] |
| `Party` | Tercero/cliente | `database/__init__.py:1178` | [V] |
| Reserva al aprobar OV | Verifica `actual_qty - reserved_qty >= qty` e incrementa `reserved_qty` con `FOR UPDATE` | `ventas/services.py:505-536` | [V] |
| Liberación de reserva | `_release_reservation_for_sales_order`, `_restore_reservation_for_delivery_note` | `ventas/services.py:550-682` | [V] |
| Audit trail | Append-only `AuditTrail` + `AuditTrailService` | `database/__init__.py:5652`; `audit_trail_service.py` | [V] |
| Tareas async | No hay Celery/APScheduler/RQ en dependencias base; Redis solo cache opcional | `requirements*.txt`, `cache.py` | [V] |
| Auth API | Existe `token_requerido` para JWT Bearer con credencial API separada (`TOKEN_USE_API_CREDENTIAL`), reutilizable por endpoints del plugin | `api/__init__.py:677-760`; `auth/helpers.py:120-169` | [V] |
| CSRF en plugins | `CSRFProtect` se instancia localmente y no se exporta; no hay helper visible para eximir rutas de plugin | `cacao_accounting/__init__.py:91-96` | [V] / brecha |
| O2C | Creación de OV y documentos con fuerte acoplamiento a `request.form` | `ventas/routes.py`, `ventas/services.py` | [V] |

### 4.3 Matriz de brechas

| ID | Brecha | Evidencia Cacao | Impacto | Cambio mínimo propuesto | Riesgo |
|---|---|---|---|---|---|
| C-01 | No existe catálogo eCommerce (`ItemProperty`, `EcommerceProductGroup`, `EcommerceProductGroupItem`) | Búsqueda sin resultados; `Item` en `database/__init__.py:1410` | Bloquea publicación de variantes/grupos | Modelos + migración pre-alpha + API interna de lectura; rama core nueva | Medio |
| C-02 | No hay API interna de catálogo/precio/disponibilidad | Precio/stock dispersos en ventas/inventario | Plugin tendría que acoplarse a detalles internos | Servicio interno estable, paginado, con scope compañía/lista/bodega | Medio |
| C-03 | O2C acoplado a `request.form`/HTTP | `ventas/services.py`, `ventas/routes.py`; inventario también usa form en rutas | Importar pedidos desde webhook/tarea requiere refactor | Extraer `create_sales_order_from_payload(...)` y reusar desde rutas | Alto si rompe semántica |
| C-04 | No hay framework async/jobs robusto | Sin Celery/APScheduler/RQ | Webhooks/reintentos/reconciliación requieren cola confiable | MVP: tabla outbox/jobs + comando CLI worker + reintentos; escalar después | Medio |
| C-05 | Exención CSRF y patrón de webhook para plugins | `CSRFProtect` global/local sin helper de exención; `token_requerido` existe para Bearer | Webhook HMAC y operaciones server-to-server pueden quedar bloqueados por CSRF | Exponer helper genérico de exención CSRF o montar el blueprint con `csrf.exempt`; auth HMAC/Bearer propia y identidad técnica auditable | Alto seguridad |
| C-06 | No hay idempotencia de pedidos externos | No `EcommerceOrderMap` | Duplicados por retries/webhooks | Tabla con UNIQUE `(connection_id, external_order_id)` + transacción atómica | Alto |
| C-07 | No hay mapeo SKU/producto externo | No tablas plugin | Publicación/actualización no idempotente | `EcommerceProductMap` y mapeo de grupos/atributos por conexión | Medio |
| C-08 | Observabilidad de sync limitada | `AuditTrail` existe; no entidades de sync | Dificulta soporte/reconciliación | Registro de sync/eventos con redacción de secretos | Bajo |
| C-09 | Cloud-only gating | `is_cloud_mode()` | Riesgo de exponer en Desktop | Registrar rutas/tareas solo cloud; hard fail en Desktop | Bajo |

---

## 5. Implicaciones de diseño (sin implementar)

1. **Dirección de verdad:** Cacao es maestro de SKU, precio, disponibilidad y documentos. EverShop es maestro de imágenes, contenido editorial, carrito, checkout y experiencia.
2. **Catálogo:** publicar productos simples y variantes por SKU; el grupo de Cacao se mapea a `variantGroup` + `attributeGroup`/atributos de EverShop. No inventar combinaciones sin SKU real.
3. **Precios:** una lista de precios, una moneda y una bodega por conexión en el MVP. Validar `priceIncludingTax` y redondeo antes de publicar.
4. **Inventario:** no prometer “sin sobreventa” con el contrato actual. Opciones a decidir tras el POC:
   - Aceptar el riesgo y operar con reconciliación frecuente (no garantiza).
   - Publicar solo cuando la ventana de riesgo sea aceptable (no garantiza).
   - Reservar en Cacao y descontar compromisos externos (mitiga, no elimina la carrera del checkout).
   - Aprobar una extensión mínima en EverShop (trigger condicional/lock) — requiere autorización expresa y cambia el alcance.
5. **Pedidos:** importar por webhook (`order_placed`) y polling GraphQL; obtener el pedido vigente antes de procesar; crear `SalesOrder` interna. No usar `POST /api/orders` como “importación”.
6. **Idempotencia:** `(connection_id, external_order_id)` único; dedupe de webhooks por delivery id; reintentos seguros.
7. **Transacciones:** no hay transacción distribuida entre EverShop y Cacao. El mapeo externo y la `SalesOrder` deben confirmarse en una transacción local; si falla el paso remoto, se reconcilia.
8. **Auth:** usuario admin dedicado con permisos mínimos; refresh no rotativo; HMAC del webhook con tolerancia y comparación segura.
9. **Cloud-only:** el plugin no debe registrarse ni exponer rutas/tareas en Desktop.

---

## 6. Plan de POC runtime (Phase 0b)

> Requiere subir el VPS a **4 GB** o liberar RAM equivalente. No usar Docker. PostgreSQL local ya está instalado.

### 6.1 Presupuesto de memoria propuesto

| Componente | Objetivo |
|---|---|
| SO + servicios base | 500–700 MB |
| PostgreSQL | 300–500 MB (`shared_buffers=256MB`, `work_mem=8MB`, `max_connections=50`) |
| EverShop (Node) | 700 MB–1.2 GB (`NODE_OPTIONS=--max-old-space-size=768` o `1024`) |
| Cacao (Flask, solo al probar integración) | 250–400 MB |
| Margen/swap | 1–2 GB + swap existente |

**Nota:** el build inicial de EverShop es el pico más riesgoso. Si OOM, usar swap, bajar concurrencia o compilar en una ventana con Cacao detenido.

### 6.2 Casos a demostrar

1. **Auth:** login, refresh, expiración, reuso de refresh, permisos por rol.
2. **Catálogo:** crear producto simple, PATCH parcial de precio/stock, crear atributos/grupo, crear variant group con dos SKUs, resolver cada SKU.
3. **GraphQL:** producto por SKU vía `products(filters)`, pedido por `uuid`, pedidos por `number`, paginación.
4. **Webhooks:** alta, firma HMAC, replay con timestamp viejo, dedupe por delivery id, reintentos, 2xx rápido.
5. **Pedido:** checkout público con `cart_id`, `order_created` vs `order_placed`, cancelación con `reason`, restock.
6. **Concurrencia de inventario (bloqueante):**
   - Dos carritos con la misma última unidad → ambos checkout → verificar `qty` final.
   - Checkout concurrente + PATCH externo de `qty` → verificar pérdida de descuento.
   - Cancelación concurrente + PATCH externo → verificar sobre-restock.
   - Producto con `manage_stock=false` → cancelar → verificar si `qty` se incrementa indebidamente.
7. **Impuestos:** precio con/sin impuesto, redondeo, moneda, totales de pedido.

### 6.3 Evidencia a registrar

- Versión y commit de EverShop, configuración de impuestos, `ADMIN_COLLECTION_SIZE`.
- Comandos, payloads, respuestas HTTP, IDs, timestamps.
- Estado de `product_inventory` antes/después de cada prueba.
- Logs de webhooks (delivery id, intento, código de respuesta).
- Resultado reproducible de concurrencia y decisión.

### 6.4 Criterio de salida del POC

- Contratos críticos verificados en runtime.
- Resultado de concurrencia documentado.
- Si hay sobreventa no mitigable: **bloquear publicación automática de stock** y elevar decisión.
- Si no hay garantía, no declarar la integración “lista para producción”.

---

## 7. Go / No-Go

### Go (diseño e implementación controlada)

- Contratos base de auth, catálogo, pedidos, GraphQL y webhooks confirmados en código v2.4.0.
- Cacao tiene mecanismo de plugins, audit trail, `StockBin`, reservas O2C y modo cloud.
- Se acepta el alcance MVP y los cambios genéricos al core en rama nueva.

### No-Go (hasta resolver)

| Tema | Motivo | Salida requerida |
|---|---|---|
| Sobreventa garantizada | EverShop no bloquea concurrencia; escritura externa absoluta | POC runtime + decisión de mitigación |
| Importación REST de pedidos | No hay endpoint de importación; solo `cart_id` | Definir flujo webhook/GraphQL → `SalesOrder` |
| Mínimo privilegio | JWT admin amplio, sin scopes finos | Inventario de permisos + decisión |
| Fiscalidad NIO | `priceIncludingTax` y redondeo deben validarse | Prueba runtime/config |
| Variantes/atributos | Contrato confirmado parcialmente | POC de grupo con dos SKUs |
| Idempotencia | No existe aún | Diseño de claves únicas + transacción |

---

## 8. Licencia

EverShop es **GPL-3.0**; este conector es **Apache-2.0**. La integración propuesta usa HTTP/REST/GraphQL/webhooks y no incorpora código de EverShop, por lo que en principio son obras separadas. Aun así, conviene una revisión legal antes de distribuir el conector o de crear una extensión que se enlace con EverShop. Cualquier extensión del lado EverShop queda fuera del alcance y requiere aprobación expresa.

---

## 9. Decisiones abiertas

1. ¿Se acepta que EverShop no garantice no-sobreventa y se opera con reconciliación, o se exige una extensión mínima aprobada?
2. ¿La importación de pedidos se hará solo por `order_placed` + polling, o también por `order_created` con verificación de pago?
3. ¿Cómo se resolverá el cliente invitado: crear `Party` nuevo, vincular por email, o ambos con revisión?
4. ¿Qué política de precios se usará: precio con impuesto incluido (default EverShop) o sin impuesto?
5. ¿El MVP publicará stock desde Cacao o solo lo consultará hasta resolver concurrencia?
6. ¿Qué identidad técnica usará el plugin para auditoría y permisos?
7. ¿Se acepta una tabla outbox/jobs simple en el MVP o se espera un worker externo?

---

## 10. Evidencia principal

### EverShop (`/tmp/opencode/evershop`)

- `packages/evershop/src/lib/router/scanForRoutes.js:35-68` — montaje bajo `/api`, acceso y schemas.
- `packages/evershop/src/lib/util/jwt.ts:17-22,80-92,153-165` — TTL, claims, tipos de token.
- `packages/evershop/src/modules/auth/api/global/[getCurrentUser]auth.ts:33-50` — permisos por `route.id`.
- `packages/evershop/src/modules/graphql/api/adminGraphql/route.json:1-5` — `/admin/graphql` (full: `/api/admin/graphql`).
- `packages/evershop/src/modules/catalog/graphql/types/Product/Product.graphql:42-47` — queries de producto.
- `packages/evershop/src/modules/oms/graphql/types/Order/Order.graphql:216-224` — `order(uuid)`.
- `packages/evershop/src/modules/oms/graphql/types/Order/Order.admin.graphql:60-62` — `orders(filters)`.
- `packages/evershop/src/modules/catalog/services/product/createProduct.ts:55-97` — campos obligatorios e inserción de inventario.
- `packages/evershop/src/modules/catalog/services/product/updateProduct.ts:34-66` — PATCH parcial y update absoluto de inventario.
- `packages/evershop/src/modules/catalog/migration/Version-1.0.2.js:209-217` — tabla `product_inventory` sin `CHECK qty >= 0`.
- `packages/evershop/src/modules/checkout/migration/Version-1.0.13.ts:36-57` — trigger de descuento y evento `order_created`.
- `packages/evershop/src/modules/checkout/services/cart/registerCartItemBaseFields.js:295-310` — validación de stock en carrito.
- `packages/evershop/src/modules/checkout/services/orderValidator.ts:9-161` — validaciones previas a crear pedido.
- `packages/evershop/src/modules/checkout/services/orderCreator.ts:134-151,184-231` — numeración y transacción de pedido.
- `packages/evershop/src/modules/oms/services/cancelOrder.ts:57-78,115-129` — cancelación y restock.
- `packages/evershop/src/modules/oms/services/createShipment.ts:77-90,230-236` — lock de envíos y fase inicial.
- `packages/evershop/src/modules/oms/services/updateShipmentStatus.ts:23-48` — rollup y fases.
- `packages/evershop/src/modules/tax/bootstrap.js:42-50` — defaults fiscales.
- `packages/evershop/src/modules/webhook/services/sign.ts:3-27` — HMAC.
- `packages/evershop/src/modules/webhook/services/deliverWebhook.ts:43-77` — headers, timeout, entrega.
- `packages/evershop/src/modules/webhook/services/constants.ts:1-42` — límites y reintentos.
- `packages/evershop/src/modules/webhook/types/index.ts:25-33` — envelope.
- `packages/evershop/src/modules/webhook/services/coreWebhookTopics.ts:9-165` — tópicos.

### Cacao (`/root/cacao-accounting`)

- `cacao_accounting/modulos/__init__.py:64-99,121-133,192-229` — descubrimiento y registro de plugins.
- `cacao_accounting/__init__.py:91-96,152-169` — CSRF global, registro de blueprints y plugins.
- `cacao_accounting/runtime_mode.py:38-45` — `force_single_entity`, `is_cloud_mode`.
- `cacao_accounting/database/__init__.py:1178,1410,1785,2779,5023,5040,5652` — Party/Item/StockBin/SalesOrder/PriceList/ItemPrice/AuditTrail.
- `cacao_accounting/ventas/services.py:396-426,505-536,550-682` — StockBin, reserva y liberación.
- `cacao_accounting/auth/helpers.py:120-169` — credenciales de sesión/API.
- `cacao_accounting/api/__init__.py:677-760` — `token_requerido`, validación JWT Bearer y credencial API.
- `cacao_accounting/audit_trail_service.py` — audit trail append-only.
- `cacao_accounting/api/__init__.py` — API actual con `login_required` (sesión web).

---

## 11. Criterio de salida de Phase 0

Phase 0 se considera completa cuando:

- [ ] La matriz de contratos tiene evidencia para auth, catálogo, inventario, pedidos, GraphQL, webhooks e impuestos.
- [ ] Las brechas C-01..C-09 tienen decisión propuesta y responsable.
- [ ] El POC de concurrencia tiene resultado reproducible **o** queda bloqueado con decisión de negocio/técnica.
- [ ] Se define el contrato mínimo del core (catálogo + O2C + auth + jobs) antes de escribir código del plugin.
- [ ] Se confirma la versión EverShop fijada y el alcance MVP.
