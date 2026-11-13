from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http.response import JsonResponse, FileResponse
from .models import Producto, Categoria, Insumo, ComponenteProducto, FaltanteInsumo, Proveedor
from .stock import reemplazar_stock, aplicar_ingreso, ordenar_por_prioridad
from . import estandares
from django.db import transaction
from django.views.decorators.http import require_POST
from django.db.models import Count
from collections import defaultdict
import json
import openpyxl.styles
from .functions import *
from django.contrib import messages
import openpyxl
from openpyxl import Workbook
from django.http import HttpResponse, Http404
from django.utils import timezone
from core.utils import format_ar, parse_ar, parse_decimal_flexible
from core.decorators import solo_gerencia
from core.roles import es_gestion
from core import costos
from decimal import Decimal, InvalidOperation
import re

# Regex compartido: detecta "Nombre [N-M]" o "Nombre [N-INF]"
_RANGO_RE = re.compile(r'^(.*?)\s*\[(\d+)[-]([\d]+|INF)\]\s*$')

app_name = 'productos'

# -------------------------PRODUCTOS----------------------------------
# Muestra la tabla de productos.


@login_required
def productos(request):
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    prods = Producto.objects.all()
    if es_gestion(request.user):
        autorizado = True
    data = {
        'usuario': usuario_nombre,
        'img': img,
        'prods': prods,
        'autorizado': autorizado,
    }
    return render(request, 'productos/productos.html', data)


@login_required
def obtener_producto(request, producto_id):
    producto = get_object_or_404(Producto, id=producto_id)
    data = {
        "id": producto.id,
        "nombre": producto.nombre,
        "categoria_id": producto.categoria.id,
        "ancho": producto.ancho,
        "alto": producto.alto,
        "tercerizado": producto.tercerizado,
        "precio_proveedor": producto.precio_proveedor,
        "margen": producto.factor,
        "tiempo_setup": producto.tiempo_setup,
        "tiempo_unitario": producto.tiempo_unitario,
        "insumos": []
    }

    if not producto.tercerizado:
        componentes = ComponenteProducto.objects.filter(producto=producto)
        for comp in componentes:
            data["insumos"].append({
                "id": comp.insumo.id,
                "cantidad": comp.cantidad
            })

    return JsonResponse(data)


@login_required
def obtener_tiempos_producto(request, producto_id):
    """Tiempos de producción de un producto + tiempo estimado ya calculado (Fase 2).

    El cotizador precarga con esto el input de tiempo. La fórmula vive en el
    backend (``core.costos.tiempo_estimado``) para poder testearla; el front solo
    pisa el input con ``tiempo_estimado`` cuando ``tiene_tiempos`` es True.

    ``cantidad`` es la magnitud convergida (hojas/m²/metros/unidades), la misma
    que multiplica al precio del insumo. Sin tiempos configurados no se toca el
    input: queda el default de 1h (neutro, como antes de la Fase 2).
    """
    producto = get_object_or_404(Producto, id=producto_id)

    try:
        cantidad = Decimal(str(request.GET.get("cantidad", "0")))
    except (InvalidOperation, ValueError):
        cantidad = Decimal("0")
    if cantidad < 0:
        cantidad = Decimal("0")

    tiene_tiempos = (producto.tiempo_setup > 0 or producto.tiempo_unitario > 0)
    factor = costos.factor_correccion_tiempos()

    estimado = None
    if tiene_tiempos:
        estimado = costos.tiempo_estimado(
            producto.tiempo_setup, producto.tiempo_unitario, cantidad, factor)

    return JsonResponse({
        "tiempo_setup": float(producto.tiempo_setup),
        "tiempo_unitario": float(producto.tiempo_unitario),
        "factor_correccion": float(factor),
        "tiene_tiempos": tiene_tiempos,
        "tiempo_estimado": round(float(estimado), 2) if estimado is not None else None,
    })


@login_required
def guardar_tiempos_producto(request):
    """Persiste en el producto los tiempos ajustados a mano en una cotización
    (Fase 2, save-back). Abierto a cualquier vendedor por decisión de producto:
    el contexto real es una sola PC con usuario de Gerencia, y la traza queda en
    el t_produccion de cada ProductoCotizado y en la leyenda mostrada al cotizar.
    """
    if request.method != "POST":
        return JsonResponse({"ok": False, "mensaje": "Método no permitido"}, status=405)
    try:
        producto = get_object_or_404(Producto, id=request.POST.get("producto_id"))
        setup = parse_decimal_flexible(request.POST.get("tiempo_setup")) or Decimal("0")
        unitario = parse_decimal_flexible(request.POST.get("tiempo_unitario")) or Decimal("0")
        if setup < 0 or unitario < 0:
            return JsonResponse({"ok": False, "mensaje": "Los tiempos no pueden ser negativos."})
        producto.tiempo_setup = setup
        producto.tiempo_unitario = unitario
        producto.save(update_fields=["tiempo_setup", "tiempo_unitario"])
        return JsonResponse({"ok": True})
    except Exception as e:
        return JsonResponse({"ok": False, "mensaje": f"No se pudieron guardar los tiempos: {e}"})


@login_required
def obtener_dimensiones_producto(request, producto_id):
    producto = get_object_or_404(Producto, id=producto_id)
    data = {
        "ancho": producto.ancho,
        "alto": producto.alto
    }
    return JsonResponse(data)


@login_required
def obtener_productos_categoria(request, categoria_id):
    """
    Devuelve un producto representante por familia.
    Productos con el mismo nombre base (ignorando el rango [N-M] y la capitalización)
    se agrupan y solo se devuelve el primero encontrado.
    """
    productos = Producto.objects.filter(
        categoria_id=categoria_id, activo=True
    ).values("id", "nombre").order_by("nombre")

    familias = {}   # key: base_lower → {"id": ..., "nombre": ...}
    for prod in productos:
        nombre = prod["nombre"].strip()
        m = _RANGO_RE.match(nombre)
        if m:
            base = m.group(1).strip()
            key = base.lower()
            if key not in familias:
                familias[key] = {"id": prod["id"], "nombre": base}
        else:
            key = nombre.lower()
            if key not in familias:
                familias[key] = {"id": prod["id"], "nombre": nombre}

    return JsonResponse(list(familias.values()), safe=False)


# Vista que recibe la información de los modales de editar y agregar producto para luego actualizar la base de datos.


@login_required
@solo_gerencia
def guardar_producto(request):
    try:

        # 1. Recopilar datos
        id_producto = request.POST.get("id_producto")
        nombre = request.POST.get("productoNombre")
        categoria_id = request.POST.get("productoCategoria")
        ancho = float(request.POST.get("productoAncho") or 0)
        alto = float(request.POST.get("productoAlto") or 0)
        tercerizado = request.POST.get("tercerizado") == "on"
        precio = float(request.POST.get(
            "productoPrecio") or 0)
        margen = float(parse_ar(request.POST.get("productoMargen")) or 1)
        # Tiempos de producción (Fase 2). Son horas: decimales chicos, así que se
        # parsean con parse_decimal_flexible (el punto es decimal, no miles).
        tiempo_setup = parse_decimal_flexible(
            request.POST.get("productoTiempoSetup")) or Decimal("0")
        tiempo_unitario = parse_decimal_flexible(
            request.POST.get("productoTiempoUnitario")) or Decimal("0")
        categoria = get_object_or_404(Categoria, id=categoria_id)

        # 2. Crear o editar producto
        if id_producto and id_producto != "0":
            producto = get_object_or_404(Producto, id=id_producto)
            accion = "actualizado"
        else:
            producto = Producto()
            accion = "creado"

        producto.nombre = nombre
        producto.categoria = categoria
        producto.ancho = ancho
        producto.alto = alto
        producto.tercerizado = tercerizado
        if tercerizado:
            producto.precio = 0
            producto.precio_proveedor = precio
        else:
            producto.precio = precio
            producto.precio_proveedor = 0
        producto.factor = margen
        producto.tiempo_setup = tiempo_setup
        producto.tiempo_unitario = tiempo_unitario
        producto.save()

        # 3. Procesar insumos si no es tercerizado
        if not tercerizado:
            # Limpiar composiciones anteriores si es edición
            ComponenteProducto.objects.filter(producto=producto).delete()

            # Extraer insumos desde request.POST
            # Ejemplo esperado:
            # insumo_0_id, insumo_0_cantidad
            # insumo_1_id, insumo_1_cantidad
            for key in request.POST:
                if key.startswith("insumo_") and key.endswith("_id"):
                    idx = key.split("_")[1]
                    insumo_id = request.POST.get(f"insumo_{idx}_id")
                    cantidad = float(request.POST.get(
                        f"insumo_{idx}_cantidad") or 0)

                    if insumo_id and cantidad > 0:
                        insumo = get_object_or_404(Insumo, id=insumo_id)
                        ComponenteProducto.objects.create(
                            producto=producto,
                            insumo=insumo,
                            cantidad=cantidad
                        )

            # Calcular precio desde los componentes guardados (no confiar en el frontend)
            precio_calculado = sum(
                float(comp.insumo.precio / comp.insumo.factor_conversion) * comp.cantidad
                for comp in ComponenteProducto.objects.filter(producto=producto)
            )
            producto.precio = round(precio_calculado, 2)
            producto.save()

            # Un estándar editado desde la ABM de productos no puede quedar con
            # el precio de sus componentes: perdería el markup del material
            # (§5.4 del plan). Vuelve a derivarse del producto base.
            if estandares.es_estandar(producto) and producto.producto_base_id:
                estandares.sincronizar(producto)

        # 3b. Los estándares que usan este producto como material siguen su
        # precio y su composición (cascada del lote E).
        estandares.recalcular_estandares(bases=[producto])

        # 4. Respuesta OK
        mensaje = f"Producto {accion} correctamente."
        return JsonResponse({"ok": True, "mensaje": mensaje, "redirect_url": "/productos"})

    except Exception as e:
        print(f"Error al guardar producto: {e}")
        return JsonResponse({"ok": False, "mensaje": "No se pudo guardar el producto. Revisá los datos."})

# Vista que permite borrar un producto de la base de datos.


@login_required
@solo_gerencia
def borrar_producto(request, producto_id):
    try:
        prod = Producto.objects.filter(pk=producto_id)
        prod.delete()
        messages.success(request, 'El producto se ha borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se ha podido borrar el producto. Error({e})')
    return redirect('/productos', messages)
# Devuelve los insumos activos en formato JSON para ser utilizados en una petición AJAX desde el frontend.


@login_required
def insumos_select(request):
    insumos = Insumo.objects.filter(activo=True).values('id', 'nombre')
    return JsonResponse(list(insumos), safe=False)


@login_required
def categorias_select(request):
    categorias = Categoria.objects.all().values('id', 'nombre')
    return JsonResponse(list(categorias), safe=False)


@login_required
def datos_insumo(request, id):
    try:
        insumo = Insumo.objects.get(pk=id)
        precio = insumo.precio/insumo.factor_conversion
    except Insumo.DoesNotExist:
        raise Http404("Insumo no encontrado")

    return JsonResponse({'nombre': insumo.nombre, 'precio': precio, 'u_de_uso': insumo.unidad_composicion})


# Función que carga productos desde un archivo excel.

@login_required
def importar_productos_excel(request):
    if request.method == 'POST' and request.FILES.get('excel_file'):
        excel_file = request.FILES['excel_file']
        wb = openpyxl.load_workbook(excel_file)
        ws = wb.active

        encabezados = [str(cell.value).strip() for cell in ws[1]]
        errores = []
        creados = 0
        actualizados = 0

        for idx, fila in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            try:
                fila_data = dict(zip(encabezados, fila))

                nombre = str(fila_data.get("Nombre", "")).strip()
                ancho = float(fila_data.get("Ancho") or 0)
                alto = float(fila_data.get("Alto") or 0)
                precio_excel = float(fila_data.get("Precio") or 0)
                factor = float(fila_data.get("Factor") or 1.0)
                # Tiempos de producción (Fase 2). Opcionales: si la columna no
                # está o viene vacía, quedan en 0 (producto sin tiempos → 1h).
                tiempo_setup = parse_decimal_flexible(
                    fila_data.get("Tiempo setup")) or Decimal("0")
                tiempo_unitario = parse_decimal_flexible(
                    fila_data.get("Tiempo unitario")) or Decimal("0")
                categoria_nombre = str(fila_data.get("Categoría", "")).strip()

                # Los productos estándar se administran desde su propia
                # pantalla: una fila de Excel no trae el producto base ni la
                # receta, así que importarla dejaría un estándar roto.
                if categoria_nombre.lower() == estandares.CATEGORIA_ESTANDAR.lower():
                    errores.append(
                        f"Fila {idx}: '{nombre}' es un producto estándar y no se "
                        f"importa por Excel (se crea desde una cotización).")
                    continue

                valor_raw = str(fila_data.get(
                    "Tercerizado", "")).strip().lower()
                if valor_raw in ["si", "sí", "s", "true", "1", "x"]:
                    tercerizado = True
                elif valor_raw in ["no", "n", "false", "0"]:
                    tercerizado = False
                else:
                    errores.append(
                        f"Fila {idx}: Valor inválido para 'Tercerizado' → '{valor_raw}'")
                    continue

                categoria = Categoria.objects.filter(
                    nombre__iexact=categoria_nombre).first()
                if not categoria and categoria_nombre:
                    categoria = Categoria.objects.create(
                        nombre=categoria_nombre)

                producto, creado = Producto.objects.update_or_create(
                    nombre=nombre,
                    defaults={
                        "ancho": ancho,
                        "alto": alto,
                        "tercerizado": tercerizado,
                        "factor": factor,
                        "tiempo_setup": tiempo_setup,
                        "tiempo_unitario": tiempo_unitario,
                        "categoria": categoria,
                        "activo": True,
                    }
                )

                if creado:
                    creados += 1
                else:
                    actualizados += 1
                if not tercerizado:
                    componentes = []
                    for key, value in fila_data.items():
                        if key.lower() in ["nombre", "alto", "ancho", "precio", "tercerizado", "categoría", "factor", "tiempo setup", "tiempo unitario"]:
                            continue  # No intentar parsear estas columnas

                        if not value:
                            continue

                        if isinstance(value, str) and ";" in value:
                            try:
                                nombre_insumo, cantidad_str = value.split(";")
                                nombre_insumo = nombre_insumo.strip()
                                cantidad = float(cantidad_str.strip())
                            except Exception as e:
                                errores.append(
                                    f"Fila {idx}: Error al descomponer insumo en '{value}' → {e}")
                                continue
                        else:
                            errores.append(
                                f"Fila {idx}: Valor inesperado en columna '{key}' → '{value}', se esperaba formato 'nombre;cantidad'")
                            continue

                        insumo = Insumo.objects.filter(
                            nombre__iexact=nombre_insumo).first()
                        if not insumo:
                            errores.append(
                                f"Fila {idx}: Insumo no encontrado → '{nombre_insumo}'")
                            continue

                        ComponenteProducto.objects.update_or_create(
                            producto=producto,
                            insumo=insumo,
                            defaults={
                                "cantidad": cantidad,
                                "unidad": insumo.unidad_composicion,
                                "alternativo": False
                            }
                        )

                        componentes.append({
                            "precio": float(insumo.precio/insumo.factor_conversion),
                            "cantidad": cantidad
                        })

                    # Calcular precio desde los componentes guardados en DB
                    precio_total = sum(
                        float(comp.insumo.precio / comp.insumo.factor_conversion) * comp.cantidad
                        for comp in ComponenteProducto.objects.filter(producto=producto).select_related('insumo')
                    )
                    producto.precio = round(precio_total, 2)
                else:
                    producto.precio_proveedor = precio_excel
                producto.save()

            except Exception as e:
                errores.append(f"Fila {idx}: Error inesperado → {str(e)}")

        if errores:
            log_contenido = "\n".join(errores)
            mensaje = (
                f"Carga completada: {creados} nuevos, {actualizados} actualizados, "
                f"{len(errores)} errores. Revisá el archivo de log descargado."
            )
            return JsonResponse({
                "ok": True,
                "mensaje": mensaje,
                "tiene_errores": True,
                "log_contenido": log_contenido,
                "log_nombre": "errores_productos.txt",
            })
        else:
            return JsonResponse({
                "ok": True,
                "mensaje": f"Carga completada: {creados} nuevos, {actualizados} actualizados, sin errores.",
                "tiene_errores": False,
            })

    return JsonResponse({"ok": False, "mensaje": "No se recibió ningún archivo."})


# Vista que permite general un excel con los productos de la base de datos.
@login_required
def exportar_productos_excel(request):
    wb = Workbook()
    ws = wb.active
    ws.title = "Productos"

    # Encabezados fijos
    headers = ["Nombre", "Ancho", "Alto",
               "Tercerizado", "Precio", "Factor",
               "Tiempo setup", "Tiempo unitario", "Categoría"]
    max_insumos = 0
    filas = []

    # Recorremos productos. Los estándares quedan afuera: su precio y sus
    # componentes se derivan del producto base, así que reimportarlos como
    # productos sueltos los rompería (ver productos/estandares.py).
    productos_exportables = Producto.objects.filter(activo=True).exclude(
        categoria__nombre__iexact=estandares.CATEGORIA_ESTANDAR).order_by("nombre")
    for producto in productos_exportables:
        fila = [
            producto.nombre,
            producto.ancho,
            producto.alto,
            "Sí" if producto.tercerizado else "No",
            producto.precio_proveedor if producto.tercerizado else producto.precio,
            producto.factor,
            producto.tiempo_setup,
            producto.tiempo_unitario,
            producto.categoria.nombre if producto.categoria else "",
        ]

        # Para productos no tercerizados, agregamos insumos
        insumos = []
        if not producto.tercerizado:
            componentes = ComponenteProducto.objects.filter(
                producto=producto).order_by("id")
            for comp in componentes:
                valor = f"{comp.insumo.nombre};{comp.cantidad}"
                insumos.append(valor)
        max_insumos = max(max_insumos, len(insumos))
        fila.extend(insumos)
        filas.append(fila)

    # Extendemos headers con columnas de insumos: Insumo_0;cantidad, etc.
    for i in range(max_insumos):
        headers.append(f"Insumo_{i};cantidad")

    # Escribimos encabezados
    ws.append(headers)

    # Escribimos datos
    for fila in filas:
        # Completamos con celdas vacías si faltan insumos
        while len(fila) < len(headers):
            fila.append("")
        ws.append(fila)

    # Preparamos respuesta HTTP con Excel adjunto
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = "attachment; filename=productos_exportados.xlsx"
    wb.save(response)
    return response


# Vista que permite borrar todos los productos.

@login_required
@solo_gerencia
def recalcular_precios_productos(request):
    """Recalcula el precio de todos los productos no-tercerizados a partir de sus insumos."""
    actualizados = 0
    errores = []
    # Los estándares no se recalculan desde sus insumos (perderían el markup
    # del base): van después, con recalcular_estandares().
    productos_nt = Producto.objects.filter(tercerizado=False).exclude(
        categoria__nombre__iexact=estandares.CATEGORIA_ESTANDAR)
    for producto in productos_nt:
        try:
            componentes = ComponenteProducto.objects.filter(producto=producto).select_related('insumo')
            if componentes.exists():
                precio_calculado = sum(
                    float(comp.insumo.precio / comp.insumo.factor_conversion) * comp.cantidad
                    for comp in componentes
                )
                producto.precio = round(precio_calculado, 2)
                producto.save()
                actualizados += 1
        except Exception as e:
            errores.append(f"{producto.nombre}: {e}")
    actualizados += estandares.recalcular_estandares()
    return JsonResponse({
        "ok": True,
        "actualizados": actualizados,
        "errores": errores,
        "mensaje": f"Se recalcularon los precios de {actualizados} productos." + (f" {len(errores)} errores." if errores else ""),
    })


@login_required
@solo_gerencia
def borrar_todos_productos(request):
    try:
        Producto.objects.all().delete()
        messages.success(
            request, 'Todos los productos se han borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se han podido borrar todos los productos. Error({e})')
    return redirect('/productos', messages)

# -------------------------CATEGORIAS----------------------------------


@login_required
@solo_gerencia
def categorias(request):
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    categorias = Categoria.objects.all()

    data = {
        'usuario': usuario_nombre,
        'autorizado': autorizado,
        'img': img,
        'categorias': categorias,
    }

    return render(request, 'productos/categorias.html', data)


@login_required
def obtener_categoria(request, categoria_id):
    try:
        categoria = Categoria.objects.get(id=categoria_id)
        return JsonResponse({'id': categoria.id, 'nombre': categoria.nombre})
    except Categoria.DoesNotExist:
        return JsonResponse({'error': 'Categoría no encontrada'}, status=404)


@login_required
@solo_gerencia
def guardar_categoria(request):
    if request.method == 'POST':
        categoria_id = request.POST.get('id')
        nombre = request.POST.get('nombre')

        if categoria_id:  # Si hay un ID, estamos en modo edición
            try:
                categoria = Categoria.objects.get(id=categoria_id)
                categoria.nombre = nombre
                categoria.save()
                messages.success(
                    request, f'Categoría "{nombre}" actualizada con éxito.')
            except Categoria.DoesNotExist:
                messages.error(request, 'La categoría no existe.')
        else:  # No hay ID, creamos una nueva categoría
            try:
                Categoria.objects.create(nombre=nombre)
                messages.success(
                    request, f'Nueva categoría "{nombre}" creada con éxito.')
            except Exception as e:
                messages.error(
                    request, f'Error al crear la categoría: {str(e)}')

        return redirect('categorias')  # Redirigir a la vista de categorías

    return redirect('categorias')  # Si no es POST, redirigir


@login_required
@solo_gerencia
def borrar_categoria(request, categoria_id):
    try:
        cat = Categoria.objects.get(id=categoria_id)
        cat.delete()
        messages.success(request, 'La categoria se ha borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se ha podido borrar la categoria. Error({e})')
    return redirect('/productos/categorias', messages)


@login_required
def listar_categorias(request):
    categorias = list(Categoria.objects.values_list('nombre', flat=True))
    return JsonResponse({'categorias': categorias})

# -------------------------INSUMOS----------------------------------


@login_required
def insumos(request):
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    insumos = Insumo.objects.select_related('proveedor')
    if es_gestion(request.user):
        autorizado = True
        # es_gerencia = request.user.is_superuser or request.user.groups.filter(
        #    name='Gerencia').exists()
    data = {
        'usuario': usuario_nombre,
        'img': img,
        'insumos': insumos,
        'proveedores': Proveedor.objects.all(),
        'insumos_en_falta': FaltanteInsumo.objects.filter(
            resuelto=False).values('insumo').distinct().count(),
        'autorizado': autorizado,
        # 'es_gerencia': es_gerencia
    }
    return render(request, 'productos/insumos.html', data)


@login_required
def resolver_tier_producto(request):
    """Dado un producto_id y una cantidad de hojas, encuentra el tier correcto de su familia."""
    import re
    producto_id = request.POST.get('producto_id')
    try:
        cantidad = int(float(request.POST.get('cantidad', 0)))
    except (ValueError, TypeError):
        cantidad = 0

    producto = get_object_or_404(Producto, id=producto_id)

    match = _RANGO_RE.match(producto.nombre)

    if not match:
        return JsonResponse({'producto_id': producto.id, 'nombre': producto.nombre, 'tier_encontrado': False})

    base_nombre = match.group(1).strip()

    candidatos = Producto.objects.filter(
        nombre__startswith=base_nombre,
        categoria=producto.categoria,
        activo=True
    )

    for prod in candidatos:
        m = _RANGO_RE.match(prod.nombre)
        if m:
            rango_min = int(m.group(2))
            rango_max_str = m.group(3)
            rango_max = float('inf') if rango_max_str == 'INF' else int(rango_max_str)
            if rango_min <= cantidad <= rango_max:
                return JsonResponse({
                    'producto_id': prod.id,
                    'nombre': prod.nombre,
                    'tier_encontrado': True,
                    'rango_display': f"{rango_min}-{rango_max_str}",
                })

    return JsonResponse({'producto_id': producto.id, 'nombre': producto.nombre, 'tier_encontrado': False})


def _recalcular_precios_productos_con_insumo(insumo):
    """Recalcula el precio de todos los productos no-tercerizados que usan este insumo.

    Cascada: ``Insumo → Producto → Producto estándar``. Los estándares quedan
    FUERA del primer eslabón a propósito: su precio no es la suma de sus
    insumos sino ``cantidad_base × precio del base × factor del base``, y
    recalcularlo desde los componentes le borraría el markup. Se actualizan
    después, desde su producto base ya recalculado.
    """
    componentes = ComponenteProducto.objects.filter(insumo=insumo).select_related(
        'producto', 'producto__categoria')
    productos_afectados = set(
        comp.producto for comp in componentes
        if not comp.producto.tercerizado and not estandares.es_estandar(comp.producto))
    for producto in productos_afectados:
        precio_calculado = sum(
            float(comp.insumo.precio / comp.insumo.factor_conversion) * comp.cantidad
            for comp in ComponenteProducto.objects.filter(producto=producto).select_related('insumo')
        )
        producto.precio = round(precio_calculado, 2)
        producto.save()
    estandares.recalcular_estandares(bases=productos_afectados)


@login_required
def guardar_insumo(request):
    if request.method == "POST":
        data = request.POST
        id_insumo = data.get("id_insumo")

        if id_insumo and id_insumo != "0":
            insumo = get_object_or_404(Insumo, id=id_insumo)
            mensaje = "Insumo actualizado exitosamente."
        else:
            insumo = Insumo()
            mensaje = "Nuevo insumo creado exitosamente."

        nombre = (data.get("nombre") or "").strip()
        if not nombre:
            return JsonResponse({"ok": False, "mensaje": "El insumo debe tener un nombre."})

        # Protección contra duplicados: no permitir otro insumo con el mismo nombre
        # ignorando mayúsculas/espacios (excluyéndose a sí mismo en edición).
        duplicado = Insumo.objects.filter(nombre__iexact=nombre)
        if insumo.pk:
            duplicado = duplicado.exclude(pk=insumo.pk)
        if duplicado.exists():
            return JsonResponse({
                "ok": False,
                "mensaje": f"Ya existe un insumo llamado '{duplicado.first().nombre}'. "
                           f"Usá ese o elegí un nombre distinto.",
            })

        insumo.nombre = nombre
        insumo.unidad_medida = data.get("unidad_medida")
        insumo.unidad_composicion = data.get("unidad_composicion")
        insumo.factor_conversion = data.get("factor_conversion") or 1
        insumo.precio = parse_ar(data.get("precio_unitario")) or 0
        insumo.activo = data.get("activo") == "on"
        proveedor_id = data.get("proveedor")
        insumo.proveedor = Proveedor.objects.filter(
            pk=proveedor_id).first() if proveedor_id else None

        # El usuario ingresa el "stock real": las unidades de uso que efectivamente
        # cuenta (ej: hojas). El stock interno (en unidad de compra) se deriva
        # dividiendo por el factor de conversión.
        stock_real_ingresado = float(data.get("stock_real") or 0)
        factor = float(insumo.factor_conversion or 1) or 1

        if id_insumo and id_insumo != "0":
            mensaje_reposicion = reemplazar_stock(
                insumo, stock_real_ingresado, request.user)
            _recalcular_precios_productos_con_insumo(insumo)
            return JsonResponse({"ok": True, "mensaje": mensaje, "info_reposicion": mensaje_reposicion})

        insumo.stock = stock_real_ingresado / factor
        insumo.save()
        return JsonResponse({"ok": True, "mensaje": mensaje})


@login_required
def info_insumo(request, insumo_id):
    print("insumo_id", insumo_id)
    try:
        insumo = get_object_or_404(Insumo, id=insumo_id)
        print("insumo", insumo)
        data = {
            "id": insumo.id,
            "nombre": insumo.nombre,
            "unidad_medida": insumo.unidad_medida,
            "unidad_composicion": insumo.unidad_composicion,
            "factor_conversion": float(insumo.factor_conversion),
            "stock": float(insumo.stock or 0),
            # El stock real (unidades de uso, ej: hojas) se cuenta por unidades
            # enteras. Redondeamos para no arrastrar decimales espurios que
            # provienen de convertir el stock interno (unidad de compra).
            "stock_real": round(insumo.stock_real() or 0),
            "precio_unitario": float(insumo.precio or 0),
            "ultima_modificacion": insumo.ultima_modificacion.isoformat() if insumo.ultima_modificacion else None,
            "modificado_por": insumo.modificado_por.get_full_name() if insumo.modificado_por else None,
            "activo": insumo.activo,
            "proveedor": insumo.proveedor_id,
        }

        return JsonResponse(data)

    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({"error": str(e)}, status=400)


@login_required
@solo_gerencia
def borrar_insumo(request, insumo_id):
    try:
        prod = Insumo.objects.filter(pk=insumo_id)
        nombre = prod[0].nombre
        prod.delete()
        messages.success(
            request, f'El insumo {nombre} se ha borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se ha podido borrar el insumo. Error({e})')
    return redirect('insumos')


@login_required
def importar_insumos_excel(request):
    try:
        if request.method == 'POST' and request.FILES.get('excel_file'):
            excel_file = request.FILES['excel_file']
            wb = openpyxl.load_workbook(excel_file)
            sheet = wb.active

            headers = [str(cell.value).strip().lower()
                       if cell.value else "" for cell in sheet[1]]
            total_filas = 0
            creados = 0
            actualizados = 0
            advertencias = 0
            errores = 0
            log = []

            for idx, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
                total_filas += 1

                if all(cell is None or str(cell).strip() == "" for cell in row):
                    continue

                try:
                    data = dict(zip(headers, row))

                    def val(key):
                        """Valor de la celda ya recortado, o None si está vacía/ausente."""
                        v = data.get(key)
                        if v is None:
                            return None
                        s = str(v).strip()
                        return s if s != "" else None

                    nombre = val('nombre')

                    if not nombre:
                        errores += 1
                        log.append(f"Fila {idx}: Insumo sin nombre.")
                        continue

                    # CLAVE: reusar el insumo existente (match case-insensitive) para
                    # NO romper el vínculo con los productos. get_or_create por nombre
                    # exacto creaba duplicados ante diferencias de mayúsculas/acentos,
                    # dejando al producto apuntando al insumo viejo. Si hay duplicados
                    # previos, se toma el más antiguo (el más probablemente vinculado).
                    insumo = Insumo.objects.filter(
                        nombre__iexact=nombre).order_by('id').first()
                    creado = insumo is None
                    if creado:
                        insumo = Insumo(nombre=nombre)
                    elif insumo.nombre != nombre:
                        # Falso positivo posible: el match fue por coincidencia
                        # ignorando mayúsculas/espacios, no por nombre idéntico.
                        # Se avisa para que el usuario verifique que es el mismo
                        # insumo y no uno nuevo que quedó absorbido por error.
                        advertencias += 1
                        log.append(
                            f"Fila {idx}: ADVERTENCIA — '{nombre}' se aplicó sobre el "
                            f"insumo existente '{insumo.nombre}' (id {insumo.id}) por "
                            f"coincidencia ignorando mayúsculas/espacios. Si NO es el "
                            f"mismo insumo, corregí el nombre en la planilla y reimportá.")

                    # Valores previos para detectar si cambia el costo del insumo
                    # (precio o factor), lo que obliga a recalcular productos.
                    precio_anterior = float(insumo.precio or 0)
                    factor_anterior = float(insumo.factor_conversion or 1)

                    # Solo se sobrescriben los campos presentes en la planilla, para que
                    # una actualización masiva de stock no borre unidad/factor/precio.
                    if val('unidad_medida') is not None:
                        insumo.unidad_medida = val('unidad_medida')
                    if val('unidad_composicion') is not None:
                        insumo.unidad_composicion = val('unidad_composicion')
                    if val('factor_conversion') is not None:
                        insumo.factor_conversion = int(
                            float(val('factor_conversion'))) or 1
                    if val('precio') is not None:
                        insumo.precio = float(val('precio'))

                    # Stock: se prioriza 'stock_real' (unidades de uso que se cuentan,
                    # ej: hojas) y la app deriva el stock en unidad de compra. Se
                    # mantiene compatibilidad con planillas viejas que traían 'stock'
                    # (ya expresado en unidad de compra).
                    factor = float(insumo.factor_conversion or 1) or 1
                    nuevo_stock_real = None
                    if val('stock_real') is not None:
                        nuevo_stock_real = float(val('stock_real'))
                    elif val('stock') is not None:
                        nuevo_stock_real = float(val('stock')) * factor

                    # Proveedor por nombre (sin distinguir mayúsculas); si no
                    # existe se crea con solo el nombre.
                    if val('proveedor') is not None:
                        proveedor = Proveedor.objects.filter(
                            nombre__iexact=val('proveedor')).first()
                        if proveedor is None:
                            proveedor = Proveedor.objects.create(
                                nombre=val('proveedor'))
                            log.append(
                                f"Fila {idx}: se creó el proveedor '{proveedor.nombre}' "
                                f"(completá sus datos de contacto en Proveedores).")
                        insumo.proveedor = proveedor

                    if creado or nuevo_stock_real is None:
                        if nuevo_stock_real is not None:
                            insumo.stock = nuevo_stock_real / factor
                        insumo.save()
                    else:
                        # Igual que la edición manual: el stock contado compensa
                        # primero los faltantes abiertos de los pedidos.
                        reemplazar_stock(insumo, nuevo_stock_real, request.user)

                    # Si cambió el costo unitario (precio o factor), recalcular el
                    # precio de los productos no tercerizados que usan este insumo.
                    if not creado and (
                        float(insumo.precio or 0) != precio_anterior
                        or float(insumo.factor_conversion or 1) != factor_anterior
                    ):
                        _recalcular_precios_productos_con_insumo(insumo)

                    if creado:
                        creados += 1
                    else:
                        actualizados += 1

                except Exception as e:
                    errores += 1
                    log.append(f"Fila {idx}: Error inesperado ({e})")

            resumen = (
                f"Carga completada: {creados} nuevos, {actualizados} actualizados, "
                f"{advertencias} advertencias, {errores} errores."
            )
            if log:
                return JsonResponse({
                    "ok": True,
                    "mensaje": resumen + " Revisá el archivo descargado.",
                    "tiene_errores": True,
                    "log_contenido": "\n".join(log),
                    "log_nombre": "log_insumos.txt",
                })
            else:
                return JsonResponse({
                    "ok": True,
                    "mensaje": resumen + " Sin observaciones.",
                    "tiene_errores": False,
                })

        return JsonResponse({"ok": False, "mensaje": "No se recibió un archivo válido."})
    except Exception as e:
        return JsonResponse({"ok": False, "mensaje": f"Error inesperado: {str(e)}"})


@login_required
def exportar_insumos_excel(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Insumos"

    # 'stock_real' = unidades de uso que se cuentan (ej: hojas). Al reimportar,
    # la app deriva el stock en unidad de compra dividiendo por el factor.
    columnas = ["nombre", "unidad_medida", "unidad_composicion",
                "factor_conversion", "stock_real", "precio", "proveedor"]
    ws.append(columnas)

    for insumo in Insumo.objects.select_related('proveedor'):
        ws.append([
            insumo.nombre,
            insumo.unidad_medida,
            insumo.unidad_composicion,
            insumo.factor_conversion,
            insumo.stock_real(),
            insumo.precio,
            insumo.proveedor.nombre if insumo.proveedor else "",
        ])

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="insumos_exportados.xlsx"'
    wb.save(response)

    return response


@login_required
@solo_gerencia
def borrar_todos_insumos(request):
    try:
        Insumo.objects.all().delete()
        messages.success(
            request, 'Todos los productos se han borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se han podido borrar todos los productos. Error({e})')
    return redirect('insumos')


# -------------------------PROVEEDORES----------------------------------


@login_required
@solo_gerencia
def proveedores(request):
    data = {
        'usuario': request.session.get('usuario_nombre'),
        'autorizado': request.session.get('autorizado'),
        'img': request.session.get('img'),
        'proveedores': Proveedor.objects.annotate(cantidad_insumos=Count('insumos')),
    }
    return render(request, 'productos/proveedores.html', data)


@login_required
def obtener_proveedor(request, proveedor_id):
    proveedor = Proveedor.objects.filter(pk=proveedor_id).first()
    if proveedor is None:
        return JsonResponse({'error': 'Proveedor no encontrado'}, status=404)
    return JsonResponse({
        'id': proveedor.id,
        'nombre': proveedor.nombre,
        'telefono': proveedor.telefono,
        'telefono_whatsapp': proveedor.telefono_whatsapp,
        'email': proveedor.email,
        'web': proveedor.web,
        'cantidad_insumos': proveedor.insumos.count(),
    })


@login_required
@solo_gerencia
def guardar_proveedor(request):
    if request.method != 'POST':
        return redirect('proveedores')

    proveedor_id = request.POST.get('id')
    nombre = (request.POST.get('nombre') or '').strip()
    if not nombre:
        messages.error(request, 'El proveedor debe tener un nombre.')
        return redirect('proveedores')

    duplicado = Proveedor.objects.filter(nombre__iexact=nombre)
    if proveedor_id:
        duplicado = duplicado.exclude(pk=proveedor_id)
    if duplicado.exists():
        messages.error(
            request, f'Ya existe un proveedor llamado "{duplicado.first().nombre}".')
        return redirect('proveedores')

    if proveedor_id:
        proveedor = Proveedor.objects.filter(pk=proveedor_id).first()
        if proveedor is None:
            messages.error(request, 'El proveedor no existe.')
            return redirect('proveedores')
    else:
        proveedor = Proveedor()

    proveedor.nombre = nombre
    proveedor.telefono = (request.POST.get('telefono') or '').strip()
    proveedor.telefono_whatsapp = request.POST.get('telefono_whatsapp') == 'on'
    proveedor.email = (request.POST.get('email') or '').strip()
    proveedor.web = (request.POST.get('web') or '').strip()
    proveedor.save()

    accion = 'actualizado' if proveedor_id else 'creado'
    messages.success(request, f'Proveedor "{nombre}" {accion} con éxito.')
    return redirect('proveedores')


@login_required
@solo_gerencia
def borrar_proveedor(request, proveedor_id):
    try:
        proveedor = Proveedor.objects.get(pk=proveedor_id)
        nombre = proveedor.nombre
        proveedor.delete()
        messages.success(
            request, f'El proveedor {nombre} se ha borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se ha podido borrar el proveedor. Error({e})')
    return redirect('proveedores')


# -------------------------FALTANTES----------------------------------


def _proveedor_dict(proveedor):
    if proveedor is None:
        return None
    return {
        'id': proveedor.id,
        'nombre': proveedor.nombre,
        'telefono': proveedor.telefono,
        'whatsapp': proveedor.whatsapp_numero,
        'email': proveedor.email,
        'web': proveedor.web_url,
    }


def _datos_faltantes():
    """
    Faltantes abiertos agrupados por insumo. Dentro de cada insumo, los pedidos
    vienen en orden de prioridad (el mismo con que se cubren al ingresar
    material), con la cantidad que le falta a cada uno en unidad de uso.
    """
    faltantes = ordenar_por_prioridad(
        FaltanteInsumo.objects.filter(resuelto=False).select_related(
            'insumo', 'insumo__proveedor', 'pedido', 'pedido__cliente'))

    insumos = {}
    for f in faltantes:
        ins = f.insumo
        fila = insumos.get(ins.id)
        if fila is None:
            fila = insumos[ins.id] = {
                'id': ins.id,
                'nombre': ins.nombre,
                'unidad_uso': ins.unidad_composicion,
                'unidad_compra': ins.unidad_medida,
                'factor': float(ins.factor_conversion or 1) or 1,
                'precio': float(ins.precio or 0),
                'stock_real': ins.stock_real(),
                'proveedor': _proveedor_dict(ins.proveedor),
                'faltante': 0,
                'pedidos': {},
            }
        fila['faltante'] += f.cantidad_faltante

        pedido = f.pedido
        clave = pedido.numero if pedido else 'sin-pedido'
        entrada = fila['pedidos'].get(clave)
        if entrada is None:
            entrada = fila['pedidos'][clave] = {
                'numero': pedido.numero if pedido else None,
                'cliente': (pedido.cliente.nombre if pedido and pedido.cliente else ''),
                'fecha_entrega': (pedido.fecha_entrega.strftime('%d/%m/%Y')
                                  if pedido and pedido.fecha_entrega else ''),
                'estado': pedido.estado if pedido else '',
                'cantidad': 0,
            }
        entrada['cantidad'] += f.cantidad_faltante

    resultado = []
    for fila in insumos.values():
        fila['pedidos'] = list(fila['pedidos'].values())
        resultado.append(fila)
    resultado.sort(key=lambda x: x['nombre'].lower())
    return resultado


@login_required
def faltantes(request):
    data = {
        'usuario': request.session.get('usuario_nombre'),
        'autorizado': request.session.get('autorizado'),
        'img': request.session.get('img'),
        'faltantes': _datos_faltantes(),
        'hoy': timezone.localdate().strftime('%d/%m/%Y'),
    }
    return render(request, 'productos/faltantes.html', data)


def _items_compra(request, raw=None):
    """[(insumo, unidades_de_compra)] desde {'items': [{id, unidades}]} (JSON o form)."""
    if raw is None:
        if request.POST.get('items'):
            raw = json.loads(request.POST['items'])
        else:
            raw = json.loads(request.body or '{}').get('items', [])
    items = []
    for item in raw:
        unidades = float(parse_ar(item.get('unidades')))
        insumo = Insumo.objects.filter(pk=item.get('id')).select_related(
            'proveedor').first()
        if insumo is not None and unidades > 0:
            items.append((insumo, unidades))
    return items


def _cantidad_legible(valor):
    """1.0 -> '1'; 2.5 -> '2,5' (formato AR, sin decimales de más)."""
    texto = format_ar(valor)
    return texto[:-3] if texto.endswith(',00') else texto.rstrip('0')


@login_required
def registrar_compra(request):
    """Ingresa la compra: cubre faltantes por prioridad y el resto va a stock."""
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'mensaje': 'Método no permitido'}, status=405)
    try:
        cuerpo = json.loads(request.body or '{}')
        items = _items_compra(request, cuerpo.get('items', []))
        # Prioridades elegidas a mano en la vista de faltantes (números de pedido).
        priorizados = [int(n) for n in cuerpo.get('priorizados', [])]
        postergados = [int(n) for n in cuerpo.get('postergados', [])]
        if not items:
            return JsonResponse({'ok': False, 'mensaje': 'No se indicó ninguna cantidad a ingresar.'})

        partes = []
        pedidos_cubiertos = set()
        with transaction.atomic():
            for insumo, unidades in items:
                factor = float(insumo.factor_conversion or 1) or 1
                resultado = aplicar_ingreso(
                    insumo, unidades * factor, request.user,
                    priorizados=priorizados, postergados=postergados)
                pedidos_cubiertos.update(
                    p for p in resultado['pedidos_cubiertos'] if p)
                partes.append(
                    f"{_cantidad_legible(unidades)} {insumo.unidad_medida} de {insumo.nombre}")

        mensaje = 'Compra registrada: ' + '; '.join(partes) + '.'
        # Pedidos que ya no tienen ningún faltante abierto (en ningún insumo).
        destrabados = sorted(n for n in pedidos_cubiertos if not FaltanteInsumo.objects.filter(
            pedido_id=n, resuelto=False).exists())
        if destrabados:
            mensaje += (' Pedidos con todos sus insumos cubiertos: '
                        + ', '.join(str(n) for n in destrabados) + '.')
        # La vista recarga la página: el mensaje se muestra como los demás.
        messages.success(request, mensaje)
        return JsonResponse({'ok': True, 'mensaje': mensaje})
    except Exception as e:
        return JsonResponse({'ok': False, 'mensaje': f'No se pudo registrar la compra ({e}).'})


@login_required
def lista_compra_excel(request):
    """Excel de la lista de compra: una hoja con todo y, si hay varios
    proveedores, una hoja más por cada uno."""
    if request.method != 'POST':
        return redirect('faltantes')
    items = _items_compra(request)
    items.sort(key=lambda x: (
        x[0].proveedor.nombre.lower() if x[0].proveedor else '~',
        x[0].nombre.lower()))

    negrita = openpyxl.styles.Font(bold=True)

    def llenar_hoja(ws, filas):
        ws.append(['Proveedor', 'Insumo', 'Cantidad', 'Unidad',
                   'Precio unitario', 'Subtotal'])
        for c in ws[1]:
            c.font = negrita
        total = 0
        for insumo, unidades in filas:
            precio = float(insumo.precio or 0)
            total += precio * unidades
            ws.append([
                insumo.proveedor.nombre if insumo.proveedor else 'Sin proveedor',
                insumo.nombre, unidades, insumo.unidad_medida,
                precio, precio * unidades,
            ])
        ws.append(['', '', '', '', 'Total estimado', total])
        ws.cell(row=ws.max_row, column=5).font = negrita
        ws.cell(row=ws.max_row, column=6).font = negrita
        for fila in ws.iter_rows(min_row=2, min_col=5, max_col=6):
            for c in fila:
                c.number_format = '"$" #,##0.00'
        for letra, ancho in zip('ABCDEF', (24, 40, 10, 14, 16, 16)):
            ws.column_dimensions[letra].width = ancho

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Lista de compra'
    llenar_hoja(ws, items)

    por_proveedor = defaultdict(list)
    for insumo, unidades in items:
        nombre = insumo.proveedor.nombre if insumo.proveedor else 'Sin proveedor'
        por_proveedor[nombre].append((insumo, unidades))
    if len(por_proveedor) > 1:
        for nombre, filas in por_proveedor.items():
            # Excel limita el nombre de hoja a 31 caracteres y prohíbe algunos símbolos.
            titulo = re.sub(r'[\\/*?:\[\]]', '', nombre)[:31] or 'Proveedor'
            llenar_hoja(wb.create_sheet(titulo), filas)

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    fecha = timezone.localdate().strftime('%Y-%m-%d')
    response["Content-Disposition"] = f'attachment; filename="lista_compra_{fecha}.xlsx"'
    wb.save(response)
    return response


# -------------------------PRODUCTOS ESTÁNDAR----------------------------------
# Recetas de cotización guardadas. La lógica vive en productos/estandares.py;
# acá sólo están las vistas. Ver PLAN_v3.10.md, lote E.


@login_required
def estandares_lista(request):
    """Lista de productos estándar, con sus avisos y los dos botones
    ('Cotizar' y 'Usar como base')."""
    items = []
    factor = costos.factor_correccion_tiempos()
    qs = estandares.estandares().select_related('producto_base').order_by('nombre')
    for est in qs:
        receta = est.receta_cotizacion or {}
        items.append({
            'obj': est,
            'avisos': estandares.avisos(est),
            # Lo que el cotizador va a sugerir para un pack: setup + unitario,
            # con el factor de corrección aplicado (igual que al cotizar).
            'tiempo_pack': costos.tiempo_estimado(
                est.tiempo_setup, est.tiempo_unitario, 1, factor),
            'producto_final': receta.get('producto_final') or '',
            'piezas': receta.get('cantidad_piezas'),
            'medida': (f"{_num(receta.get('ancho_elemento'))} × "
                       f"{_num(receta.get('alto_elemento'))} cm"
                       if receta.get('ancho_elemento') else ''),
            'base_nombre': (est.producto_base.nombre if est.producto_base
                            else (receta.get('base') or {}).get('nombre', '—')),
        })
    data = {
        'usuario': request.session.get('usuario_nombre'),
        'img': request.session.get('img'),
        'autorizado': request.session.get('autorizado'),
        'estandares': items,
    }
    return render(request, 'productos/estandares.html', data)


def _num(valor):
    try:
        return f'{float(valor):g}'.replace('.', ',')
    except (TypeError, ValueError):
        return '?'


# Campos de la receta que se guardan. Lista blanca: lo que manda el navegador
# sólo sirve para precargar el formulario en "Usar como base", nunca para el
# precio (ese sale de la cotización que quedó en sesión).
_CAMPOS_RECETA_NUM = ('ancho_elemento', 'alto_elemento', 'separacion',
                      'cantidad_piezas', 'solapamiento')
_CAMPOS_RECETA_TXT = ('tipo', 'algoritmo', 'producto_final', 'info_adic')


def _limpiar_receta(cruda):
    receta = {}
    if not isinstance(cruda, dict):
        return receta
    for campo in _CAMPOS_RECETA_NUM:
        try:
            receta[campo] = float(cruda.get(campo))
        except (TypeError, ValueError):
            receta[campo] = None
    for campo in _CAMPOS_RECETA_TXT:
        valor = cruda.get(campo)
        receta[campo] = str(valor)[:255] if valor is not None else ''
    receta['empaquetado'] = bool(cruda.get('empaquetado'))
    receta['partir'] = bool(cruda.get('partir'))
    if receta.get('tipo') not in ('A', 'B', 'C', 'D'):
        receta['tipo'] = 'D'
    return receta


@login_required
@require_POST
def guardar_estandar(request):
    """Guarda como estándar la cotización que quedó en sesión.

    Abierto a cualquier usuario que pueda cotizar (mismo criterio que el
    save-back de tiempos): el que arma la receta es quien está cotizando.
    """
    datos = request.session.get('cotizacion_previa')
    if not datos:
        return JsonResponse({'ok': False, 'mensaje':
                             'No hay una cotización para guardar. Volvé a calcularla.'})
    try:
        cuerpo = json.loads(request.body or '{}')
    except (ValueError, UnicodeDecodeError):
        cuerpo = {}

    base = Producto.objects.filter(id=datos.get('producto_id')).first()
    receta = _limpiar_receta(cuerpo.get('receta'))
    if base is not None:
        # El snapshot del base lo arma el backend: sirve para avisar después si
        # cambió la medida del pliego (y para nombrarlo si el base se borra).
        receta['base'] = {'id': base.id, 'nombre': base.nombre,
                          'ancho': base.ancho, 'alto': base.alto}
    # La cantidad de material y el tiempo salen de la sesión, no del navegador.
    cantidad_base = datos.get('cantidad_producto')
    if not cantidad_base:
        cantidad_base = datos.get('resultado_grafico') or datos.get('cantidad')

    try:
        estandar = estandares.crear_estandar(
            nombre=cuerpo.get('nombre', ''),
            base=base,
            cantidad_base=cantidad_base,
            t_produccion=datos.get('tiempo_produccion'),
            factor_correccion=costos.factor_correccion_tiempos(),
            receta=receta,
        )
    except ValueError as e:
        return JsonResponse({'ok': False, 'mensaje': str(e)})
    except Exception as e:
        return JsonResponse({'ok': False, 'mensaje':
                             f'No se pudo guardar el estándar: {e}'})

    return JsonResponse({
        'ok': True,
        'id': estandar.id,
        'nombre': estandar.nombre,
        'precio': float(estandar.precio),
        'mensaje': f'Se guardó "{estandar.nombre}" como producto estándar.',
    })


@login_required
def receta_estandar(request, producto_id):
    """Datos para precargar el cotizador con la receta ("Usar como base")."""
    estandar = get_object_or_404(Producto, id=producto_id)
    receta = dict(estandar.receta_cotizacion or {})
    base = estandar.producto_base
    receta.pop('base', None)
    return JsonResponse({
        'ok': base is not None,
        'nombre': estandar.nombre,
        'receta': receta,
        'base_id': base.id if base else None,
        'categoria_id': base.categoria_id if base else None,
        'estandar_categoria_id': estandar.categoria_id,
        'mensaje': '' if base else
                   'Este estándar perdió su producto base: cargá el material a mano.',
    })


@login_required
@solo_gerencia
@require_POST
def borrar_estandar(request, producto_id):
    estandar = get_object_or_404(Producto, id=producto_id)
    if not estandares.es_estandar(estandar):
        messages.error(request, 'Ese producto no es un estándar.')
        return redirect('estandares')
    nombre = estandar.nombre
    try:
        estandar.delete()
        messages.success(request, f'Se borró el estándar "{nombre}".')
    except Exception:
        # Un estándar ya cotizado está protegido por el FK de ProductoCotizado:
        # borrarlo se llevaría puesta la historia, así que se desactiva.
        estandar.activo = False
        estandar.save(update_fields=['activo'])
        messages.warning(
            request,
            f'"{nombre}" ya se usó en cotizaciones, así que no se puede borrar: '
            f'quedó desactivado y no aparece más en el cotizador.')
    return redirect('estandares')


@login_required
@solo_gerencia
@require_POST
def alternar_estandar(request, producto_id):
    """Activa / desactiva un estándar (desactivado = no aparece al cotizar)."""
    estandar = get_object_or_404(Producto, id=producto_id)
    estandar.activo = not estandar.activo
    estandar.save(update_fields=['activo'])
    messages.success(request, f'"{estandar.nombre}" '
                     f'{"se activó" if estandar.activo else "se desactivó"}.')
    return redirect('estandares')
