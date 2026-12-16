"""Filtro "Material" de la tabla de pedidos.

El material es el `Producto` que se elige en el cotizador debajo de la
Categoría (`ProductoCotizado.insumo`). La pantalla del cotizador lo rotula
"Insumo", pero no es el `Insumo` del stock: el filtro se llama "Material",
como lo nombra el manual, para no confundirlos. En el código sigue diciendo
"insumo", igual que el campo del modelo.

Dos decisiones para que el select no tenga cientos de opciones:

- Sólo se ofrece lo que aparece en algún pedido, no todo el catálogo.
- Los escalones de cantidad de un mismo producto ("... [1-5]", "... [6-30]")
  son una sola opción: la familia. Se agrupan sin distinguir mayúsculas,
  porque en el catálogo hay escalones de la misma familia cargados con
  distinta capitalización ("BYN" / "byn").

La clave de cada opción es "<id de categoría>|<familia en minúsculas>": no
depende de qué escalón se usó primero, así que el filtro que el navegador
guarda en sessionStorage sigue sirviendo al día siguiente.
"""
import json
from collections import defaultdict

from presupuestos.views import _RANGO_RE
from productos.models import ProductoCotizado

SIN_CATEGORIA = 'Sin categoría'


def familia(nombre):
    """El nombre del producto sin el escalón de cantidad final ("[N-M]").

    Los espacios repetidos se colapsan: en el catálogo hay escalones de la
    misma familia cargados con doble espacio ("Matelina de  300g") y, si no,
    la familia aparecía dos veces en el select.
    """
    nombre = (nombre or '').strip()
    m = _RANGO_RE.match(nombre)
    if m:
        nombre = m.group(1)
    return ' '.join(nombre.split())


def _clave(categoria_id, nombre_familia):
    return f"{categoria_id or ''}|{nombre_familia.lower()}"


def insumos_de_pedidos(presupuestos):
    """Arma el filtro para los pedidos de esos números de presupuesto.

    Devuelve `(opciones, por_presupuesto)`:

    - `opciones`: `[(categoría, [(clave, etiqueta), ...]), ...]`, ordenado
      por categoría y etiqueta, listo para los `<optgroup>`.
    - `por_presupuesto`: `{número: [clave, ...]}` con las familias de cada
      presupuesto, para marcar las filas de la tabla.

    Es una sola consulta, sin importar cuántos pedidos haya.
    """
    filas = (
        ProductoCotizado.objects
        .filter(presupuesto_id__in=presupuestos)
        # Por id: si una familia tiene escalones con distinta capitalización,
        # la etiqueta es la del escalón más viejo y no cambia de una carga a
        # otra.
        .order_by('insumo_id')
        .values_list('presupuesto_id', 'insumo__nombre',
                     'insumo__categoria_id', 'insumo__categoria__nombre')
    )

    etiquetas = {}                       # clave -> (categoría, etiqueta)
    por_presupuesto = defaultdict(set)
    for presupuesto, nombre, cat_id, cat_nombre in filas:
        nombre_familia = familia(nombre)
        clave = _clave(cat_id, nombre_familia)
        etiquetas.setdefault(
            clave, (cat_nombre or SIN_CATEGORIA, nombre_familia))
        por_presupuesto[presupuesto].add(clave)

    grupos = defaultdict(list)
    for clave, (categoria, etiqueta) in etiquetas.items():
        grupos[categoria].append((clave, etiqueta))
    opciones = [
        (categoria, sorted(items, key=lambda i: i[1].lower()))
        for categoria, items in sorted(grupos.items(),
                                       key=lambda g: g[0].lower())
    ]
    return opciones, {p: sorted(c) for p, c in por_presupuesto.items()}


def marcar_pedidos(pedidos):
    """Evalúa los pedidos y le pone a cada uno `insumos_json` (la lista de
    claves de su presupuesto, en JSON) para el `data-insumos` de la fila.

    Devuelve `(pedidos como lista, opciones del select)`.
    """
    pedidos = list(pedidos)
    presupuestos = {p.presupuesto for p in pedidos if p.presupuesto}
    opciones, por_presupuesto = insumos_de_pedidos(presupuestos)
    for p in pedidos:
        p.insumos_json = json.dumps(por_presupuesto.get(p.presupuesto, []))
    return pedidos, opciones
