# CotizadorEasyPrint

Cotizador / gestor de stock para una imprenta (EasyPrint). Django 5 + SQLite,
frontend con templates de Django + Bootstrap + jQuery/DataTables. La app maneja
insumos, productos (compuestos por insumos), presupuestos y pedidos.

## Ubicación importante

- El proyecto Django y el **repo git viven en el subdirectorio `EasyPrint/`**, no
  en la carpeta raíz `CotizadorEasyPrint/`.
- El virtualenv está en `CotizadorEasyPrint/env/` (un nivel arriba de `manage.py`).
- Base de datos: `EasyPrint/db.sqlite3`.

## Comandos

Ejecutar desde `EasyPrint/` (ajustar la ruta del python del venv):

```bash
../env/Scripts/python.exe manage.py runserver     # servidor de desarrollo
../env/Scripts/python.exe manage.py test           # toda la suite
../env/Scripts/python.exe manage.py test core productos   # apps puntuales
```

## Apps

- **core**: base compartida — layout, `utils.py` (formateo/parseo de números),
  `decorators.py` (`@solo_gerencia`, `@solo_dashboard`), `roles.py`, context
  processors, home.
- **productos**: `Insumo`, `Producto`, `ComponenteProducto` (M2M producto↔insumo
  con cantidad), categorías, y toda la ABM de insumos/productos + import/export Excel.
- **presupuestos**, **pedidos**: cotizaciones y pedidos; consumen stock de insumos
  y registran `FaltanteInsumo` cuando no alcanza.
- **clientes**, **dashboard**: ABM de clientes y tablero de métricas.
- **tercerizados**: deuda con proveedores externos (ver sección propia) + API
  con token para el agente LLM de gerencia.

## Roles (`core/roles.py`)

Grupos de Django: **Gerencia** (todo), **Administración** (gestión: ABMs,
configuración, caja; sin Dashboard, Usuaries, exportar caja ni tercerizados) y
**Ventas**.
Los permisos están en el dict `PERMISOS` de `core/roles.py` (permiso → grupos):
para mover un permiso entre roles, tocar solo ahí. Vistas: `@solo_gerencia`
(= permiso `gestion`), `@solo_dashboard`, `@solo_usuarios` o
`@requiere_permiso('x')`. Templates: `es_gerencia` (= gestión, incluye
Administración) y `puede.<permiso>`. No consultar `groups.filter(name=...)` a mano.

## Caja: cobros de pedidos (app `caja`)

- `caja.Movimiento`: cada seña / pago / devolución con fecha, medio (efectivo,
  transferencia, tarjeta; `sin_especificar` solo para históricos) y usuario.
  `monto` con signo (devolución < 0).
- `Pedido.senia` = **total cobrado** y `Pedido.saldo` = precio − cobrado; se
  recalculan desde los movimientos (`caja/services.py`). No escribirlos a mano:
  todo cobro pasa por `registrar_movimiento` / `registrar_saldo` / `devolver_cobrado`.
- Cambios de estado (individual y masivo) pasan por `pedidos/estados.py`
  (`cambiar_estado_pedido`): → "Terminado y pagado" puede registrar el saldo;
  → "Cancelado" repone stock, retiene o devuelve lo cobrado y marca
  `bloqueado_cancelado` (irreversible).
- Vista `/caja/` (permiso `caja`): totales por medio y movimientos por período.
  Por ahora solo ingresos; egresos (compras, alquiler, servicios) no se registran.

## Pedidos tercerizados y deuda con proveedores (app `tercerizados`)

Vista `/tercerizados/` (permiso `tercerizados`, **solo Gerencia**: a diferencia
de `caja`, Administración NO la ve). Registra lo que se le encarga a un
proveedor externo y lo que se le pagó, para que la deuda de cuenta corriente
no se descubra recién cuando el proveedor quiere cobrar.

- `PedidoTercerizado`: un encargue (proveedor, descripción, monto, forma de
  pago, estado del trabajo). `monto_pagado` es **denormalizado**: lo recalcula
  `services.recalcular_tercerizado()` desde las imputaciones; no escribirlo a
  mano. `saldo` y `estado_pago` son derivados.
- Vínculo con pedidos nuestros: **M2M** (`TercerizadoPedido`), no FK. Un pedido
  de EasyPrint puede repartirse en varios proveedores o en varios encargues al
  mismo (eso lo resolvía la FK), pero además **un encargue puede cubrir varios
  pedidos nuestros**: la plancha de stickers que junta trabajos de dos clientes
  para aprovechar material. Se escribe con `services.vincular_pedidos()`, que
  reemplaza la lista completa.
- `PagoTercerizado` + `ImputacionPago`: un pago se reparte entre varios
  pedidos del mismo proveedor. Lo no imputado queda **a cuenta**. El reparto
  automático va del pedido más viejo al más nuevo.
- Reglas: no se imputa por encima del saldo del pedido ni del monto del pago;
  un pedido cancelado no suma deuda ni admite pagos; un pedido con pagos
  imputados no se borra, no se cancela y no cambia de proveedor (hay que
  anular el pago primero); el monto no puede bajar de lo ya pagado.
- Toda la escritura pasa por `tercerizados/services.py` (lo comparten la UI y
  la API) y queda en `RegistroAuditoria`, un log **append-only**: su `save()`
  rechaza modificar una entrada ya escrita y su `delete()` rechaza borrarla.
- Al calcular deuda, sumar `monto` de los pagos y `imputaciones__monto` en la
  **misma** consulta infla el total (el JOIN repite el pago una vez por
  imputación): `resumen_deuda` los pide por separado a propósito.

### Convención de la descripción (`tercerizados/instrucciones.py`)

La descripción arranca con los identificadores que usa el proveedor en su
correo, para poder conciliar contra su resumen de cuenta:

    [<factura> · <pedido del proveedor>] - <qué se encargó>
    [FA-A 00005-00078221 · S42352] - 200 lonas 3x2 con ojalillos

No es un campo aparte a propósito: al vivir en la descripción se ve en la
tabla, lo encuentra el buscador y sale en el Excel sin columnas extra.
`instrucciones.py` es la **fuente única** del texto que se le pega al agente:
lo muestra /tercerizados/tokens (con botón de copiar) y lo devuelve
`GET /api/tercerizados/esquema` en `instruccion_completa`. Si cambia la
convención, se toca ese módulo y se actualizan los dos lados solos.

### API del agente LLM (`/api/tercerizados/…`, `tercerizados/api.py`)

Hecha a mano con `JsonResponse` (el proyecto **no usa DRF**; no agregar la
dependencia solo por esto).

- Autentica con `TokenAgente` vía `Authorization: Bearer <token>`. El token se
  guarda hasheado (SHA-256), se muestra una sola vez al crearlo en
  `/tercerizados/tokens` (permiso `tercerizados_tokens`) y **no abre sesión de
  Django**: son las únicas vistas del proyecto que lo aceptan, así que su
  alcance es el CRUD de tercerizados más la lectura de proveedores.
- Permisos por token: leer / crear / editar / borrar / pagar. `pagar` viene
  apagado por defecto. La API no crea proveedores ni toca la auditoría.
- Idempotencia: `referencia_externa` (Message-ID del correo) es única; si el
  agente reprocesa el mismo correo, devuelve el registro existente con
  `duplicado: true` en lugar de duplicarlo.
- `pedidos_internos` es una **lista** de números de pedido (se acepta
  `pedido_interno` suelto por comodidad). El cuerpo se lee en UTF-8 y, si no
  decodifica, se reintenta en latin-1: el separador "·" de la convención no es
  ASCII y no vale perder el registro por la codificación del cliente.
- Los pedidos que entran por API quedan `origen='agente'` y `revisado=False`
  hasta que gerencia los valida.
- `GET /api/tercerizados/esquema` devuelve el contrato completo, para que el
  agente no tenga que adivinarlo.
- Montos: número JSON o string AR (`"45.000,50"`). Un string con punto y 1-2
  decimales (`"45000.50"`) se lee como decimal, con 3 dígitos (`"45.000"`)
  como separador de miles. Ver `_monto()`.

## Cotizador: gráfico y "Partir diseño" (`presupuestos/functions.py`)

- Tipos: A (hojas), B (m² en rollo), C (metros lineales), D (sin gráfico). Un
  rollo es un alto de `ALTO_ROLLO` (100000, "Según cálculo"). El consumo en
  rollo es ancho del producto × largo ocupado × 1,1 (sin márgenes laterales:
  `Producto.ancho` = ancho imprimible).
- **Partir diseño** (solo B/C, botón tijera junto al gráfico): `calcular_franjas`
  corta un solo lado (franjas, nunca grilla) en la menor cantidad (≥ 2) de
  franjas iguales que entren a lo ancho, con `solapamiento` cm (5 por defecto)
  entre vecinas. Con varias copias, `_filas_mixtas` parte solo las que hace
  falta: las que entran enteras (lado cortado a lo ancho) no se parten ni suman
  solapamiento; minimiza filas y, a igualdad, copias partidas. No elige entre
  direcciones ni contra "sin partir": muestra el resultado y el consumo sin
  partir para que el usuario decida. Regenerar alterna a cortar el otro lado solo si eso cambia el
  resultado y mejora lo de sin partir (desde "corto" siempre vuelve a "largo").

## Productos estándar (`productos/estandares.py`)

Un **producto estándar** es una receta de cotización guardada ("Tarjetas 9×5 ·
×100"): se elige de la lista, se dice cuántos **packs** y sale el precio. Vive
como un `Producto` más, en la categoría `CATEGORIA_ESTANDAR`, con tres campos
propios: `producto_base` (el material), `cantidad_base` (cuánto consume un
pack) y `receta_cotizacion` (JSON con los inputs del gráfico).

- **La regla que no se puede romper**: el estándar guarda en `precio` **sólo el
  material con markup** (`cantidad_base × precio del base × factor del base`) y
  lleva `factor = 1`. La mano de obra (`horas_legacy × precio_hora`) y el
  empaquetado los suma la fórmula del cotizador para cualquier producto; si el
  estándar guardara el precio final del pack, se cobrarían dos veces y el pack
  saldría más caro que la cotización que lo originó. Hay un test que cotiza el
  original y el pack y exige el mismo número.
- Por eso los estándares quedan **fuera** del recálculo
  `Insumo → Producto` (`_recalcular_precios_productos_con_insumo`,
  `recalcular_precios_productos`, y la ABM de productos): recalcularlos desde
  sus componentes les borraría el markup. Van en un segundo eslabón,
  `estandares.recalcular_estandares()`, que corre **después** y los deriva de
  su base ya actualizado. No hay ciclos: un estándar no puede ser base de otro.
- **La unidad es el pack**, así el consumo de insumos queda entero (13 hojas
  por pack, no 0,13 por tarjeta) y el circuito de faltantes sigue sin
  fracciones. Los `ComponenteProducto` del estándar se derivan de los del base
  × `cantidad_base` (y se re-derivan en cada sincronización).
- **Tiempos**: el `tiempo_setup` se hereda del base y el resto del tiempo de la
  cotización original queda como `tiempo_unitario` **por pack**, dividido por
  el factor de corrección (el cotizador lo vuelve a aplicar al estimar). Así
  cotizar un pack reproduce el tiempo original y tres packs no triplican el
  setup.
- **Las variantes no se modelan**: si cambia el gramaje o pasa a doble faz ya
  no es el mismo estándar. Hay dos botones en la lista (`/productos/estandares/`):
  *Cotizar* (`/presupuestos/inicio?estandar=<id>`, tipo D, sólo falta la
  cantidad de packs) y *Usar como base* (`?base=<id>`, precarga el formulario
  con la receta para modificarla). Los dos los resuelve
  `core/static/core/js/estandares.js`.
- Se crean desde el modal del precio, con "Guardar como estándar". Los números
  del precio salen de `request.session['cotizacion_previa']`, **no** del
  navegador; del navegador sólo viene la receta (para precargar el formulario)
  y el nombre. Crear un estándar lo puede hacer cualquiera que cotice (mismo
  criterio que el save-back de tiempos); borrarlo o desactivarlo, sólo gestión.
- La receta congela el producto **ya resuelto por tier** (no el representante
  de familia `[N-M]`) y un snapshot de la medida del base, que es de donde sale
  el aviso "la medida cambió, revisá cuánto consume el pack".
- **No entran al Excel de productos** (ni se exportan ni se importan): una fila
  de Excel no trae ni el base ni la receta.

## Ayuda en pantalla: los botones "(i)" (`core/glosario.py`)

Los conceptos del costeo se explican con un botón "(i)" al lado de cada uno:
hover en escritorio, tocándolo en mobile.

- Los textos viven en el dict `GLOSARIO` de `core/glosario.py`, **fuente
  única**: varios conceptos (tasa por hora, los dos pisos) salen en más de una
  pantalla y no sirve que cada una los explique distinto.
- Se insertan con `{% load ayuda %}` + `{% ayuda 'clave' %}`
  (`core/templatetags/ayuda.py`, parcial `core/partials/ayuda.html`). Segundo
  argumento opcional: la posición (`'top'` por defecto).
- Si la clave no existe el tag no dibuja nada. Hay un test que recorre los
  templates y falla si alguna clave usada no está en el glosario.
- El parcial usa `<button>` (recibe foco ⇒ anda el tap en mobile) y
  `data-bs-title`, no `title`, para que no se superponga el tooltip nativo.

Dos trampas ya resueltas, para no repetirlas:

- `core.js` se carga en el `<head>`, así que **nada que toque el DOM puede ir
  al tope del archivo**: corre antes de que exista el `<body>`. Los tooltips
  se inicializan en `DOMContentLoaded` (`inicializarTooltips`). Antes de eso
  no se inicializaba ninguno en toda la app.
- Los modales del proyecto van a `z-index: 1100` y el tooltip de Bootstrap a
  1080, así que dentro de un modal quedaba detrás. `.tooltip` está subido a
  1115 en `styles.css`.

> `{# ... #}` en Django comenta **una sola línea**. Escrito en varias, el
> texto se imprime en la página (pasó dos veces en este repo). Para varias
> líneas va `{% comment %}`; hay un test que lo verifica.

## Convención de números — formato argentino (IMPORTANTE)

Los precios se muestran/ingresan en formato AR: **punto = separador de miles,
coma = separador decimal** (ej: `1.234,56`). Esto es la fuente más común de bugs.

Helpers en `core/utils.py`:

- `format_ar(valor)` → string AR (`1234.56` → `"1.234,56"`).
- `parse_ar(valor)` → `Decimal`. Interpreta strings como formato AR. Es
  **tolerante**: descarta símbolos de moneda, espacios y otros caracteres no
  numéricos antes de parsear (ej: `"$ 1.234,56"` → `Decimal("1234.56")`), y si
  recibe un numérico (int/float/Decimal) lo convierte directo sin reinterpretar
  separadores. Ante entrada inválida/vacía devuelve `Decimal("0.00")`.

Helpers equivalentes en JS: `formatearNumeroLocal` / `parsearNumeroLocal` en
`core/static/core/js/core.js`.

Regla: **cualquier valor monetario que venga de un `request.POST` debe pasar por
`parse_ar`**, nunca por `float()`/`Decimal()` directo, porque el string trae comas.
El modal de insumos precarga el precio con `formatearNumeroLocal(...)` (formato AR,
sin símbolo de moneda; ver `core/static/productos/js/Insumos.js`). Aun así
`parse_ar` es tolerante a símbolos de moneda por defensa en profundidad.

> Historial: un bug hacía que al editar un insumo por la UI el precio se guardara
> en 0 porque el campo se precargaba como `"$ 350,50"` y `parse_ar` devolvía 0 al
> no poder parsear el `$`. Se corrigió (1) haciendo `parse_ar` tolerante y (2)
> quitando el prefijo `"$ "` del precarga en `Insumos.js`. Test de regresión en
> `core/tests.py::ParseArTests`.

## Modelo de stock de insumos (concepto clave)

`Insumo` distingue dos magnitudes:

- `unidad_medida`: unidad de **compra** (ej: "resma", "rollo").
- `unidad_composicion`: unidad de **uso** (ej: "hoja", "cm²").
- `factor_conversion`: cuántas unidades de uso hay por unidad de compra
  (ej: 1 resma = 500 hojas → factor 500).
- `stock`: se guarda internamente en **unidad de compra**.
- `stock_real()` = `stock * factor_conversion` → unidad de uso.

En la UI el usuario ingresa/ve el **stock real** (unidades de uso). El backend
divide por el factor para guardar `stock`. Ver `guardar_insumo` en
`productos/views.py` y `reemplazar_stock` en `productos/stock.py`.

`precio` es el costo por unidad de compra. Al editar un insumo se recalcula el
precio de todos los productos no tercerizados que lo usan
(`_recalcular_precios_productos_con_insumo`).

**Decimales / unidades de uso enteras**: las unidades de uso (stock real) se
cuentan por unidades enteras (hojas, unidades, etc.). Como el stock interno se
guarda en unidad de compra (float) y `stock_real()` = `stock * factor`, la
conversión puede arrastrar decimales espurios (ej: "102,27 hojas"). Por eso el
**stock real se redondea a entero solo a nivel de presentación**: la tabla de
insumos usa `floatformat:"0"` y el endpoint `info_insumo` devuelve
`round(stock_real())` para precargar el modal. **No** redondear en el modelo:
`stock_real()` se usa en la lógica de consumo de stock de `pedidos`
(`pedidos/views.py`) y debe conservar precisión.

Unicidad de insumos: constraint `UniqueConstraint(Lower('nombre'))` — no puede
haber dos insumos con el mismo nombre ignorando mayúsculas. La importación por
Excel busca con `nombre__iexact` para no crear duplicados.

## Faltantes de insumos (`productos/stock.py`)

Toda la lógica de stock/faltantes vive en `productos/stock.py`; las vistas de
pedidos y productos solo la llaman.

- Al confirmar un pedido, `descontar_producto` reserva insumos; si no alcanzan,
  el stock queda en 0 y se crea un `FaltanteInsumo` (en unidad de uso).
- Invariante: stock > 0 ⇒ sin faltantes abiertos. Todo ingreso de material
  (`aplicar_ingreso`: compra, edición, importación) cubre primero los faltantes.
- **Prioridad**: fecha de entrega más cercana primero (sin fecha al final),
  luego orden de registro. `Faltantes.js` simula con el mismo orden: si se
  cambia uno, cambiar el otro. Al registrar una compra se puede alterar por
  pedido (`priorizados` primero, `postergados` al final, sin excluirlos).
- `FaltanteInsumo.motivo_cierre`: `'stock'` (llegó material; legacy `''` se
  trata igual) o `'pedido'` (el pedido pasó a Terminado). Solo los `'pedido'` se
  reactivan si el pedido vuelve a abrirse (`aplicar_cambio_estado`).
- `reponer_pedido` (borrar/cancelar) devuelve solo lo realmente descontado:
  necesario − lo que nunca se cubrió. Un pedido terminado no devuelve nada.
- Vista `/productos/insumos/faltantes/` (+ lista de compra en Excel y
  "Registrar compra"). `Proveedor` se vincula a `Insumo.proveedor`.

## Flujo guardar insumo desde la UI

1. `Insumos.js` intercepta el submit del form, arma `FormData` y hace POST a
   `/productos/guardarInsumo/`, esperando JSON `{ok, mensaje, info_reposicion}`.
2. `guardar_insumo` valida nombre/duplicados, parsea precio con `parse_ar`,
   convierte `stock_real` → `stock` dividiendo por `factor_conversion`, y en
   edición pasa por `procesar_reposicion_insumo_por_edicion` (compensa faltantes).
3. El front guarda el estado de la DataTable en `sessionStorage` y recarga.

El path de **import/export por Excel** es independiente del modal (usa openpyxl en
`importar_insumos_excel`); por eso puede comportarse distinto al alta/edición manual.
