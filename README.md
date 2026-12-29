# Conector EverShop para Cacao Accounting

[![CI](https://github.com/cacao-accounting/cacao-accounting-evershop-connector/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/cacao-accounting/cacao-accounting-evershop-connector/actions/workflows/ci.yml)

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
- Importación idempotente de pedidos como órdenes de venta mediante O2C, con
  reserva atómica de existencias en Cacao.
- Reintentos, incidencias y trazabilidad en tablas propiedad del plugin.
- Procesamiento periódico y recuperable de cancelaciones/reembolsos pendientes
  desde un comando independiente para systemd.

## Requisitos

- Cacao Accounting en modo Cloud.
- EverShop self-hosted con HTTPS. Configura la URL final de la tienda. El cliente rechaza redirecciones que cambien el dominio o el puerto indicado en la URL.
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

Con la sincronización de inventario desactivada, los productos físicos se
publican sin gestión de existencias en EverShop para que no queden agotados por
una cantidad cero enviada por el conector. Al habilitarla, la disponibilidad se
puede actualizar bajo demanda con el botón **Sincronizar** o periódicamente con
el timer opcional de systemd. Ninguna de estas modalidades hace atómica la
escritura absoluta de stock frente al checkout concurrente de EverShop; mantenga
la opción deshabilitada si no acepta ese riesgo. La configuración e instalación
del timer está en `deploy/systemd/README.md`.

## Documentación

Consulte el [manual de integración](docs/manual-integracion-evershop.md) para instalación, configuración, operación, seguridad y diagnóstico.

## Validación y CI

El workflow de GitHub Actions ejecuta Ruff, Black y la suite de pruebas en cada
push a `main` y en cada pull request. Para ejecutar las verificaciones locales
desde un entorno con Cacao Accounting instalado:

```bash
ruff check cacao_accounting_modulo_evershop tests
black --check --line-length 127 --target-version py312 cacao_accounting_modulo_evershop tests
python -m pytest -q tests
```

La prueba opcional contra una tienda real está en
`tests/test_live_evershop.py`. Requiere `EVERSHOP_LIVE_URL`,
`EVERSHOP_LIVE_EMAIL`, `EVERSHOP_LIVE_PASSWORD` y `EVERSHOP_LIVE_CA`; las
credenciales se proporcionan mediante variables de entorno y no deben guardarse
en el repositorio. La prueba publica un SKU único, consulta el producto por SKU
y solo importa una orden si se configura `EVERSHOP_LIVE_ORDER_ID`.

## Licencia

Apache-2.0. La integración usa HTTP/REST/GraphQL/webhooks y no incorpora código
de EverShop.
