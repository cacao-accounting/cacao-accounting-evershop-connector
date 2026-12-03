# Manual de integración Cacao Accounting ↔ EverShop

**Versión del conector:** 0.1.0  
**EverShop validado:** v2.4.0  
**Modo de Cacao:** Cloud únicamente  
**Estado:** implementación funcional con publicación de inventario bloqueada por defecto

---

## 1. Qué hace esta integración

Cacao Accounting sigue siendo el sistema maestro de:

- artículos y SKU;
- precios de venta;
- disponibilidad de inventario;
- órdenes de venta y documentos comerciales;
- auditoría y trazabilidad.

EverShop administra:

- la tienda pública;
- imágenes, galerías y contenido editorial;
- categorías y SEO;
- carrito, checkout y experiencia del comprador;
- pedidos y estados comerciales externos.

El conector no convierte a Cacao en una tienda ni modifica los flujos O2C, I2F,
R2R o CTM. EverShop se integra exclusivamente por HTTPS usando:

- **REST** para crear y actualizar productos, atributos y grupos de variantes;
- **GraphQL** para consultar productos, atributos y pedidos;
- **webhooks firmados** para notificar pedidos.

> **Advertencia:** EverShop v2.4.0 no garantiza prevención de sobreventa bajo
> concurrencia. La publicación de disponibilidad permanece deshabilitada por
> defecto. No la habilite en producción hasta completar la prueba de
> concurrencia descrita en `docs/phase-0b-runtime-poc.md`.

---

## 2. Requisitos

### 2.1 Cacao Accounting

- Cacao Accounting en **modo Cloud**.
- Python 3.12 o superior.
- Base de datos SQLite o PostgreSQL.
- Acceso administrativo a la compañía que se integrará.
- Una versión del core que exponga la reserva atómica O2C con
  `create_sales_order_from_lines(..., reserve_stock=True)` (fix de
  `cacao-accounting#2435`).
- El core debe estar actualizado con:
  - catálogo comercial (`cacao_accounting/ecommerce_catalog.py`);
  - creación estructurada de órdenes (`create_sales_order_from_lines`);
  - helper de exención CSRF para plugins (`plugin_support.py`).

### 2.2 EverShop

- EverShop **v2.4.0 self-hosted**.
- URL pública con **HTTPS válido**. El conector rechaza HTTP, IP privadas,
  `localhost`, redirecciones a redes internas y certificados inválidos.
- PostgreSQL 13 o superior.
- Un usuario administrador técnico para el conector.
- Un **grupo de atributos** de EverShop.
- Un **paquete físico** de EverShop si se publicarán artículos con inventario.

### 2.3 Red

Cacao debe poder alcanzar la URL HTTPS de EverShop. EverShop debe poder alcanzar
la URL HTTPS pública de Cacao para entregar webhooks.

Ejemplo:

```text
Cacao:    https://erp.empresa.com
EverShop: https://tienda.empresa.com
Webhook:  https://erp.empresa.com/integrations/evershop/connections/<id>/webhook
```

---

## 3. Arquitectura

```text
┌──────────────────────┐        HTTPS REST/GraphQL        ┌──────────────────┐
│ Cacao Accounting     │ ───────────────────────────────► │ EverShop          │
│                      │                                  │                  │
│ Catálogo del core    │ ◄─────────────────────────────── │ Productos        │
│ Precios / StockBin   │        Webhooks HMAC-SHA256      │ Atributos        │
│ Órdenes de venta     │                                  │ Variantes        │
│ Auditoría            │                                  │ Pedidos          │
└──────────────────────┘                                  └──────────────────┘
```

Flujo de publicación:

1. Cacao resuelve el artículo, precio y disponibilidad con sus servicios.
2. El conector crea o actualiza el producto en EverShop.
3. El conector guarda el mapeo `SKU ↔ producto remoto`.
4. Las repeticiones actualizan el mismo producto; no crean duplicados.

Flujo de pedidos:

1. EverShop envía `order_placed` por webhook.
2. Cacao valida firma, timestamp y entrega.
3. El evento se persiste antes de responder.
4. El proceso consulta el pedido vigente por GraphQL.
5. Se validan SKU, moneda, precios y totales.
6. Se crea **una única orden de venta en borrador** mediante O2C y se reservan
   existencias bajo los bloqueos transaccionales de Cacao.
7. El mapeo externo y la orden se confirman en la misma transacción local; si
   falta stock, se revierten tanto la orden como el mapeo.

---

## 4. Instalación del plugin

### 4.1 Instalar el paquete

En el entorno virtual de Cacao:

```bash
cd /ruta/a/cacao-accounting
source .venv/bin/activate
pip install /ruta/a/cacao-accounting-evershop-connector
```

El paquete se descubre como `cacao_accounting_modulo_evershop`.

### 4.2 Configurar la clave de cifrado

Las credenciales de EverShop se cifran con Fernet. Defina una clave estable
**fuera de la base de datos**:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Guarde el resultado en el entorno del servicio Cacao:

```bash
export CACAO_EVERSHOP_SECRET_KEY="<clave-generada>"
```

También puede usar la configuración `EVERSHOP_SECRET_KEY` de Flask.

Reglas:

- No guarde la clave en Git ni en la base de datos.
- Si pierde la clave, las credenciales cifradas no se pueden recuperar.
- Si rota la clave, debe volver a ingresar usuario, contraseña y secreto de
  webhook en cada conexión.
- Si no define una clave, el conector deriva una desde `SECRET_KEY`. Esto es
  aceptable solo si `SECRET_KEY` es estable entre reinicios y réplicas.

### 4.3 Activar el módulo

1. Reinicie Cacao.
2. Entre como administrador.
3. Vaya a **Configuración → Módulos**.
4. Localice el módulo `evershop`.
5. Actívelo.
6. Verifique que aparece **EverShop** en la navegación.

En modo Desktop el módulo no aparece y todas sus rutas responden `404`.

### 4.4 Verificar el arranque sin el plugin

El core debe arrancar aunque el paquete no esté instalado. Esta comprobación es
parte de los criterios de aceptación y no requiere configuración adicional.

---

## 5. Preparación de EverShop

### 5.1 Usuario técnico

Cree un usuario administrador dedicado al conector. No use la cuenta personal
del operador.

Recomendaciones:

- correo exclusivo, por ejemplo `integracion@empresa.com`;
- contraseña larga y almacenada en el gestor de secretos;
- rotación periódica;
- no compartir la cuenta con personas.

El conector usa `POST /api/user/tokens` y renueva el access token con
`POST /api/user/token/refresh`. El refresh de EverShop v2.4.0 no rota.

### 5.2 Grupo de atributos

EverShop exige un `attribute_group_id` para crear productos y grupos de
variantes. Obtenga el identificador desde el administrador de EverShop o por
GraphQL:

```graphql
{
  attributeGroups {
    items {
      attributeGroupId
      groupName
    }
  }
}
```

### 5.3 Paquete físico

Si publicará artículos con inventario, cree un paquete en EverShop y anote su
`package_id`. EverShop exige paquete para productos enviables.

Los artículos de servicio o sin inventario se publican con
`no_shipping_required=true` y no requieren paquete.

### 5.4 Crear el webhook en EverShop

Primero cree la conexión en Cacao para obtener la URL del webhook. Luego, en
EverShop:

1. Abra **Configuración → Webhooks**.
2. Cree un webhook con la URL:
   `https://<cacao>/integrations/evershop/connections/<connection_id>/webhook`
3. Seleccione los tópicos:
   - `order_placed` (obligatorio para importar pedidos);
   - `order_created`;
   - `order_status_updated`;
   - `order_canceled`;
   - `order_refunded`.
4. Guarde y **copie el secreto generado por EverShop**.
5. En Cacao, edite la conexión y pegue el secreto en **Secreto de webhook**.

EverShop genera el secreto; el conector no lo inventa. Si el secreto no coincide,
Cacao rechaza el webhook con `400`.

---

## 6. Crear la conexión en Cacao

Ruta:

**Configuración → Integraciones → EverShop → Nueva conexión**

Campos:

| Campo | Obligatorio | Descripción |
|---|---|---|
| Compañía | Sí | Compañía propietaria de la conexión. No se puede cambiar después. |
| URL de la tienda | Sí | URL base HTTPS pública, sin credenciales, query ni fragmento. |
| Usuario administrador | Sí al crear | Correo del usuario técnico de EverShop. |
| Contraseña | Sí al crear | Contraseña del usuario técnico. En edición, vacío conserva la actual. |
| Lista de precios | Sí | Lista de venta activa de Cacao. |
| Moneda de la tienda | Sí | Debe coincidir con la moneda de los pedidos de EverShop. |
| Bodega de disponibilidad | Sí | Bodega activa de la compañía. |
| Grupo de atributos | Sí | `attribute_group_id` de EverShop. |
| Paquete | Si hay inventario | `package_id` de EverShop. |
| Cliente por defecto | Para pedidos | Tercero activo y habilitado como cliente en la compañía. |
| Artículo de flete | Para pedidos con envío | Artículo de venta usado como línea de flete. |
| Secreto de webhook | Para webhooks | Secreto generado por EverShop. |
| Visibilidad | Sí | `1` catálogo y búsqueda, `2` catálogo, `3` búsqueda, `4` oculto. |
| Conexión activa | No | Sin esto no se publica ni se importan pedidos. |
| Importar pedidos | No | Habilita la importación de pedidos. |
| Publicar disponibilidad | No | **No habilitar hasta aprobar la prueba de concurrencia.** |

Después de guardar:

1. Pulse **Probar conexión**.
2. Confirme que EverShop responde y que el usuario tiene acceso administrativo.

---

## 7. Catálogo: productos simples

1. Abra la conexión.
2. Entre a **Catálogo**.
3. Busque por SKU, nombre o código de barras.
4. Marque los artículos que desea publicar.
5. Pulse **Guardar selección**.
6. Pulse **Sincronizar**.

El conector:

- crea el producto si no existe;
- reutiliza el producto remoto si el SKU ya existe;
- actualiza nombre, precio, estado, visibilidad y, si está habilitado, stock;
- no sobrescribe imágenes, galerías ni descripciones editoriales;
- conserva el mapeo entre SKU e identificador remoto;
- no elimina productos al despublicar: los marca como inactivos.

### 7.1 Precios

- Se usa la lista de precios configurada.
- Si la moneda de la lista difiere de la moneda de la conexión, se usa la tasa
  vigente del libro contable.
- Si no hay tasa, el artículo no se publica.
- EverShop admite dos decimales. Un precio como `10.123` se rechaza con
  `price_precision`; no se redondea silenciosamente.
- No existe un segundo motor de precios: la fuente es el catálogo del core.

### 7.2 Despublicar

- Quite la marca del artículo y guarde la selección.
- El conector cambia el estado remoto a inactivo.
- El mapeo y el historial se conservan.

---

## 8. Catálogo: grupos de variantes

Un grupo de Cacao representa combinaciones reales de SKU. Cada combinación debe
existir como artículo con su propio código. El conector no inventa
combinaciones.

### 8.1 Crear propiedades y grupo en Cacao

Desde **EverShop → Catálogo**, use **Editar** en cada SKU para definir sus
propiedades. Cada valor tiene un código estable (por ejemplo, `negro`) y una
etiqueta visible (por ejemplo, `Negro`). Después abra **Grupos y variantes**,
cree el grupo, indique los códigos de propiedad que definen sus ejes y marque
los SKU que lo componen. El formulario también permite editar o eliminar
grupos que todavía no se han publicado en EverShop.

La pantalla llama los servicios públicos de catálogo de Cacao Accounting; no
escribe directamente en las tablas maestras. Las propiedades describen el SKU
del core y son compartidas por las compañías que usan ese artículo. La pantalla
registra cada cambio en Audit Trail. El servicio de grupos valida sus miembros
y el ámbito de compañía. Para cambiar un valor que define un grupo, retire
primero ese SKU del grupo.

Reglas del core:

- cada artículo pertenece como máximo a un grupo por compañía;
- cada miembro debe tener todos los ejes;
- no se permiten combinaciones duplicadas;
- EverShop admite como máximo cinco ejes;
- el grupo debe tener al menos un miembro;
- las etiquetas visibles pueden cambiar sin alterar la identidad del valor.

### 8.2 Publicar el grupo

1. En **Catálogo**, marque cualquier miembro del grupo.
2. Guarde la selección.
3. Pulse **Sincronizar**.

El conector:

1. aprovisiona o reutiliza los atributos de selección;
2. crea las opciones iniciales si el atributo es nuevo;
3. crea o reutiliza el grupo de variantes remoto;
4. publica cada SKU miembro con su precio y atributos;
5. vincula cada producto al grupo de variantes;
6. repite la operación de forma idempotente.

### 8.3 Limitación de opciones nuevas

EverShop v2.4.0 no permite agregar opciones nuevas de forma segura mediante el
PATCH estándar sin riesgo de eliminar opciones existentes. Si un atributo ya
existe y falta una opción:

- la sincronización se detiene con `attribute_option_missing`;
- cree la opción manualmente en EverShop;
- repita la sincronización.

No se publica un grupo parcialmente vendible.

---

## 9. Inventario

### 9.1 Estado actual

La publicación de disponibilidad está **deshabilitada por defecto**. El campo
**Publicar disponibilidad** debe activarse solo si el negocio acepta que la
cantidad remota es informativa y EverShop puede tener sobreventa bajo ciertas
carreras de checkout y actualización.

EverShop v2.4.0:

- valida stock en el carrito sin lock;
- descuenta stock con un trigger sin verificar `qty >= cantidad`;
- permite que dos checkouts concurrentes dejen stock negativo;
- puede perder descuentos si un escritor externo publica `qty` absoluta.

Por eso no se puede prometer prevención de sobreventa con la configuración
actual.

Mientras la sincronización esté desactivada, los artículos físicos se
publican con `manage_stock=false` y `stock_availability=true`, sin enviar una
cantidad cero que los marque agotados. Esto no protege contra ventas
concurrentes durante el checkout.

### 9.2 Comportamiento cuando se habilita

- La fuente es `StockBin` de Cacao.
- Se usa `available_qty = actual_qty - reserved_qty`.
- Se convierte desde la UOM base del artículo a la UOM solicitada.
- Se publican unidades enteras, redondeando hacia abajo.
- La importación reserva las existencias en Cacao dentro de la misma
  transacción que crea la orden y su mapeo externo.
- Los compromisos externos solo descuentan pedidos heredados que sigan en
  borrador sin una reserva del core; una reserva existente no se resta dos
  veces.

Aun así, esto **no elimina la carrera del checkout de EverShop**. Es una
mitigación, no una garantía.

### 9.3 Ejecución manual o periódica

Con **Publicar disponibilidad** habilitado:

- El botón **Sincronizar** de **EverShop → Catálogo** actualiza el catálogo y la
  disponibilidad vigente.
- El comando `cacao-evershop-sync-inventory` actualiza únicamente cantidades,
  sin volver a publicar precios, atributos o contenido comercial.
- En el servidor Cacao Cloud se puede instalar el timer de systemd descrito en
  `deploy/systemd/README.md`. Por defecto corre cada 5 minutos; el instalador
  permite configurar el intervalo en minutos.
- El timer consulta las conexiones activas que habilitaron la publicación. No
  procesa conexiones inactivas ni conexiones con la opción deshabilitada.
- La actualización es periódica; su retraso puede llegar al intervalo
  configurado más el tiempo que tome procesar los SKU.

El timer y el botón **Sincronizar** conservan la limitación de escritura
absoluta de EverShop. La actualización periódica no es una garantía contra
sobreventa ni contra la carrera con un checkout concurrente.

### 9.4 Requisito para habilitar

Antes de habilitar en producción:

1. Evaluar los resultados del POC concurrente de `docs/phase-0b-results.md`.
2. Aceptar expresamente el riesgo del PATCH absoluto concurrente con checkout.
3. Confirmar que Cacao rechazará y compensará pedidos sin existencias.
4. Mantener el procesamiento de pedidos y las incidencias bajo revisión
   operativa.

Si no hay garantía, mantenga la publicación deshabilitada.

---

## 10. Importación de pedidos

### 10.1 Preparación

Configure en la conexión:

- **Cliente por defecto**: obligatorio para pedidos de invitados.
- **Artículo de flete**: obligatorio si EverShop cobra envío.
- **Importar pedidos**: activo.

El conector **no crea ni fusiona terceros automáticamente** por nombre o correo.
Todos los pedidos usan el cliente por defecto. El conector no copia a Cacao el
correo, nombre ni dirección del comprador.

### 10.2 Entrada de pedidos

Los pedidos pueden entrar por:

- webhook `order_placed`;
- importación manual por UUID desde **Pedidos**;
- consulta periódica o reconciliación manual (ver limitaciones).

`order_created`, `order_status_updated`, `order_canceled` y `order_refunded` no
crean documentos. El conector consulta el estado remoto vigente para evitar que
eventos fuera de orden regresen el mapeo a un estado anterior. Si un pedido ya
importado se cancela o reembolsa en EverShop, queda marcado para revisión; el
conector no altera documentos del Core.

### 10.3 Validaciones

Antes de crear la orden, el conector verifica:

- que el pedido exista y tenga UUID;
- que la moneda coincida con la conexión;
- que cada SKU esté mapeado y habilitado para venta;
- que la cantidad sea positiva;
- que el precio coincida con el catálogo vigente;
- que el descuento no exceda la línea;
- que el neto sin impuestos coincida con el total calculado;
- que exista cliente por defecto;
- que exista artículo de flete cuando corresponda;
- que la fecha sea válida.

Cualquier diferencia produce un error controlado y **no crea documentos
incompletos**.

### 10.4 Resultado

- Se crea **una orden de venta en borrador** (`docstatus=0`).
- Se reserva el stock disponible de forma atómica. Si no alcanza, la orden se
  revierte y el plugin conserva una incidencia durable para cancelar o
  reembolsar el pedido remoto, o enviarlo a revisión manual.
- No se aprueba, factura, cobra ni entrega automáticamente.
- La aprobación, entrega, factura y cobro siguen el flujo normal de Cacao; la
  aprobación conserva la reserva y el rechazo o cancelación la libera.
- El mapeo `(connection_id, external_order_id)` es único.
- Repetir el webhook o la importación devuelve la misma orden.

### 10.5 Estados externos

La correspondencia es deliberadamente conservadora:

| Estado externo | Acción en Cacao |
|---|---|
| `order_placed` | Crea orden de venta en borrador. |
| `order_created` | Solo referencia; no crea orden. |
| `order_status_updated` | Actualiza estado externo del mapeo. |
| `order_canceled` | Actualiza referencia; no anula documentos. |
| `order_refunded` | Actualiza referencia; no registra cobros ni devoluciones. |

No se infiere entrega, factura o cobro desde EverShop.

---

## 11. Webhooks

### 11.1 Contrato

- Método: `POST`.
- Content-Type: `application/json`.
- Firma: `X-EverShop-Signature: t=<unix>,v1=<hex>`.
- Cálculo: `HMAC_SHA256(secret, "<t>.<raw_body>")`.
- Tópico: `X-EverShop-Topic`.
- Entrega: `X-EverShop-Delivery`.

### 11.2 Validaciones

El endpoint rechaza:

- firma ausente o mal formada;
- firma incorrecta;
- timestamp fuera de una ventana de **300 segundos**;
- payload mayor a **1 MiB**;
- JSON inválido;
- entrega sin identificador;
- conexión inactiva o inexistente.

La comparación de firma usa comparación criptográfica segura.

### 11.3 Idempotencia

La clave de deduplicación es `(connection_id, delivery_id)`. Si EverShop reintenta
la misma entrega, Cacao responde `200` con `duplicate: true` y no procesa dos
veces el evento.

### 11.4 Procesamiento

El webhook se persiste antes de responder. El procesamiento comercial se hace
fuera del request mediante:

- Los pedidos y webhooks pendientes se procesan desde **Pedidos → Procesar
  pendientes**. Las compensaciones con estado `pending` o `retry` también se
  procesan con `cacao-evershop-process-compensations` y su timer systemd; los
  estados `manual_review` requieren intervención de una persona autorizada.

Estados de evento:

- `received`;
- `processed`;
- `skipped`;
- `failed`;
- `dead` después de 5 intentos.

### 11.5 Notificaciones de cancelación y reembolso

EverShop v2.4.0 incluye suscriptores nativos para `order_canceled` y
`order_refunded`; el conector no envía un correo paralelo para evitar duplicados.
EverShop Core no registra un proveedor SMTP por sí mismo: una extensión de la
tienda debe registrar `emailService` y configurar `system.notification_emails`
con un remitente válido. La opción de configuración de cada notificación puede
deshabilitar su envío.

La cancelación solo notifica pedidos colocados (`placed_at` presente) que tengan
correo de comprador. Si falta el correo, el pedido no fue colocado o la opción
está deshabilitada, EverShop no envía mensaje. Si no hay proveedor o el envío
falla, el suscriptor registra el error en el log y no revierte la cancelación;
el operador debe revisar el proveedor. La entrega efectiva todavía debe
validarse en la tienda del cliente.

---

## 12. Operación diaria

### 12.1 Publicación de catálogo

1. Actualice artículos y precios en Cacao.
2. Abra **Catálogo**.
3. Sincronice los SKU afectados.
4. Revise errores en la columna **Estado remoto**.

### 12.2 Pedidos

1. Revise **Pedidos**.
2. Procese pendientes.
3. Abra la orden de venta enlazada y revise su reserva de existencias.
4. Si EverShop cancela una orden que Cacao ya importó, abra la orden enlazada en
   Cacao y use su acción **Cancelar** únicamente si sigue en borrador, no está
   cerrada y no tiene entregas ni facturas activas. Cacao aplicará las reglas de
   aprobación configuradas y liberará reservas solo cuando el flujo O2C permita
   la cancelación. No cancele una orden aprobada, cerrada o con documentos
   derivados; resuelva primero esos documentos desde sus flujos nativos.
5. Los eventos externos de cancelación solo actualizan el estado remoto y dejan
   el mapeo para revisión. La acción manual en Cacao conserva la autorización,
   auditoría y reservas del Core.
6. Revise **Compensaciones e incidencias**. Los reembolsos ambiguos,
   pagos offline y estados desconocidos requieren revisión manual en EverShop y
   en el proveedor de pago.
7. No espere que EverShop facture, cobre o entregue automáticamente en Cacao.

### 12.3 Reintentos

- Los webhooks fallidos se reintentan hasta 5 veces.
- Los trabajos de catálogo y pedidos se reintentan hasta 5 veces.
- El timer de compensaciones reintenta cancelaciones transitorias con espera
  creciente. Los reembolsos que terminan en timeout se reconcilian consultando
  EverShop; solo un estado total confirmado completa la incidencia. Nunca se
  repite automáticamente un reembolso ambiguo.
- Los errores permanentes requieren corrección manual.
- Después de corregir, vuelva a ejecutar la sincronización o el procesamiento.

### 12.4 Auditoría

El conector registra:

- creación y actualización de conexiones, sin secretos;
- creación de grupos de catálogo mediante el core;
- importación de pedidos;
- errores de sincronización;
- eventos y trabajos.

Las credenciales cifradas nunca se incluyen en la auditoría ni en las respuestas
de la interfaz.

---

## 13. Seguridad

- Funcionalidad exclusiva Cloud; en Desktop todo responde `404`.
- Rutas administrativas protegidas por sesión, permiso `admin.configurar` y
  acceso a la compañía.
- Credenciales cifradas con Fernet.
- Tokens de EverShop cifrados en reposo.
- URL de tienda validada contra SSRF, incluidas redirecciones.
- HTTPS obligatorio y verificación de certificados.
- Webhooks firmados y con ventana temporal.
- Límite de tamaño de payload.
- Aislamiento por conexión y compañía.
- No se registran secretos en logs.
- La clave de cifrado debe residir fuera de la base de datos.

### 13.1 Rotación de credenciales

Para rotar:

1. Cambie la contraseña del usuario técnico en EverShop.
2. Edite la conexión en Cacao y guarde la nueva contraseña.
3. Si rota el secreto del webhook en EverShop, pegue el nuevo secreto en Cacao.
4. Si rota `CACAO_EVERSHOP_SECRET_KEY`, vuelva a ingresar todas las credenciales.

---

## 14. Diagnóstico de errores

| Código / mensaje | Causa probable | Acción |
|---|---|---|
| `url_requires_https` | URL HTTP | Use HTTPS público. |
| `url_not_allowed` | IP privada, localhost o redirección interna | Use un dominio público. |
| `url_unresolved` | DNS no resuelve | Corrija DNS o conectividad. |
| `http_401` | Credenciales o token inválidos | Verifique usuario técnico y contraseña. |
| `package_required` | Artículo con inventario sin paquete | Configure `package_id`. |
| `price_missing` | Sin precio vigente | Revise lista, vigencia y UOM. |
| `price_precision` | Más de dos decimales | Ajuste el precio a dos decimales. |
| `price_currency_unavailable` | Sin tasa de cambio | Configure la tasa en Cacao. |
| `attribute_option_missing` | Atributo existente sin una opción | Cree la opción en EverShop y reintente. |
| `group_axes_limit` | Más de cinco ejes | Reduzca los ejes del grupo. |
| `order_sku_unknown` | SKU sin mapeo | Publique y sincronice el SKU. |
| `order_price_mismatch` | Precio distinto al catálogo | Revise precio publicado y lista. |
| `order_total_mismatch` | Totales externos inconsistentes | Revise descuentos, flete e impuestos. |
| `order_currency_mismatch` | Moneda distinta | Alinee moneda de tienda y conexión. |
| `customer_required` | Sin cliente por defecto | Configure un cliente. |
| `shipping_item_required` | Pedido con envío sin artículo de flete | Configure el artículo. |
| `webhook_signature_invalid` | Secreto distinto | Copie de nuevo el secreto desde EverShop. |
| `webhook_timestamp_expired` | Reloj desfasado o replay | Sincronice relojes y reintente. |
| `webhook_secret_missing` | No se configuró secreto | Pegue el secreto de EverShop. |
| `connection_inactive` | Conexión desactivada | Active la conexión. |
| `orders_disabled` | Importación desactivada | Marque **Importar pedidos**. |

---

## 15. Rutas del plugin

| Ruta | Método | Uso |
|---|---|---|
| `/integrations/evershop/` | GET | Listado de conexiones. |
| `/integrations/evershop/connections/new` | GET/POST | Crear conexión. |
| `/integrations/evershop/connections/<id>` | GET/POST | Editar conexión. |
| `/integrations/evershop/connections/<id>/test` | POST | Probar conexión. |
| `/integrations/evershop/connections/<id>/catalog` | GET/POST | Seleccionar y sincronizar catálogo. |
| `/integrations/evershop/connections/<id>/orders` | GET/POST | Importar pedidos y procesar cola. |
| `/integrations/evershop/connections/<id>/webhook` | POST | Recibir webhooks firmados. |

---

## 16. Tablas del plugin

| Tabla | Propósito |
|---|---|
| `evershop_connection` | Configuración y credenciales cifradas por compañía. |
| `evershop_product_map` | Mapeo SKU ↔ producto remoto. |
| `evershop_group_map` | Mapeo grupo de Cacao ↔ grupo de variantes remoto. |
| `evershop_attribute_map` | Mapeo propiedad ↔ atributo remoto. |
| `evershop_option_map` | Mapeo valor ↔ opción remota. |
| `evershop_order_map` | Mapeo pedido externo ↔ orden de venta. |
| `evershop_webhook_event` | Eventos recibidos y estado de procesamiento. |
| `evershop_sync_job` | Trabajos reintentables de sincronización. |

---

## 17. Limitaciones conocidas del MVP

- Publicación de inventario deshabilitada por defecto y sin garantía de
  no-sobreventa.
- EverShop debe exponerse por HTTPS; no se admite HTTP ni redes internas.
- Una conexión usa una sola lista de precios, una moneda y una bodega.
- No hay precios por cliente ni escalas por cantidad.
- No se administran imágenes ni contenido editorial desde Cacao.
- No se crean clientes automáticamente desde pedidos de invitados; se usa el
  cliente por defecto.
- No se infieren facturas, cobros, entregas ni devoluciones desde estados
  externos.
- Las propiedades y grupos se administran desde **EverShop → Catálogo** con
  permisos administrativos de la compañía.
- El timer opcional de systemd actualiza disponibilidad cada N minutos; no
  ejecuta instantáneamente después de cada movimiento. El mismo instalador
  habilita el procesador periódico de compensaciones; los estados que necesitan
  revisión humana permanecen en la pantalla administrativa. Consulte
  `deploy/systemd/README.md`.
- Las carreras reales de checkout/PATCH siguen siendo un riesgo bloqueante para
  garantizar cantidades exactas; consulte `docs/phase-0b-results.md`.
- Se validaron catálogo, checkout COD, rechazo por falta de stock, cancelación
  y actualización de 10 a 7 unidades por HTTPS contra `https://kityshop.online`.
  La sincronización automática live depende de instalar y habilitar el timer.

---

## 18. Lista de verificación para producción

- [ ] Cacao en modo Cloud.
- [ ] Plugin instalado y módulo habilitado.
- [ ] `CACAO_EVERSHOP_SECRET_KEY` estable y respaldada.
- [ ] EverShop con HTTPS válido.
- [ ] Usuario técnico dedicado.
- [ ] Grupo de atributos y paquete configurados.
- [ ] Conexión activa y **Probar conexión** exitoso.
- [ ] Webhook creado en EverShop con la URL correcta.
- [ ] Secreto de webhook copiado a Cacao.
- [ ] Artículos simples publicados y repetidos sin duplicados.
- [ ] Grupo de variantes publicado con sus SKU reales.
- [ ] Precios y moneda verificados.
- [ ] Pedido de prueba importado una sola vez.
- [ ] Orden de venta revisada y aprobada manualmente.
- [ ] Webhook repetido responde `duplicate: true`.
- [ ] Firma inválida rechazada.
- [ ] Acceso entre compañías bloqueado.
- [ ] Rutas del plugin no disponibles en Desktop.
- [ ] **Publicar disponibilidad permanece deshabilitado** hasta aprobar la prueba
  de concurrencia.
- [ ] Evidencia de concurrencia y decisión de negocio registradas.

---

## 19. Referencias

- `plan.md` — especificación funcional y fases.
- `docs/phase-0-contracts-and-gaps.md` — contratos EverShop verificados y brechas.
- `docs/phase-0b-runtime-poc.md` — plan de prueba de concurrencia.
- `docs/phase-0b-results.md` — resultados reproducidos del POC y decisión No-Go.
- `README.md` — instalación resumida y alcance.
