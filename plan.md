# Cambios Requeridos al Core de Cacao Accounting

## 1. Objetivo y alcance

Exponer un catálogo comercial reutilizable por plugins de eCommerce con productos simples y grupos de variantes. Cada variante vendible corresponde a un artículo existente de Cacao con su propio SKU, disponibilidad y precio. Un grupo representa una ficha comercial y carece de saldo, precio contabilizable o participación en documentos. Implementar el contrato con los servicios y convenciones existentes, con independencia de la instalación de cualquier plugin.

## 2. Propiedades y grupos de productos eCommerce

Los nombres técnicos son orientativos.

| Entidad | Datos mínimos | Invariantes |
|---|---|---|
| `ItemProperty` | Referencia a `Item`, `property_code`, `value_code`, `display_value` | Opcional. Una fila por artículo y código de propiedad. Códigos estables y normalizados; cambiar la etiqueta visible conserva la identidad del valor. Empezar con valores textuales de cardinalidad uno y códigos comunes como `size`, `color` y `material`. |
| `EcommerceProductGroup` | Compañía, código estable, nombre comercial y ejes ordenados definidos con códigos de propiedad | Código único por compañía. Ejes distintos y validados. Es independiente de la categoría de inventario y del grupo de atributos de EverShop. |
| `EcommerceProductGroupItem` | Grupo y referencia a `Item` | Un miembro por artículo dentro del grupo. Para el MVP, un artículo pertenece como máximo a un grupo por compañía. Cada miembro debe ser visible para la compañía y tener exactamente un valor por eje; la combinación de valores debe ser única en el grupo. |

Ejemplo: el grupo `CAMISETA-BASICA` tiene ejes `color` y `size`; `CAM-NEG-M` y `CAM-NEG-L` son los artículos que se venden, reservan y entregan. Publicar únicamente combinaciones respaldadas por SKUs existentes.

Mantener los datos en tablas relacionadas, con claves foráneas acordes con la identidad vigente de `Item`. Validar composición y cambios de ejes o propiedades en una transacción, también ante ediciones concurrentes. Permitir retirar un miembro o grupo preservando sus artículos y los documentos históricos. Dar edición sencilla en Inventario con RBAC, aislamiento por compañía, trazabilidad y cadenas en español e inglés. Aplicar la política de esquema pre-alpha mediante `create_all()`.

## 3. API de lectura del catálogo comercial

Exponer una API interna de servicios invocable por plugins, reutilizable fuera de EverShop y sin requerir un endpoint HTTP público. Consultas paginadas con orden estable y lectura por código de artículo o grupo. Validar explícitamente el ámbito y permisos de compañía, lista de venta y bodega antes de leer datos.

- **Artículo:** código/SKU, nombre, descripción base, categoría, marca, modelo, código de barras, tipo, estado, elegibilidad de venta, indicador de inventario, unidad base y de venta, peso y volumen con sus unidades cuando existan, y propiedades. Mantener las unidades y el valor explícitos; el volumen no equivale a largo, ancho y alto.
- **Grupo:** código, nombre, ejes ordenados, miembros y valores seleccionados por eje. Identificar cada miembro por su SKU, con su propia elegibilidad, precio y disponibilidad.
- **Precio:** consultar con compañía, lista de venta explícita, SKU, UOM, cantidad y fecha. Reutilizar la resolución de `ItemPrice` y la conversión de moneda existente cuando aplique; devolver importe decimal y moneda. Señalar precio faltante, incompatible o no unívoco para la publicación.
- **Disponibilidad:** consultar por compañía y bodega con la fuente oficial de inventario. Devolver cantidad vendible y UOM solicitada usando la conversión existente. El plugin aplica las reglas de cantidades enteras y compromisos externos del canal.
- **Pedidos:** reutilizar los servicios O2C existentes para crear la orden a partir de datos estructurados. Si hace falta extraer lógica que hoy depende del formulario HTTP, compartirla con el formulario y preservar numeración, validaciones, fiscalidad, reservas, auditoría y límites transaccionales.

## 4. Criterios de aceptación del core

- Un artículo sin propiedades ni grupo conserva su comportamiento previo.
- La API devuelve productos simples y grupos, con precio y stock por SKU. Se comprueban lista explícita, vigencia, moneda, conversiones de UOM y aislamiento entre compañías.
- Se rechazan miembros ajenos a la compañía, combinaciones duplicadas, miembros incompletos y cambios que dejen grupos inválidos.
- Las ventas y reservas referencian el SKU exacto. El grupo no se usa para valorar, reservar ni contabilizar.
- El core arranca y supera las regresiones pertinentes con el plugin ausente o desactivado. Seguir `AGENTS.md` y ejecutar los linters obligatorios.

# Desarrollo de el Plugin para integrar Cacao Accounting con EverShop

**Modo:** Cloud-only  
**Plataforma:** EverShop self-hosted, administrado por el cliente  
**Referencia:** rama `estabilizacion` y `AGENTS.md`

### 1. Objetivo

Implementar una capacidad de integración eCommerce en Cacao Accounting Cloud que permita conectar plataformas externas de comercio electrónico con los módulos existentes de Inventario, Ventas, Contabilidad y Bancos.

Cacao Accounting funcionará como sistema maestro de productos, precios, inventario y documentos comerciales y contables. La plataforma eCommerce administrará la tienda pública, las imágenes, la presentación comercial, el carrito, el checkout y la experiencia del comprador.

La implementación del plugin utilizará las interfaces nativas de EverShop: REST para escrituras, GraphQL para consultas y webhooks para notificaciones. Cacao no ofrecerá alojamiento, instalación ni administración comercial de EverShop. El core no debe conocer la existencia del proveedor. Otros proveedores quedan fuera del alcance inicial.

**Restricción fundamental:** No convertir Cacao Accounting en un sistema eCommerce ni modificar los invariantes de sus procesos O2C, I2F, R2R y CTM.

### 2. Alcance funcional

#### 2.1 Incluido

- Configuración y administración de conexiones eCommerce.
- Autenticación segura contra la plataforma externa.
- Selección de compañía, lista de precios, moneda y bodega.
- Selección de artículos publicados por conexión.
- Exportación y actualización de productos simples y grupos de variantes, a partir de la API del core.
- Sincronización de precios y disponibilidad de inventario.
- Importación de pedidos y datos comerciales del comprador.
- Creación de órdenes de venta mediante servicios O2C existentes.
- Gestión de estados y cancelaciones.
- Recepción y validación de webhooks.
- Sincronización periódica, reintentos y reconciliación.
- Registro de identificadores externos, auditoría y errores.
- Interfaz administrativa para configuración, monitoreo y sincronización manual.

#### 2.2 Fuera del alcance inicial

- Integración en modo Desktop.
- Alojamiento, instalación y operación de tiendas de clientes por Cacao.
- Integración con WooCommerce u otros proveedores.
- Modificaciones al código fuente de EverShop; una extensión oficial solo podrá considerarse ante una limitación demostrada y previa aprobación expresa.
- Administración de fotografías desde Cacao.
- Carrito de compras, checkout o pasarela de pagos dentro de Cacao.
- Bundles, composiciones y personalizaciones que carezcan de un SKU existente por combinación.
- Múltiples bodegas o monedas por conexión.
- Precios específicos por cliente y escalas por cantidad.
- Cupones, promociones y descuentos complejos.
- Automatización del registro de cobros, facturas o devoluciones a partir del estado externo.
- Sincronización bidireccional de datos maestros.
- Un framework genérico de plugins.

El diseño no debe impedir agregar estas capacidades posteriormente.

### 3. Arquitectura y frontera del plugin

#### 3.1 Plugin EverShop (Cloud-only)

Implementar el conector como plugin independiente, reutilizando las convenciones y mecanismos de extensión existentes de Cacao Cloud. El plugin será propietario de sus rutas, UI, modelos, credenciales, mapeos, cliente HTTP, normalización, webhooks, tareas, reconciliación, reintentos e incidencias. No crear un framework genérico de eCommerce ni un sistema dinámico de instalación de plugins.

La dependencia será unidireccional: plugin → interfaces públicas del core. El core debe funcionar sin el plugin, sin importar sus módulos, sin exigir sus tablas ni dependencias y sin conocer EverShop. Desactivar el plugin debe detener trabajos y recepción de eventos sin eliminar documentos históricos.

#### 3.2 Contrato con el core

Consumir la API de catálogo y los servicios documentales definidos en la primera sección. Las tablas del plugin conservan la configuración y los mapeos por conexión. Las diferencias de proveedor se resuelven en el adaptador.

#### 3.3 Cliente del proveedor

El plugin encapsulará autenticación, renovación de tokens, consultas GraphQL, escrituras REST y validación de webhooks. Normalizará los datos externos antes de invocar servicios de negocio. No escribirá directamente en tablas de negocio o ledgers. No introducir abstracciones multiproveedor especulativas.

### 4. Modelo de datos

Implementar las siguientes entidades bajo propiedad exclusiva del plugin, reutilizando las convenciones existentes y la política pre-alpha de creación de esquema mediante `create_all()`. Los nombres son orientativos.

#### 4.1 EcommerceConnection

Representa una conexión de una compañía con una tienda externa.

Campos mínimos:

- `id`
- `company`
- `store_url`
- Identidad técnica y credenciales cifradas compatibles con la versión de EverShop validada
- Tokens y expiración, si requieren persistencia segura
- `webhook_secret_encrypted`
- `price_list_id`
- `warehouse`
- `currency`
- `is_active`
- `last_sync_at`
- `created_at`
- `updated_at`

Las credenciales deben almacenarse de forma segura, con cifrado reversible gestionado mediante secretos externos a la base de datos y rotación controlada.

Una conexión pertenece obligatoriamente a una compañía. No debe permitir acceder a información de otras compañías.

#### 4.2 EcommerceProductMap

Relaciona artículos de Cacao con productos externos.

Campos mínimos:

- `id`
- `connection_id`
- `item_code`
- `external_product_id`
- `is_published`
- `last_synced_at`
- `sync_status`
- `last_error`

Restricciones:

- Un SKU debe identificarse inequívocamente dentro de la tienda.
- No duplicar publicaciones por reintentos.
- Permitir habilitar o deshabilitar artículos individualmente por conexión.
- No eliminar artículos históricos de EverShop al despublicarlos.

#### 4.3 Mapeo de grupos, atributos y opciones

Por conexión, vincular cada grupo de Cacao con su grupo de variantes remoto y mapear códigos de propiedad y valor a los atributos y opciones de EverShop. Conservar un mapeo de producto remoto por cada SKU miembro. El grupo de variantes remoto y el grupo de atributos remoto son recursos distintos. Garantizar unicidad e idempotencia por conexión.

#### 4.4 EcommerceOrderMap

Relaciona pedidos externos con documentos comerciales de Cacao.

Campos mínimos:

- `id`
- `connection_id`
- `external_order_id`
- `sales_order_id`
- `external_status`
- `external_updated_at`
- `sync_status`
- `last_synced_at`
- `last_error`

Establecer una restricción UNIQUE sobre `(connection_id, external_order_id)`.

Conservar referencias a documentos relacionados mediante Document Flow, sin duplicar su lógica.

#### 4.5 Registro de sincronización

Implementar un registro persistente, preferiblemente reutilizando infraestructura de tareas existente, para:

- Identificar la conexión y operación.
- Conservar identificadores externos.
- Registrar inicio, resultado y error.
- Controlar reintentos.
- Registrar eventos procesados.
- Permitir reconciliación.
- Mantener trazabilidad sin exponer credenciales ni información sensible innecesaria.

### 5. Sincronización de productos

#### 5.1 Sistema maestro

Cacao Accounting será responsable de:

| Campo | Origen |
|---|---|
| SKU | `Item.code` |
| Nombre | `Item.name` |
| Estado comercial | Artículo activo y habilitado para ventas |
| Precio | Lista de precios configurada |
| Disponibilidad | Inventario disponible en bodega |
| Unidad de medida | Configuración del artículo |

EverShop conservará la administración de imágenes, galerías, descripciones de marketing, diseño, categorías editoriales y SEO.

#### 5.2 Reglas

- Crear en EverShop artículos publicados que todavía no existan.
- Actualizar únicamente los campos administrados por Cacao.
- No sobrescribir imágenes, galerías ni contenido editorial.
- No publicar artículos inactivos o deshabilitados para venta.
- Despublicar o impedir la compra cuando corresponda, sin eliminar el historial del producto.
- Mantener el mapeo entre SKU e identificador externo.
- Utilizar operaciones idempotentes.
- Sincronizar solamente cambios efectivos cuando sea posible.

La sincronización inicial debe admitir procesamiento por lotes y paginación.

Para cada grupo publicado, aprovisionar o reutilizar los atributos de selección y sus opciones, validar su grupo de atributos remoto y vincular los productos de cada SKU al grupo de variantes. Validar contra la versión fijada los límites de ejes, la compatibilidad de los paquetes físicos y las reglas al cambiar opciones o composición. Si el grupo no puede representarse fielmente, registrar una incidencia y evitar una publicación parcial vendible o la creación de combinaciones ficticias. Conservar el historial remoto al retirar variantes.

#### 5.3 Precios

Reutilizar los mecanismos existentes de `PriceList`, `ItemPrice` y resolución de precios de Ventas.

Validar moneda, vigencia y unidad de medida.

En la primera versión, exigir que los artículos publicados tengan un precio público unívoco compatible con EverShop.

No introducir un segundo motor de cálculo de precios.

Las reglas fiscales y el tratamiento de impuestos incluidos o excluidos deben configurarse de forma compatible entre ambos sistemas.

### 6. Sincronización de inventario

#### 6.1 Fuente de verdad

Utilizar `StockBin` y los servicios existentes de inventario.

La disponibilidad para venta se obtiene de:

`available_qty = max(0, actual_qty - reserved_qty)`

Reutilizar el cálculo oficial del core; el plugin calcula únicamente los compromisos externos pendientes de reflejar, sin crear reservas contables paralelas.

El resultado debe corresponder a la compañía, bodega y unidad de medida configuradas.

No permitir escritura directa sobre `StockBin` desde la integración.

#### 6.2 Reservas y prevención de sobreventa

Cacao dispone de una API transaccional pública para reservar existencias en órdenes en borrador e idempotente durante la aprobación O2C. La importación del conector ya la usa.

El conector reutiliza esta API sin implementar reservas contables paralelas.

Sin embargo, EverShop también compromete o descuenta existencias durante su checkout.

Por tanto, implementar conciliación de compromisos externos para evitar:

- Sobrescribir incorrectamente unidades comprometidas por EverShop.
- Descontar dos veces una misma venta.
- Liberar dos veces una reserva.
- Publicar existencias que todavía están comprometidas en pedidos no importados.
- Vender unidades que fueron comprometidas directamente en Cacao.

La cantidad enviada a EverShop debe representar la disponibilidad efectiva, descontando únicamente los compromisos externos que aún no estén reflejados en las reservas de Cacao.

**Regla:** un pedido importado y reservado en Cacao no debe volver a descontarse como compromiso externo independiente.

Cuando existan diferencias o una actualización de inventario concurrente, se debe evitar publicar una cantidad potencialmente incorrecta y registrar una incidencia de reconciliación.

EverShop debe conservar su control de inventario durante checkout, sin permitir backorders en esta primera versión. Verificar expresamente la seguridad bajo concurrencia conforme a la sección 12.

### 7. Importación de pedidos

#### 7.1 Entrada

Recibir pedidos mediante:

- Webhooks de EverShop.
- Consultas periódicas de la API GraphQL.
- Sincronización manual.

Los webhooks actúan como notificación de cambios. Antes de procesar un pedido debe obtenerse o verificarse su estado vigente, evitando aplicar eventos obsoletos o fuera de orden.

#### 7.2 Normalización

Convertir cada pedido externo a una estructura interna independiente del proveedor, con:

- Identificador externo.
- Fecha y estado.
- Moneda.
- Datos comerciales del comprador.
- Dirección de facturación y entrega.
- Líneas con SKU, cantidad, UOM y precio.
- Descuentos.
- Impuestos.
- Gastos de envío.
- Importe total.
- Método y estado de pago.
- Notas comerciales.

Resolver cada línea al SKU concreto mediante el mapeo de la conexión, también para variantes. Validar que los artículos existan y estén habilitados para venta.

Los SKU desconocidos o las monedas incompatibles deben producir un error controlado, sin crear documentos incompletos.

#### 7.3 Creación de órdenes de venta

Identificar y reutilizar la lógica existente de creación de órdenes de venta.

Actualmente algunas funciones dependen directamente de `request.form`. Extraer, cuando sea necesario, la lógica de negocio hacia servicios que acepten datos estructurados y puedan invocarse desde formularios y APIs.

La creación debe respetar:

- Validación de compañía y tercero.
- Numeración de documentos.
- Precios y descuentos.
- Motor fiscal.
- Unidades de medida.
- Moneda y tipo de cambio.
- Validaciones comerciales.
- Ciclo de aprobación.
- Reservas de inventario.
- Document Flow.
- Audit Trail.

El pedido externo debe producir, como máximo, una orden de venta asociada.

La creación del mapeo externo y la orden deben confirmarse en una transacción atómica mediante las interfaces transaccionales existentes. Si no fuera viable, detener el desarrollo de esta operación hasta definir una alternativa que garantice unicidad y recuperación, sin escrituras directas del plugin en tablas del core.

#### 7.4 Clientes

Resolver el cliente dentro de la compañía autorizada.

Permitir pedidos de compradores invitados, creando o vinculando el tercero necesario conforme al modelo existente.

No fusionar terceros automáticamente utilizando únicamente coincidencias de nombre o correo electrónico.

Conservar los datos de facturación y entrega requeridos para procesar la venta.

#### 7.5 Validación de importes

Los totales comerciales recibidos de EverShop deben compararse contra los cálculos de Cacao.

Cualquier diferencia no explicada por reglas de redondeo configuradas debe detener la aprobación automática y producir una incidencia para revisión.

No alterar impuestos, precios ni descuentos para forzar artificialmente la conciliación.

### 8. Estados y ciclo O2C

Validar contra la versión real de EverShop los estados de pedido, pago y envío, así como los eventos disponibles (por ejemplo, order_created, order_placed, cambios de estado y cancelación). No trasladar literalmente estados de WooCommerce. Documentar una matriz verificable de estados y transiciones antes de implementar automatizaciones. Los pedidos no confirmados deben conservar sus compromisos externos cuando corresponda; los pedidos aceptados podrán originar una orden de venta según las reglas existentes. Las cancelaciones y reembolsos requieren tratamiento conforme al estado documental y no implican contabilización automática.

La correspondencia debe diferenciar:

1. Pedido comercial aceptado.
2. Orden de venta aprobada.
3. Mercancía entregada.
4. Factura emitida.
5. Cobro confirmado.
6. Pedido cerrado.

**No inferir automáticamente una entrega, factura o cobro a partir de un cambio de estado de EverShop.**

La información de pago externo debe conservarse como referencia comercial.

El registro contable del cobro debe realizarse mediante los mecanismos existentes de Cacao, cuando exista evidencia suficiente.

Las cancelaciones posteriores a entregas, facturación o cobros deben seguir los procesos de devolución, anulación o reversión correspondientes.

No eliminar documentos previamente registrados.

### 9. Webhooks y sincronización

#### 9.1 Webhooks

Implementar un endpoint Cloud-only para recibir eventos de EverShop.

Requisitos:

- HTTPS obligatorio.
- Verificación de firma HMAC-SHA256 conforme al contrato real de EverShop, utilizando el cuerpo HTTP original y los campos firmados requeridos; validar timestamp y prevenir replay conforme al contrato comprobado.
- Comparación criptográfica segura de firmas.
- Validación de conexión y proveedor.
- Límites de tamaño de payload.
- Rechazo de eventos inválidos.
- Persistencia del evento antes de confirmar su recepción.
- Procesamiento idempotente.
- Respuesta rápida sin ejecutar operaciones comerciales extensas dentro del request.

Los eventos aceptados deben procesarse con un mecanismo confiable de tareas y reintentos.

#### 9.2 Sincronización programada

Implementar tareas periódicas del lado de Cacao Cloud:

- Actualización de catálogo y precios.
- Sincronización de disponibilidad.
- Consulta incremental de pedidos.
- Reconciliación de estados.
- Recuperación de operaciones fallidas.

Usar marcas de tiempo y cursores con paginación, ventanas de solapamiento e idempotencia para evitar omisiones.

No depender exclusivamente de webhooks para garantizar la recepción de pedidos.

#### 9.3 Recuperación de errores

Las llamadas a EverShop y las operaciones de base de datos no constituyen una transacción distribuida.

El sincronizador debe:

- Distinguir errores temporales y permanentes.
- Aplicar reintentos con backoff y límites.
- Consultar el resultado remoto antes de repetir operaciones cuyo resultado sea incierto.
- Evitar creaciones duplicadas.
- Permitir reintentos manuales.
- Registrar incidencias que requieren intervención.
- Mantener los pedidos recuperables incluso cuando EverShop o Cacao estén temporalmente inaccesibles.

La sincronización inicial y la reconciliación deben poder ejecutarse repetidamente sin alterar incorrectamente datos ya procesados.

### 10. Seguridad y permisos

Aplicar las siguientes restricciones:

- Funcionalidad exclusivamente Cloud.
- Acceso administrativo protegido por RBAC y permisos por compañía.
- Credenciales limitadas al proveedor y la conexión correspondiente.
- No registrar secretos en logs.
- No devolver credenciales mediante APIs de consulta.
- Validar URLs externas y prevenir SSRF, incluyendo redirecciones hacia destinos internos.
- Utilizar HTTPS y verificar certificados.
- Proteger endpoints administrativos contra acceso no autorizado.
- Evitar que webhooks permitan ejecutar operaciones en compañías distintas.
- Registrar acciones de configuración, sincronización y fallos relevantes.
- Aplicar aislamiento entre conexiones y compañías.
- No utilizar permisos administrativos globales para procesar operaciones de terceros.

Las operaciones efectuadas por una integración deben identificarse con una identidad técnica auditable y permisos limitados a las acciones autorizadas.

### 11. Interfaz administrativa

Crear una sección:

**Configuración → Integraciones → EverShop** (registrada por el plugin, sin ruta específica en el core).

Permitir:

- Crear y editar conexiones.
- Seleccionar compañía, lista de precios, moneda y bodega.
- Configurar credenciales.
- Probar conexión.
- Activar o desactivar integración.
- Seleccionar artículos publicados.
- Ejecutar sincronización manual.
- Consultar último resultado de sincronización.
- Visualizar errores y reintentar operaciones.
- Consultar pedidos externos vinculados con órdenes de venta.

Mostrar enlaces a documentos de Cacao cuando estén disponibles.

No desarrollar una interfaz de administración de productos equivalente a EverShop.

### 12. Contrato EverShop y prueba de concepto obligatoria

Antes de implementar el plugin completo, desplegar una instancia de prueba de una versión estable de EverShop con webhooks nativos, fijar su versión y verificar los contratos reales. Referencias: [API de productos](https://evershop.io/docs/api/product), [pedidos](https://evershop.io/docs/api/order), [autenticación](https://evershop.io/docs/api/authentication), [webhooks](https://evershop.io/docs/development/knowledge-base/webhooks).

Además, demostrar que se puede crear y actualizar un grupo con dos variantes y resolver cada producto remoto al SKU correcto en un pedido. Probar atributos de selección, valores, requisitos de embalaje y sincronización repetida.

Validar autenticación JWT y renovación, creación y actualización parcial de productos (incluyendo precio y stock), consultas administrativas GraphQL por SKU y pedido, paginación, recuperación incremental, eventos y firmas, cancelaciones, compras de invitados y pago contra entrega. Verificar campos obligatorios, tipos, unidades, moneda NIO, localización e impuestos incluidos/excluidos; no asumir contratos a partir de ejemplos documentales. Verificar alcance real de credenciales y usar mínimo privilegio. Si no existe granularidad suficiente, documentar el riesgo y solicitar decisión antes de habilitar producción.

#### Concurrencia de inventario (bloqueante)

Demostrar mediante pruebas concurrentes que la publicación de cantidades absolutas no restaura existencias comprometidas durante checkout. Serializar trabajos internos no basta para garantizar atomicidad frente a compras externas. Verificar mecanismos condicionales/atómicos nativos; si no existen, evaluar una estrategia segura comprobable, incluyendo partición de disponibilidad o extensión oficial mínima del lado EverShop, previa aprobación expresa si implica cambiar el alcance. No considerar suficiente una reconciliación posterior para garantizar prevención de sobreventa. Ante falta de garantías, bloquear la publicación insegura y registrar incidencia; no declarar la integración lista para producción.

#### Resultado de la prueba

Registrar versión, contratos, resultados reproducibles, limitaciones y decisiones pendientes. Si una capacidad indispensable no puede resolverse dentro de estas restricciones, detener esa fase y solicitar una decisión de negocio/técnica. No implementar un fork ni asumir que las APIs documentadas han sido verificadas en ejecución.

### 13. Pruebas y criterios de aceptación

La funcionalidad no se considera terminada hasta verificar los siguientes escenarios.

#### Catálogo

- [ ] Publicar un artículo nuevo.
- [ ] Publicar un grupo con dos SKUs reales, con opciones, precios y disponibilidad independientes, sin crear combinaciones adicionales.
- [ ] Repetir la sincronización de grupos sin duplicar productos, atributos u opciones y resolver un pedido al SKU de la variante adquirida.
- [ ] Actualizar nombre y precio.
- [ ] Actualizar disponibilidad.
- [ ] Despublicar un artículo.
- [ ] Repetir sincronización sin duplicados.
- [ ] Conservar fotografías y descripciones administradas en EverShop.
- [ ] Rechazar productos sin precio válido o con configuración incompatible.

#### Inventario

- [ ] Sincronizar existencia inicial.
- [ ] Reflejar reservas creadas en Cacao.
- [ ] Reflejar existencias afectadas por ventas directas.
- [ ] Evitar doble descuento de pedidos importados.
- [ ] Considerar pedidos pendientes en EverShop aún no reflejados en Cacao.
- [ ] Liberar reservas correctamente en cancelaciones.
- [ ] Detectar conflictos por inventario insuficiente.
- [ ] Verificar concurrencia de pedidos y actualizaciones.

#### Pedidos

- [ ] Importar pedidos completos.
- [ ] Resolver o crear clientes correctamente.
- [ ] Validar SKU y cantidades.
- [ ] Validar moneda, impuestos, descuentos, envío y totales.
- [ ] Crear órdenes mediante servicios O2C existentes.
- [ ] Mantener trazabilidad con el pedido externo.
- [ ] Evitar duplicados con webhooks repetidos.
- [ ] Evitar regresiones por eventos fuera de orden.
- [ ] No generar cobros o facturas indebidamente.
- [ ] Gestionar cancelaciones y devoluciones sin alterar registros históricos.

#### Confiabilidad y seguridad

- [ ] Recuperar sincronización después de una interrupción.
- [ ] Reintentar operaciones sin duplicaciones.
- [ ] Rechazar webhooks con firma inválida.
- [ ] Impedir acceso entre compañías.
- [ ] Proteger credenciales y datos sensibles.
- [ ] Reconciliar pedidos omitidos.
- [ ] Mantener trazabilidad de errores.
- [ ] Deshabilitar completamente la funcionalidad en Desktop.
- [ ] Mantener intactas las pruebas existentes de Ventas e Inventario.
- [ ] Verificar arranque y funcionamiento del core sin instalar el plugin y con el plugin deshabilitado.
- [ ] Verificar que rutas, tareas y credenciales del plugin no se exponen en Desktop.
- [ ] Verificar renovación y expiración de tokens, replay y concurrencia entre checkout y actualización de stock.
- [ ] Verificar que no existen referencias específicas de EverShop en el core y justificar cada cambio genérico.

Las pruebas unitarias deben utilizar mocks o fixtures para las APIs externas. Incorporar pruebas de integración contra una instalación de EverShop de pruebas para validar contratos reales, webhooks y comportamiento de inventario.

Seguir `AGENTS.md`, ejecutar los linters obligatorios y las suites de regresión pertinentes.

### 14. Plan de implementación

#### Fase 0 — Prueba de concepto y revisión de interfaces del core

- Completar las verificaciones de la sección 12.
- Revisar AGENTS.md y las convenciones reales de plugins de Cacao Cloud.
- Identificar interfaces reutilizables y justificar los cambios mínimos del core.
- Resolver bloqueantes antes de iniciar las fases dependientes.

#### Fase 1 — Base de integración

- Crear plugin EverShop Cloud independiente.
- Crear los modelos del plugin conforme a la política pre-alpha de esquema.
- Implementar administración y validación de conexiones.
- Implementar cliente EverShop REST/GraphQL y gestión segura de tokens.
- Incorporar almacenamiento seguro de credenciales.

**Resultado:** conexión configurable y verificable.

#### Fase 2 — Catálogo e inventario

- Implementar mapeo de productos, grupos, atributos y opciones mediante la API de catálogo del core.
- Crear sincronización inicial.
- Agregar sincronización de precios.
- Implementar disponibilidad por bodega y conciliación de compromisos.
- Incorporar sincronización incremental y manual.

**Resultado:** catálogo y existencias publicados correctamente, sin intervenir en las imágenes.

#### Fase 3 — Pedidos y O2C

- Desacoplar del formulario HTTP la lógica de creación de órdenes que lo requiera.
- Implementar modelo interno de pedido externo.
- Incorporar recepción y reconciliación de pedidos.
- Resolver clientes y productos.
- Validar importes.
- Crear órdenes de venta con idempotencia.
- Integrar reservas y trazabilidad documental.

**Resultado:** los pedidos externos ingresan correctamente al flujo O2C existente.

#### Fase 4 — Estados, confiabilidad y QA

- Implementar webhooks.
- Implementar reconciliación periódica.
- Gestionar cambios de estado.
- Incorporar reintentos y manejo de incidencias.
- Completar Audit Trail.
- Ejecutar pruebas unitarias, de integración, concurrencia y regresión.

**Resultado:** integración operativa, recuperable y auditable.

### 15. Restricciones arquitectónicas obligatorias

1. No modificar la semántica del core O2C, I2F, R2R o CTM.
2. No duplicar lógica de impuestos, precios, reservas ni contabilización.
3. No introducir dependencias ni referencias específicas de EverShop en ningún componente del core.
4. No permitir escrituras directas desde el plugin sobre los ledgers ni tablas de negocio.
5. No generar facturas, cobros o movimientos de inventario fuera de los servicios oficiales.
6. Respetar el modelo multilibro y multimoneda de Cacao.
7. Mantener auditoría y trazabilidad.
8. Garantizar operaciones idempotentes y recuperación ante fallos.
9. Respetar RBAC y aislamiento por compañía.
10. No introducir dependencias de Cloud en funcionalidades obligatorias de Desktop.
11. Mantener la solución modular, sencilla y coherente con el monolito modular existente.
12. Priorizar reutilización de servicios y pruebas sobre abstracciones innecesarias.
13. El plugin es opcional: el core debe superar sus pruebas y arrancar con el plugin ausente o deshabilitado.
14. Todas las cadenas visibles nuevas deben seguir el mecanismo de traducción del proyecto (español e inglés).

### 16. Definición de terminado

La implementación estará completa cuando una compañía pueda conectar una tienda EverShop, publicar productos simples y grupos de variantes, sincronizar precios y existencias por SKU, importar pedidos, convertirlos en órdenes de venta válidas y procesarlas mediante los flujos existentes de Cacao Accounting.

Debe demostrar que:

- No existen duplicados por reintentos.
- No se corrompen existencias ni reservas.
- No se alteran fotografías ni contenido comercial externo.
- No se contabilizan operaciones sin cumplir su ciclo documental.
- La sincronización se recupera de fallos.
- Las operaciones son auditables.
- La integración respeta compañías y permisos.
- El núcleo de Cacao permanece independiente del proveedor eCommerce.

**Principio de diseño:** ampliar las capacidades de integración de Cacao Accounting, no ampliar su alcance hacia el desarrollo de una plataforma eCommerce.
