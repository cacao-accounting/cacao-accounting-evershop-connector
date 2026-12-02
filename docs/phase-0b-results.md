# Phase 0b — Resultados runtime EverShop v2.4.0

**Fecha:** 2026-12-02  
**EverShop:** v2.4.0, commit `2112081`  
**Node:** 24.22.3  
**PostgreSQL:** 18.6  
**Host:** 7.7 GiB RAM, 15 GiB swap  
**Conector:** `cacao-accounting-modulo-evershop` 0.1.0

---

## 1. Entorno ejecutado

- EverShop construido desde código y ejecutado en `127.0.0.1:3000`.
- Proxy TLS local para validar el contrato HTTPS del conector en
  `https://shop.cacao.test:3443`.
- Certificado local con SAN para `shop.cacao.test`.
- PostgreSQL local con base dedicada `evershop`.
- Usuario técnico: `admin@cacao.test`.
- Paquete físico: `package_id=2`.
- Grupo de atributos: `attribute_group_id=1`.
- Método de envío Core: `Envío estándar`, tarifa `50.00`, zona `NI`.
- Pago: `cod` habilitado para el POC.

> El certificado del POC es local y fue confiado explícitamente por el proceso
> de Cacao. No sustituye una validación con CA pública en producción.

---

## 2. Flujo completo Cacao ↔ EverShop por HTTPS

**Prueba:** `tests/test_live_evershop.py`  
**Comando:**

```bash
EVERSHOP_LIVE_URL=https://shop.cacao.test:3443 \
EVERSHOP_LIVE_EMAIL=admin@cacao.test \
EVERSHOP_LIVE_PASSWORD='<password>' \
EVERSHOP_LIVE_ORDER_ID=b0a57073-e405-4517-b62d-ebcdf942ac80 \
EVERSHOP_LIVE_CA=/tmp/opencode/evershop.crt \
PYTHONPATH=/root/cacao-accounting-evershop-connector \
python -m pytest tests/test_live_evershop.py -q
```

**Resultado:**

```text
1 passed
```

La prueba realizó, contra EverShop real y por HTTPS:

1. Validación de URL y certificado.
2. Autenticación JWT del usuario técnico.
3. `test_connection()` contra `/api/admin/graphql`.
4. Publicación del SKU `POC-SIMPLE-1` desde Cacao.
5. Resolución del producto remoto y actualización del mapeo.
6. Consulta del pedido real `b0a57073-e405-4517-b62d-ebcdf942ac80`.
7. Validación de moneda, SKU, precio, flete y totales.
8. Creación de una orden de venta en Cacao y mapeo externo idempotente.

**Pedido real creado en EverShop por checkout:**

```text
order_id=1
uuid=b0a57073-e405-4517-b62d-ebcdf942ac80
order_number=10001
currency=NIO
sub_total=100.0000
shipping_fee_excl_tax=50.0000
grand_total=150.0000
payment_method=cod
payment_status=cod_pending
shipment_status=pending
```

### Hallazgos de contrato adicionales

- `order(uuid)` puede devolver `null` en el GraphQL administrativo aunque el
  pedido exista, porque el contexto no propaga la identidad del usuario. El
  conector usa como respaldo `orders(filters)` paginado y busca el UUID.
- Los tipos `Date` y `DateTime` de esta versión son objetos GraphQL, no escalares:
  - `Date { value text }`
  - `DateTime { value timezone text }`
- `Date.value` se devolvió como epoch en milisegundos, no como fecha ISO.
  El conector normaliza ambos formatos.
- El filtro de productos por SKU debe usar `operation: in`; `eq` no filtra.
- El filtro de atributos usa `key: "code"`, no `key: "attribute_code"`.

Estos hallazgos fueron incorporados al cliente y cubiertos por la prueba live.

---

## 3. Escenario A — dos carritos por la última unidad

**Producto:** `POC-SIMPLE-1`  
**Estado inicial:** `qty=1`, `manage_stock=true`, `stock_availability=true`.  
**Método:** dos carritos independientes, cada uno con 1 unidad; ambos requests
`POST /api/orders` disparados simultáneamente con una barrera.

**Resultado:**

```text
inventario_inicial {'qty': 1, 'manageStock': 1, 'stockAvailability': 1, 'isInStock': True}
carritos ['6bd91c20-cf9d-45f8-9a5a-535a2ecb96ce', '15ce8a7a-54af-4290-90d2-9cecf6964a64']
resultados [
  (500, {'message': 'duplicate key value violates unique constraint "ORDER_NUMBER_UNIQUE"', 'status': 500}),
  (200, '10002')
]
inventario_final {'qty': 0, 'manageStock': 1, 'stockAvailability': 1, 'isInStock': False}
```

**Conclusión:**

- No se observó `qty=-1` en esta ejecución.
- El segundo checkout falló por colisión de `order_number` (`ORDER_NUMBER_UNIQUE`).
- Esto **no** demuestra prevención de sobreventa: la protección observada es una
  colisión de numeración, no una garantía de stock.
- Un fallo `500` en checkout concurrente es además una regresión operativa que
  el cliente debe manejar como incidencia.

---

## 4. Escenario B — checkout concurrente contra PATCH absoluto

**Objetivo:** demostrar si una publicación absoluta de `qty` puede restaurar una
unidad ya vendida.

**Método:**

1. Resetear `POC-SIMPLE-1` a `qty=1`.
2. Preparar un carrito con 1 unidad.
3. Lanzar simultáneamente:
   - `POST /api/orders` del carrito;
   - `PATCH /api/products/:uuid` con `{ "qty": 1 }` como haría un ERP que
     publica una disponibilidad leída antes del checkout.
4. Repetir 3 veces.

**Resultado:**

```json
[
  {"intento": 1, "orden_http": 200, "orden": "10010", "patch_http": 200, "qty_final": 1},
  {"intento": 2, "orden_http": 200, "orden": "10011", "patch_http": 200, "qty_final": 1},
  {"intento": 3, "orden_http": 200, "orden": "10012", "patch_http": 200, "qty_final": 1}
]
```

**Conclusión:**

- El pedido consumió la última unidad (`qty` debía quedar en `0`).
- El `PATCH` absoluto posterior restauró `qty=1` en **3 de 3** ejecuciones.
- La unidad vendida volvió a quedar vendible.
- **No-Go** para publicación absoluta de disponibilidad sin una estrategia
  atómica o una extensión aprobada del lado EverShop.

---

## 5. Escenario D — cancelación con `manage_stock=false`

**Producto:** `POC-NOSTOCK2`, `manageStock=0`, `qty=0`, enviable.  
**Pedido:** `10014`, `uuid=0f748fe7-186f-4550-8cbe-d1ba2b90050c`.

**Resultado:**

```text
antes_cancelar {'qty': 0, 'manageStock': 0}
cancelar 200 {'data': {}}
despues_cancelar {'qty': 1, 'manageStock': 0}
```

**Conclusión:**

- EverShop incrementó el inventario de un producto que no gestiona stock.
- Confirma la brecha de `reStockAfterCancel` observada en código.
- El stock de EverShop no puede tratarse como fuente de verdad.

---

## 6. Escenario C — cancelación concurrente vs PATCH

No se ejecutó como prueba separada. Los escenarios A, B y D ya demuestran los
riesgos bloqueantes:

- colisión de numeración en checkout concurrente;
- restauración de una unidad vendida por PATCH absoluto;
- incremento indebido de stock al cancelar con `manage_stock=false`.

La cancelación concurrente contra PATCH queda como prueba de seguimiento cuando
se evalúe una mitigación.

---

## 7. Decisión

| Tema | Resultado |
|---|---|
| Flujo HTTPS Cacao ↔ EverShop | **Validado** con CA local del POC |
| Catálogo y pedido real | **Validado** |
| Checkout concurrente | Falla por `ORDER_NUMBER_UNIQUE`; no prueba no-sobreventa |
| PATCH absoluto durante venta | **Restaura stock vendido** |
| Cancelación con `manage_stock=false` | **Infla stock** |
| Publicación de disponibilidad | **Bloqueada** |
| Declarar producción “sin sobreventa” | **No permitido** |

**Estado:** el conector permanece con `inventory_sync_enabled=False` por defecto.
No debe habilitarse publicación de stock en producción hasta:

1. aprobar una mitigación atómica;
2. o aprobar una extensión mínima de EverShop;
3. o aceptar formalmente el riesgo de sobreventa con reconciliación frecuente.

---

## 8. Evidencia reproducible

- `tests/test_live_evershop.py`
- `/tmp/opencode/concurrency_poc.py`
- `/tmp/opencode/inventory_patch_poc_stale.py`
- `/tmp/opencode/restock_poc2.py`
- `docs/manual-integracion-evershop.md`

Los scripts de `/tmp` son evidencia de ejecución del POC; no forman parte del
paquete productivo.
