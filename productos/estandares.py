"""Productos estándar: recetas de cotización guardadas (PLAN_v3.10.md, lote E).

Un estándar es un `Producto` más, en la categoría "Producto estándar", que
guarda lo que hace falta para repetir una cotización sin volver a cargar todo:
el material del que sale el precio (`producto_base`), cuánto consume un pack
(`cantidad_base`) y los inputs del gráfico (`receta_cotizacion`).

Dos reglas que no se pueden romper:

1. **El precio es sólo material con markup** (§5.4 del plan):
   `precio = cantidad_base × precio del base × factor del base`, con
   `factor = 1`. La mano de obra y el empaquetado los agrega la fórmula del
   cotizador para cualquier producto; si el estándar guardara el precio final
   del pack, se sumarían dos veces y el pack saldría más caro que la
   cotización que lo originó.
2. **La unidad es el pack.** Se cotiza poniendo 1, 2, 3… packs, así el consumo
   de insumos queda entero (13 hojas por pack, no 0,13 por tarjeta) y el
   circuito de faltantes sigue andando sin fracciones.

Toda la escritura de estándares pasa por acá: las vistas sólo llaman.
"""

from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction

from .models import Categoria, ComponenteProducto, Producto

CATEGORIA_ESTANDAR = 'Producto estándar'

CENTAVO = Decimal('0.01')
# tiempo_unitario es DecimalField(decimal_places=4)
MILESIMA = Decimal('0.0001')


def categoria_estandar():
    """La categoría de los estándares, creándola la primera vez."""
    cat = Categoria.objects.filter(nombre__iexact=CATEGORIA_ESTANDAR).first()
    if cat is None:
        cat = Categoria.objects.create(nombre=CATEGORIA_ESTANDAR)
    return cat


def estandares():
    """Queryset de todos los estándares (activos e inactivos)."""
    return Producto.objects.filter(categoria__nombre__iexact=CATEGORIA_ESTANDAR)


def es_estandar(producto):
    return bool(producto.categoria_id and producto.categoria and
                producto.categoria.nombre.lower() == CATEGORIA_ESTANDAR.lower())


def precio_unitario(producto):
    """Lo que el cotizador usa como precio del material de un producto."""
    return producto.precio_proveedor if producto.tercerizado else producto.precio


def precio_pack(base, cantidad_base):
    """Material con markup de un pack. Ver la regla 1 del módulo."""
    bruto = (Decimal(str(cantidad_base or 0)) * precio_unitario(base) *
             Decimal(base.factor))
    return bruto.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def tiempos_pack(base, t_produccion, factor_correccion):
    """Tiempos del estándar a partir del tiempo de la cotización original.

    El setup se hereda del base (cotizar 3 packs no debe triplicarlo) y el
    resto del tiempo queda como tiempo por pack. Se divide por el factor de
    corrección porque el cotizador lo vuelve a aplicar al estimar:
    `tiempo_estimado = (setup + unitario × cantidad) × factor`. Así cotizar un
    pack reproduce el tiempo de la cotización que originó el estándar.
    """
    setup = Decimal(base.tiempo_setup or 0)
    factor = Decimal(str(factor_correccion or 1))
    if factor <= 0:
        factor = Decimal('1')
    unitario = Decimal(str(t_produccion or 0)) / factor - setup
    if unitario < 0:
        unitario = Decimal('0')
    return setup, unitario.quantize(MILESIMA, rounding=ROUND_HALF_UP)


def nombre_disponible(nombre, excluir_id=None):
    """No puede haber dos estándares con el mismo nombre (ignorando mayúsculas):
    en el desplegable del cotizador serían indistinguibles."""
    qs = estandares().filter(nombre__iexact=nombre.strip())
    if excluir_id:
        qs = qs.exclude(id=excluir_id)
    return not qs.exists()


def _componentes_base(base):
    if base is None or base.tercerizado:
        return []
    return list(ComponenteProducto.objects.filter(
        producto=base).select_related('insumo'))


def derivar_componentes(estandar):
    """Componentes del estándar = los del base × cantidad_base.

    Es lo que hace que confirmar un pedido descuente stock y registre
    faltantes como con cualquier otro producto.
    """
    ComponenteProducto.objects.filter(producto=estandar).delete()
    for comp in _componentes_base(estandar.producto_base):
        ComponenteProducto.objects.create(
            producto=estandar,
            insumo=comp.insumo,
            cantidad=comp.cantidad * (estandar.cantidad_base or 0),
            unidad=comp.unidad,
            alternativo=comp.alternativo,
        )


def sincronizar(estandar):
    """Vuelve a derivar precio y componentes desde el base. Devuelve si pudo.

    No se sincroniza un estándar cuyo base se borró: su precio queda congelado
    en el último válido, que es mejor que ponerlo en cero.
    """
    base = estandar.producto_base
    if base is None:
        return False
    estandar.precio = precio_pack(base, estandar.cantidad_base)
    estandar.precio_proveedor = Decimal('0')
    estandar.factor = Decimal('1')
    estandar.tercerizado = False
    estandar.save(update_fields=['precio', 'precio_proveedor', 'factor',
                                 'tercerizado'])
    derivar_componentes(estandar)
    return True


def recalcular_estandares(bases=None):
    """Segundo eslabón de la cascada `Insumo → Producto → Producto estándar`.

    `bases` acota a los estándares de esos productos (lo que se necesita al
    editar un insumo); sin argumento recorre todos. Corre SIEMPRE después de
    recalcular los productos base, porque lee su precio ya actualizado.

    No hay ciclos posibles: un estándar no puede ser base de otro (lo rechaza
    `crear_estandar`).
    """
    qs = estandares().select_related('producto_base')
    if bases is not None:
        ids = {getattr(b, 'id', b) for b in bases}
        if not ids:
            return 0
        qs = qs.filter(producto_base_id__in=ids)
    return sum(1 for e in qs if sincronizar(e))


@transaction.atomic
def crear_estandar(nombre, base, cantidad_base, t_produccion,
                   factor_correccion, receta=None):
    """Crea el estándar a partir de una cotización ya calculada.

    Los números del precio (base, cantidad_base, tiempo) vienen de la sesión
    del cotizador, no del navegador: la receta sólo se usa para "Usar como
    base". Devuelve el Producto creado y levanta ValueError con un mensaje
    para el usuario si algo no cierra.
    """
    nombre = (nombre or '').strip()
    if not nombre:
        raise ValueError('El nombre no puede estar vacío.')
    if base is None:
        raise ValueError('No se encontró el producto de la cotización.')
    if es_estandar(base):
        # Un estándar de un estándar duplicaría el markup y abriría ciclos en
        # la cascada de precios.
        raise ValueError('No se puede guardar un estándar a partir de otro '
                         'estándar. Usalo como base y cotizá desde el material.')
    cantidad_base = float(cantidad_base or 0)
    if cantidad_base <= 0:
        raise ValueError('La cotización no tiene cantidad de material.')
    if not nombre_disponible(nombre):
        raise ValueError(f'Ya existe un producto estándar llamado "{nombre}".')

    setup, unitario = tiempos_pack(base, t_produccion, factor_correccion)
    estandar = Producto.objects.create(
        nombre=nombre,
        categoria=categoria_estandar(),
        producto_base=base,
        cantidad_base=cantidad_base,
        receta_cotizacion=receta or {},
        # El tipo D no usa medidas de pliego: el pack ya es la unidad.
        ancho=0,
        alto=0,
        tercerizado=False,
        factor=Decimal('1'),
        precio=precio_pack(base, cantidad_base),
        tiempo_setup=setup,
        tiempo_unitario=unitario,
    )
    derivar_componentes(estandar)
    return estandar


def avisos(estandar):
    """Motivos por los que un estándar puede haber quedado desactualizado.

    Lista de textos listos para mostrar; vacía si está todo bien. El precio no
    entra acá: ese se actualiza solo con la cascada, que es el objetivo.
    """
    base = estandar.producto_base
    receta = estandar.receta_cotizacion or {}
    snap = receta.get('base') or {}
    avisos_ = []

    if base is None:
        nombre = snap.get('nombre') or 'el material original'
        avisos_.append(
            f'El producto base ({nombre}) ya no existe: el precio quedó '
            f'congelado en el último calculado.')
        return avisos_

    if not base.activo:
        avisos_.append(f'El producto base "{base.nombre}" está desactivado.')

    # Si cambió la medida del pliego/rollo, las "13 hojas por pack" que calculó
    # el gráfico ya no tienen por qué seguir siendo ciertas.
    ancho_snap, alto_snap = snap.get('ancho'), snap.get('alto')
    if ancho_snap is not None and alto_snap is not None:
        if (_distinto(base.ancho, ancho_snap) or _distinto(base.alto, alto_snap)):
            avisos_.append(
                f'La medida de "{base.nombre}" cambió desde que se guardó este '
                f'estándar ({_medida(ancho_snap, alto_snap)} → '
                f'{_medida(base.ancho, base.alto)}): revisá cuánto material '
                f'consume el pack.')
    return avisos_


def _distinto(a, b, tol=0.001):
    try:
        return abs(float(a or 0) - float(b or 0)) > tol
    except (TypeError, ValueError):
        return True


def _medida(ancho, alto):
    def _n(v):
        try:
            v = float(v or 0)
        except (TypeError, ValueError):
            return '?'
        return f'{v:g}'.replace('.', ',')
    return f'{_n(ancho)} × {_n(alto)} cm'
