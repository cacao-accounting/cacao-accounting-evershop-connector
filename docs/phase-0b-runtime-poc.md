# Phase 0b — POC runtime EverShop + concurrencia de inventario

**Propósito:** desbloquear la evidencia que Phase 0 no puede obtener por lectura de código.  
**Requisito:** VPS con **4 GB RAM** (o equivalente liberado) + swap. PostgreSQL local. Sin Docker.  
**Versión fijada:** EverShop `v2.4.0` (commit `2112081`).  
**Regla:** este POC no modifica código de EverShop. Si se requiere una extensión, se detiene y se solicita aprobación expresa.

---

## 0. Presupuesto de memoria

| Componente | Objetivo | Ajuste |
|---|---|---|
| SO + base | 500–700 MB | Servicios mínimos |
| PostgreSQL | 300–500 MB | `shared_buffers=256MB`, `work_mem=8MB`, `max_connections=50` |
| EverShop build | pico 1.5–2.5 GB | `NODE_OPTIONS=--max-old-space-size=1536`; Cacao detenido |
| EverShop runtime | 700 MB–1.2 GB | `NODE_OPTIONS=--max-old-space-size=768` o `1024` |
| Cacao (solo integración) | 250–400 MB | Levantar después del build |
| Margen | 1–2 GB | Swap como colchón, no como plan |

**Verificación previa:**

```bash
free -h
swapon --show
df -h /
node -v
npm -v
psql --version
```

Si `MemAvailable` < 2.5 GB durante el build, detener Cacao y cualquier otro proceso pesado.

---

## 1. PostgreSQL local

Crear rol y base dedicados (no reutilizar la base de Cacao):

```bash
sudo -u postgres psql <<'SQL'
CREATE ROLE evershop LOGIN PASSWORD 'CAMBIAR_ESTA_CLAVE';
CREATE DATABASE evershop OWNER evershop;
SQL
```

Verificar conexión:

```bash
PGPASSWORD='CAMBIAR_ESTA_CLAVE' psql -h 127.0.0.1 -U evershop -d evershop -c 'select version();'
```

Ajustes sugeridos en `postgresql.conf` (o `ALTER SYSTEM`):

```sql
ALTER SYSTEM SET shared_buffers = '256MB';
ALTER SYSTEM SET work_mem = '8MB';
ALTER SYSTEM SET maintenance_work_mem = '128MB';
ALTER SYSTEM SET max_connections = 50;
```

Reiniciar PostgreSQL y confirmar.

---

## 2. EverShop v2.4.0

### 2.1 Código y dependencias

```bash
git clone --depth 1 --branch v2.4.0 https://github.com/evershopcommerce/evershop.git /tmp/opencode/evershop
cd /tmp/opencode/evershop
git rev-parse --short HEAD   # debe ser 2112081
```

Instalar con límite de memoria y sin auditar:

```bash
export NODE_OPTIONS=--max-old-space-size=1536
npm ci --no-audit --no-fund
```

> Si `npm ci` falla por memoria, ejecutar con `--max-old-space-size=2048` y swap disponible, o compilar en una ventana con Cacao detenido.

### 2.2 Configuración

```bash
cp configExample.text config/default.json
```

Ajustar como mínimo:

- `shop.currency`: moneda de prueba (para el caso NIO, usar `NIO` si la versión lo soporta; si no, documentar).
- `shop.homeUrl`: URL local.
- `pricing.tax.price_including_tax`: probar ambos valores (`true` default y `false`).
- `system.admin_collection_size`: valor pequeño para paginación.

Variables de entorno:

```bash
export DB_HOST=127.0.0.1
export DB_PORT=5432
export DB_USER=evershop
export DB_PASSWORD='CAMBIAR_ESTA_CLAVE'
export DB_NAME=evershop
export JWT_ADMIN_SECRET="$(openssl rand -hex 32)"
export JWT_ADMIN_REFRESH_SECRET="$(openssl rand -hex 32)"
export JWT_CUSTOMER_SECRET="$(openssl rand -hex 32)"
export JWT_CUSTOMER_REFRESH_SECRET="$(openssl rand -hex 32)"
```

> Guardar estos secretos solo en el entorno del POC; no commitearlos.

### 2.3 Instalación / build

```bash
export NODE_OPTIONS=--max-old-space-size=1536
npm run setup
```

Si `setup` no completa, revisar la guía oficial de instalación y ejecutar los pasos equivalentes (`compile`, `build`, migraciones). Registrar el comando exacto que funcione.

### 2.4 Arranque

```bash
export NODE_OPTIONS=--max-old-space-size=768
npm start
```

Verificar:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3000/
```

Crear un admin si el setup no lo hizo:

```bash
npm run user:create
```

---

## 3. Verificación de contratos

### 3.1 Auth

- [ ] `POST /api/user/tokens` con email/password → `accessToken` + `refreshToken`.
- [ ] Llamada admin con `Authorization: Bearer <accessToken>`.
- [ ] `POST /api/user/token/refresh` con `refreshToken` → solo `accessToken`.
- [ ] Confirmar expiración ~15 min y que el refresh viejo sigue sirviendo (no rotación).
- [ ] Probar un endpoint admin con un rol restringido y documentar qué `route.id` requiere.

### 3.2 Catálogo

- [ ] `POST /api/products` con los 8 campos obligatorios + `package_id` si es enviable.
- [ ] `PATCH /api/products/:id` con solo `{ "price": ... }` y verificar que no borra otros campos.
- [ ] `PATCH` con `{ "qty": ... }` y verificar `product_inventory`.
- [ ] Crear atributo y grupo de atributos.
- [ ] `POST /api/variantGroups` con dos atributos `select`.
- [ ] Crear dos productos SKU y `POST /api/variantGroups/:id/items`.
- [ ] Resolver cada SKU vía `products(filters: [{key:"sku",operation:"in",value:"..."}])`.

### 3.3 GraphQL

- [ ] `GET|POST /api/admin/graphql` con Bearer admin.
- [ ] `products(filters)` por `sku`, `status`, `qty`, con `page`/`od`/`ob`.
- [ ] `order(uuid)` y `orders(filters)` por `number`, `email`, `shipment_status`.
- [ ] Confirmar que **no** existen `productBySku`, `productByUuid`, `orderByNumber`.
- [ ] Verificar tamaño de página efectivo (`ADMIN_COLLECTION_SIZE`) y `total`.

### 3.4 Webhooks

- [ ] `POST /api/webhooks` con URL de receptor local (usar túnel HTTPS o un receptor de prueba; EverShop exige URL válida).
- [ ] Confirmar que el secreto lo genera el servidor.
- [ ] Disparar un evento y capturar headers:
  - `X-EverShop-Topic`
  - `X-EverShop-Delivery`
  - `X-EverShop-Signature: t=...,v1=...`
- [ ] Verificar `v1 = HMAC_SHA256(secret, "<t>.<raw_body>")`.
- [ ] Reenviar el mismo delivery y confirmar que el `id` se mantiene.
- [ ] Probar timestamp viejo (replay) contra el receptor de Cacao.
- [ ] Verificar reintentos/backoff y timeout de 10 s con un receptor lento.
- [ ] Confirmar que `inventory_updated` se dispara también por un PATCH externo (riesgo de eco).

### 3.5 Pedidos

- [ ] Crear carrito y agregar ítem con `manage_stock=true`.
- [ ] `POST /api/carts/:cart_id/checkout` con dirección, envío y pago.
- [ ] Confirmar `order_created` y `order_placed` (orden y payload).
- [ ] `POST /api/orders/:id/cancel` con `{ reason }`; verificar restock.
- [ ] Probar cancelación de producto con `manage_stock=false` y verificar si incrementa `qty`.
- [ ] Verificar `order_number` y posible colisión bajo concurrencia.

---

## 4. POC bloqueante de concurrencia de inventario

### 4.1 Escenario A — dos carritos, última unidad

1. Producto `manage_stock=true`, `stock_availability=true`, `qty=1`.
2. Crear dos carritos independientes con 1 unidad cada uno.
3. Confirmar que ambos pasan la validación del carrito.
4. Ejecutar ambos checkout en paralelo (dos requests simultáneos).
5. Consultar `product_inventory.qty` y los dos pedidos.

**Resultado esperado a documentar:** ¿qty queda en `-1`, `0` o uno falla? Si queda negativo, EverShop no previene sobreventa.

### 4.2 Escenario B — checkout vs PATCH externo

1. Producto con `qty=10`.
2. Iniciar checkout de 3 unidades.
3. En paralelo, `PATCH /api/products/:id` con `{ "qty": 8 }` (valor calculado desde un “ERP” que leyó 10 y restó 2).
4. Verificar qty final.

**Resultado esperado a documentar:** ¿se pierde el descuento del checkout? ¿El PATCH pisa el `qty` confirmado?

### 4.3 Escenario C — cancelación vs PATCH externo

1. Pedido confirmado con 2 unidades.
2. Cancelar (restock +2) y en paralelo publicar `qty` absoluta desde el “ERP”.
3. Verificar sobre-restock o pérdida.

### 4.4 Escenario D — `manage_stock=false`

1. Producto sin gestión de stock.
2. Crear pedido y cancelar.
3. Verificar si `cancelOrder` incrementa `qty` aunque `manage_stock=false`.

### 4.5 Registro mínimo por prueba

| Campo | Valor |
|---|---|
| Fecha/hora |
| Escenario |
| `product_id`, `sku` |
| `qty` antes |
| Requests (método, ruta, payload, timestamp) |
| Respuestas (status, body) |
| `qty` después |
| `order_id`/`order_number` |
| Conclusión |

---

## 5. Criterios de decisión

| Resultado | Decisión |
|---|---|
| EverShop deja `qty` negativo o pierde descuentos bajo concurrencia | **No-Go** para “sin sobreventa”. Evaluar mitigación/aprobación. |
| EverShop falla el segundo checkout de forma consistente | Documentar el mecanismo y validar que no dependa de una carrera favorable. |
| El PATCH externo pisa descuentos | **No-Go** para publicación absoluta de stock sin estrategia de reserva/ventana. |
| Restock con `manage_stock=false` infla qty | Reportar como brecha; no confiar en el stock de EverShop. |
| Webhooks duplicados/fuera de orden | Obligatorio dedupe por delivery id + consulta del estado vigente. |

---

## 6. Salida esperada

- `docs/phase-0b-results.md` con versión, configuración, comandos, evidencias y conclusión.
- Decisión Go/No-Go actualizada en `docs/phase-0-contracts-and-gaps.md`.
- Si aplica, propuesta de mitigación con alcance, riesgos y aprobación requerida.

---

## 7. Nota de licencia

EverShop es **GPL-3.0**; este conector es **Apache-2.0**. La integración propuesta usa HTTP/REST/GraphQL/webhooks y no incorpora código de EverShop, por lo que en principio son obras separadas. Aun así, conviene una revisión legal antes de distribuir el conector o de crear una extensión que se enlace con EverShop.
