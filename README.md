# Conector EverShop para Cacao Accounting

Plugin **Cloud-only** que conecta una tienda EverShop self-hosted con Cacao
Accounting. Cacao sigue siendo el sistema maestro de productos, precios,
inventario y documentos comerciales; EverShop administra la tienda, imágenes,
carrito, checkout y experiencia del comprador.

## Alcance

- Administración de conexiones por compañía, con credenciales cifradas.
- Publicación de productos simples y grupos de variantes mediante la API de
  catálogo del core.
- Sincronización de precios y disponibilidad por bodega.
- Recepción de webhooks firmados con HMAC-SHA256 y deduplicación por entrega.
- Importación idempotente de pedidos como órdenes de venta mediante O2C.
- Reintentos, incidencias y trazabilidad en tablas propiedad del plugin.

## Requisitos

- Cacao Accounting en modo Cloud.
- EverShop self-hosted con HTTPS.
- Python 3.12 o superior.
- PostgreSQL o SQLite según el entorno de Cacao.

## Instalación

```bash
pip install .
```

El paquete se descubre como `cacao_accounting_modulo_evershop`. En modo Desktop
sus rutas responden 404 y el módulo no aparece en el menú.

## Advertencia de inventario

EverShop v2.4.0 no garantiza prevención de sobreventa bajo concurrencia. La
prueba runtime confirmó que un PATCH absoluto puede restaurar una unidad ya
vendida y que la cancelación con `manage_stock=false` infla el stock. Por eso la
publicación de disponibilidad está deshabilitada por defecto. Consulte
`docs/phase-0b-results.md` antes de habilitarla.

## Documentación

Consulte el [manual de integración](docs/manual-integracion-evershop.md) para instalación, configuración, operación, seguridad y diagnóstico.

## Licencia

Apache-2.0. La integración usa HTTP/REST/GraphQL/webhooks y no incorpora código
de EverShop.
