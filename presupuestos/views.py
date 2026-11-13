from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
from .models import Presupuesto
from django.contrib.auth.models import User
from django.contrib import messages
from .functions import *
from clientes.functions import parsear_cliente
from presupuestos.models import DetalleSugerido
from productos.models import ProductoCotizado, Categoria, Producto
from clientes.models import Cliente
from django.http import HttpResponse, JsonResponse, Http404
from django.conf import settings
import os
from urllib.parse import unquote
from django.template.loader import render_to_string
from weasyprint import HTML
from datetime import date
from django.utils import timezone
from decimal import Decimal, InvalidOperation
import re

_RANGO_RE = re.compile(r'^(.*?)\s*\[(\d+)[-]([\d]+|INF)\]\s*$')
CENTAVO = Decimal('0.01')
import json
from core.decorators import solo_gerencia
from core.models import AliasPago, ConfiguracionPresupuesto
from core import costos
from core.utils import parse_ar, parse_decimal_flexible
from django.db.models import Max
from django.db import models

# Create your views here.
app_name = 'presupuestos'


# Página principal de la app para hacer una nueva cotización.

@login_required
def Inicio(request):
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    request.session['confirma'] = False
    request.session['editando_presup'] = False
    total = 0
    descuento = 0
    totalNeto = 0
    vendedor = request.session.get('vendedor')
    pres = Presupuesto.objects.all()

    BASE_NP = 3000001090
    ultimo = Presupuesto.objects.filter(numero__gte=BASE_NP).aggregate(
        models.Max('numero'))['numero__max']
    np = (ultimo + 1) if ultimo else BASE_NP + 1

    request.session['np_global'] = np
    Prods = ProductoCotizado.objects.filter(
        presupuesto=None).filter(vendedor=vendedor)
    for p in Prods:
        total += p.precio_bruto
        descuento += p.desc_plata
        totalNeto = total-descuento
    Cat = Categoria.objects.all()
    Sugerencias = DetalleSugerido.objects.order_by("-frecuencia")
    lista_clientes = Cliente.objects.all().order_by('-frecuencia', 'nombre')
    cliente = Cliente.objects.get(nombre="Consumidor final")
    data = {
        'usuario': usuario_nombre,
        'img': img,
        'autorizado': autorizado,
        'np': np,
        'Cat': Cat,
        'Prods': Prods,
        'total': total,
        'descuento': descuento,
        'totalNeto': totalNeto,
        'Sugerencias': Sugerencias,
        'cliente': f"{cliente.id}|{cliente.referencia}",
        'clientes': lista_clientes,
    }

    return render(request, 'presupuestos/inicio.html', data)


@login_required
def generar_grafico(request):

    tipo = request.POST.get("tipo")
    algoritmo = request.POST.get("algoritmo")

    try:
        ancho_hoja = float(request.POST.get("anchoHoja"))
        if request.POST.get("altoHoja") == "Según cálculo":
            alto_hoja = 100000
        else:
            alto_hoja = float(request.POST.get("altoHoja"))
        ancho_elemento = float(request.POST.get("anchoElemento"))
        alto_elemento = float(request.POST.get("altoElemento"))
        separacion = float(request.POST.get("separacionElementos"))
        cantidad_deseada = int(request.POST.get("cantidadElementos"))
        partir = request.POST.get("partir") == "1"
        solapamiento = parse_decimal_flexible(request.POST.get("solapamiento"))
        solapamiento = 5.0 if solapamiento is None else float(solapamiento)
    except Exception as e:
        print("❌ Error al parsear datos:", e)
        return JsonResponse({"error": "Datos inválidos"}, status=400)

    resultado = procesar_cotizacion_con_grafico(
        tipo_calculo=tipo,
        ancho_hoja=ancho_hoja,
        alto_hoja=alto_hoja,
        ancho_elemento=ancho_elemento,
        alto_elemento=alto_elemento,
        separacion=separacion,
        cantidad_deseada=cantidad_deseada,
        algoritmo=algoritmo,
        partir=partir,
        solapamiento=solapamiento,
        direccion=request.POST.get("direccion", "largo"),
    )
    if resultado.get("tipo") == "X":
        return JsonResponse(resultado, status=400)
    return JsonResponse(resultado)


@login_required
@csrf_exempt
def calcular_cotizacion_final(request):
    if request.method == "POST":
        producto_id = int(request.POST.get("producto_id"))
        cantidad = int(request.POST.get("cantidadElementos"))
        empaquetado = request.POST.get("empaquetado") == "true"
        producto_final = request.POST.get("producto_final", "").strip()
        info_adic = request.POST.get("info_adic", "").strip()
        if producto_final.strip():
            obj, created = DetalleSugerido.objects.get_or_create(
                texto=producto_final.strip())
            if not created:
                obj.frecuencia += 1
                obj.save()
        tipo_cotizacion = request.POST.get("tipoCotizacion", "D")
        cantidad_producto = 0
        # Conversión segura
        try:
            tiempo = Decimal(request.POST.get("inputTiempo", "0"))
        except InvalidOperation:
            tiempo = Decimal("0")
        try:
            descuento = Decimal(request.POST.get("descuento", "0"))
        except InvalidOperation:
            descuento = Decimal("0")
        try:
            resultado_grafico = round(Decimal(request.POST.get(
                "resultado_grafico", "0")), 3)
        except InvalidOperation:
            resultado_grafico = Decimal("1")

        # Determinar el factor según tipo
        if tipo_cotizacion == "D":
            cantidad_producto = cantidad
        else:
            cantidad_producto = resultado_grafico if resultado_grafico > 0 else cantidad

        # Consultas a la DB
        producto = Producto.objects.get(id=producto_id)

        # Auto-resolución de tier: si el producto tiene rango [N-M] y hubo un
        # resultado de packing (hojas/metros), buscar el tier correcto en la DB.
        # Esto protege contra el caso en que el frontend manda el ID del
        # representante de familia (ej. [1-5]) pero la cantidad calculada cae
        # en otro rango (ej. [6-30]).
        if tipo_cotizacion != "D" and resultado_grafico > 0:
            match = _RANGO_RE.match(producto.nombre)
            if match:
                base_nombre = match.group(1).strip()
                cantidad_hojas = int(resultado_grafico)
                candidatos = Producto.objects.filter(
                    nombre__istartswith=base_nombre,
                    categoria=producto.categoria,
                    activo=True,
                )
                for cand in candidatos:
                    m = _RANGO_RE.match(cand.nombre)
                    if m:
                        rango_min = int(m.group(2))
                        rango_max_str = m.group(3)
                        rango_max = float('inf') if rango_max_str == 'INF' else int(rango_max_str)
                        if rango_min <= cantidad_hojas <= rango_max:
                            producto = cand
                            break

        if producto.tercerizado:
            precio_producto = producto.precio_proveedor
        else:
            precio_producto = producto.precio
        margen = producto.factor

        precio_hora = Producto.objects.get(
            nombre="Mano de obra").precio_proveedor
        precio_empaquetado = Producto.objects.get(
            nombre="Empaquetado").precio_proveedor if empaquetado else 0

        # ---- Método actual (ES EL QUE SE COBRA) ----
        # DESACOPLE (Fase 2, supera D3): el método viejo NO usa el tiempo del
        # input, sino `horas_legacy` (constante de config, default 1h). Así sembrar
        # los tiempos de producción —que alimentan el método nuevo— no mueve el
        # precio cobrado. `horas_legacy` es un andamio temporal: se retira cuando se
        # pase a cobrar el precio nuevo. Ver PLAN_ESTRUCTURA_COSTOS.md.
        horas_legacy = costos.horas_legacy()
        subtotal = cantidad_producto * precio_producto * margen
        costo_produccion = horas_legacy * precio_hora
        total_bruto = subtotal + costo_produccion + precio_empaquetado
        total_con_descuento = total_bruto * \
            (1 - descuento / 100) if descuento > 0 else total_bruto

        # ---- Método nuevo (sugerido; NO se cobra en esta etapa, Fase 3) ----
        # La estructura se recupera A COSTO y se aplica un margen objetivo
        # configurable sobre el costo total (material a costo + empaquetado +
        # estructura). NO se usa producto.factor acá: factor es un markup sobre el
        # material (×10 en imprenta), y multiplicar la estructura por eso explota.
        # Ver hallazgo de la Fase 3 en PLAN_ESTRUCTURA_COSTOS.md.
        # Se asume que el precio del empaquetado es su costo (margen 1): simplificación.
        tasa_hora = costos.tasa_hora()
        margen_objetivo = costos.margen_objetivo()
        costo_insumos = cantidad_producto * precio_producto
        costo_empaquetado = Decimal(str(precio_empaquetado))
        costo_variable = costo_insumos + costo_empaquetado          # piso absoluto
        costo_total = costo_variable + tiempo * tasa_hora           # piso absorción
        precio_sugerido = costo_total * margen_objetivo

        # Guardar en sesión
        request.session["cotizacion_previa"] = {
            "producto_id": producto_id,
            "producto_final": producto_final,
            "info_adic": info_adic,
            "cantidad": cantidad,
            "resultado_grafico": float(resultado_grafico),
            # La magnitud que multiplicó al precio del material (hojas/m²/
            # metros/unidades). La usa "Guardar como estándar" para saber
            # cuánto consume un pack sin tener que deducirlo del navegador.
            "cantidad_producto": float(cantidad_producto),
            "tipo_cotizacion": tipo_cotizacion,
            "tiempo_produccion": float(tiempo),
            "empaquetado": empaquetado,
            "descuento": float(descuento),
            "total_bruto": float(total_bruto),
            "precio_total": float(total_con_descuento),
            # Snapshots del método nuevo (Fase 3)
            "costo_insumos_snap": float(costo_insumos),
            "costo_empaquetado_snap": float(costo_empaquetado),
            "margen_snap": float(margen_objetivo),  # el margen del método nuevo
            "tasa_hora_snap": float(tasa_hora),
            "precio_hora_legacy_snap": float(precio_hora),
            "precio_sugerido": float(precio_sugerido),
            "piso_absoluto": float(costo_variable),
            "piso_absorcion": float(costo_total),
            # "detalle": extra
        }

        return JsonResponse({
            "insumo": producto.nombre,
            "producto_final": producto_final,
            "info_adic": info_adic,
            "cantidad": cantidad,
            "resultado_grafico": resultado_grafico,
            "precio_total": round(total_con_descuento, 2),
            "descuento": f"{descuento}%",
            "empaquetado": f"SI" if empaquetado else "NO",
            "tiempo_produccion": float(tiempo),
            # Para "Guardar como estándar" (lote E): cuánto material consume un
            # pack y cuánto cuesta ese material con markup, que es lo único que
            # el estándar guarda como precio (ver productos/estandares.py).
            "cantidad_producto": float(cantidad_producto),
            "subtotal_material": round(subtotal, 2),
            # Comparación de métodos (informativo; el que se cobra es precio_total)
            "precio_actual_bruto": round(total_bruto, 2),
            "precio_sugerido": round(precio_sugerido, 2),
            "piso_absoluto": round(costo_variable, 2),
            "piso_absorcion": round(costo_total, 2),
            "tasa_hora": round(tasa_hora, 2),
            # "detalle": extra
        })


@login_required
@csrf_exempt
def actualizar_detalle(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            detalle = data.get("detalle", "").strip()

            if "cotizacion_previa" in request.session:
                request.session["cotizacion_previa"]["detalle"] = detalle
                request.session.modified = True

            return JsonResponse({"status": "ok", "detalle": detalle})

        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=400)

    return JsonResponse({"status": "error", "message": "Método no permitido"}, status=405)


# Vista que procesa una llamada desde el frontend para borrar todos los gráficos que se generan durante la cotización.

@login_required
@csrf_exempt
def borrar_imagen_generada(request):
    if request.method == 'POST':
        try:
            # Directorio donde están guardadas las imágenes generadas
            directorio_graficos = os.path.join(
                settings.MEDIA_ROOT, 'presupuestos/graficos')

            # Verificar si el directorio existe
            if os.path.exists(directorio_graficos):
                # Lista todos los archivos en el directorio
                archivos = os.listdir(directorio_graficos)

                # Contador para saber cuántos archivos se han eliminado
                archivos_eliminados = 0

                # Itera y elimina cada archivo
                for archivo in archivos:
                    archivo_path = os.path.join(directorio_graficos, archivo)
                    # Asegurarse de que sea un archivo y no un directorio
                    if os.path.isfile(archivo_path):
                        os.remove(archivo_path)
                        archivos_eliminados += 1

                return JsonResponse({'message': f'{archivos_eliminados} imágenes eliminadas correctamente.'})
            else:
                return JsonResponse({'message': 'El directorio de imágenes no existe.'}, status=404)

        except Exception as e:
            return JsonResponse({'message': f'Error al intentar eliminar las imágenes: {str(e)}'}, status=500)
    else:
        return JsonResponse({'message': 'Método no permitido.'}, status=405)


@login_required
def agregar_producto(request):
    editando_presup = request.session.get('editando_presup', False)
    np_global = request.session.get('np_global', 0)
    vendedor = User.objects.get(id=request.session.get('vendedor'))
    datos = request.session.get("cotizacion_previa")
    url = ''

    if not datos:
        messages.error(
            request, "No se encontraron datos para agregar el producto.")
        return redirect("/presupuestos")

    try:
        # --- Datos base ---
        insumo = Producto.objects.get(id=datos["producto_id"])
        producto_final = datos.get("producto_final", "").strip()
        descripcion = datos.get("detalle", "").strip()  # detalle extendido
        info_adic = datos.get("info_adic", "").strip()

        cantidad = datos["cantidad"]
        total_bruto = Decimal(str(datos["total_bruto"]))
        desc_porcentaje = Decimal(str(datos["descuento"]))
        desc_plata = Decimal(total_bruto * desc_porcentaje /
                             100 if desc_porcentaje > 0 else 0)

        resultado = Decimal(str(datos["precio_total"]))
        t_produccion = datos["tiempo_produccion"]
        empaquetado = datos["empaquetado"]

        def _snap(clave, default="0"):
            return Decimal(str(datos.get(clave, default)))

        # "Agregar con precio sugerido" (Fase 4): cobra el precio sugerido tal cual
        # (el precio "justo" del método nuevo), sin el descuento del método viejo.
        # No se marca precio_manual: es un precio ofrecido por el sistema, no una
        # baja/suba a mano.
        usar_sugerido = request.GET.get("usar") == "sugerido"
        if usar_sugerido:
            resultado = _snap("precio_sugerido")
            desc_plata = Decimal("0")
            desc_porcentaje = Decimal("0")

        # --- Crear instancia ---
        kwargs = {
            "insumo": insumo,
            "producto_final": producto_final,
            "descripcion": descripcion,
            "info_adic": info_adic,
            "cantidad": cantidad,
            "resultado": resultado,
            "desc_plata": desc_plata,
            "desc_porcentaje": desc_porcentaje,
            "t_produccion": t_produccion,
            "empaquetado": empaquetado,
            "vendedor": vendedor,
            # Snapshots del método nuevo (Fase 3): fotos del momento de cotizar.
            "costo_insumos_snap": _snap("costo_insumos_snap"),
            "costo_empaquetado_snap": _snap("costo_empaquetado_snap"),
            "margen_snap": _snap("margen_snap", "1"),
            "tasa_hora_snap": _snap("tasa_hora_snap"),
            "precio_hora_legacy_snap": _snap("precio_hora_legacy_snap"),
            "precio_sugerido": _snap("precio_sugerido"),
            "piso_absoluto": _snap("piso_absoluto"),
            "piso_absorcion": _snap("piso_absorcion"),
        }

        msg = ("Producto agregado con el precio sugerido."
               if usar_sugerido else "Producto agregado al presupuesto.")
        if editando_presup:
            kwargs["presupuesto"] = Presupuesto.objects.get(numero=np_global)
            ProductoCotizado.objects.create(**kwargs)
            messages.success(request, msg)
            url = f'/presupuestos/verPresupuesto/{np_global}'
        else:
            ProductoCotizado.objects.create(**kwargs)
            messages.success(request, msg)
            url = '/presupuestos/inicio'

        # Limpiar sesión
        del request.session["cotizacion_previa"]

    except Exception as e:
        messages.error(request, f"Error al agregar producto: {str(e)}")
        return redirect("/presupuestos")

    return redirect(url)


@login_required
def descartar_producto(request):
    request.session.pop("cotizacion_previa", None)
    return JsonResponse({"status": "ok"})


# Vista que muestra la tabla de presupuestos.


@login_required
def presupuestos(request):
    Pres = Presupuesto.objects.all()
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    clientes = Cliente.objects.all().order_by('-frecuencia', 'nombre')
    data = {
        'Pres': Pres,
        'usuario': usuario_nombre,
        'img': img,
        'autorizado': autorizado,
        'Clientes': clientes,
    }
    return render(request, 'presupuestos/presupuestos.html', data)


# Borra un ítem particular del presupuesto que se esta armando.


@login_required
def delete_calc_presupuesto(request, r):
    editando_presup = request.session.get('editando_presup', False)
    np_global = request.session.get('np_global', 0)
    try:
        prod = ProductoCotizado.objects.get(id=r)
        prod.delete()
        messages.success(
            request, f'El producto {prod.producto_final} se ha borrado correctamente.')
    except Exception as e:
        messages.error(
            request, f'No se ha podido borrar el producto. Error({e})')
    if editando_presup:
        return redirect(f'/presupuestos/verPresupuesto/{np_global}')
    else:
        return redirect('/presupuestos/inicio')
# Borra todos los ítems del presupuesto que se está armando./Borra los elementos de la BD que no tienen un presupuesto asociado.


@login_required
def destroy_calc_presupuesto(request):
    vendedor = request.session.get('vendedor')
    Calcs = ProductoCotizado.objects.filter(
        presupuesto=None).filter(vendedor=vendedor)
    contador = 0
    for c in Calcs:
        if c.presupuesto != 0:
            c.delete()
            contador += 1
    messages.success(
        request, f'El presupuesto se ha borrado correctamente. {contador} ítems borrados.')
    return redirect('/presupuestos/inicio')

# Vista que guarda el presupuesto en la base de datos. Si es un presupuesto que se está editando, se crea uno nuevo con los
# nuevos ítems. El presupuesto original queda sin ítems.


@login_required
def guardar_presupuesto(request):
    editando_presup = request.session.get('editando_presup', False)
    np_global = request.session.get('np_global', 0)
    confirma = request.session.get('confirma', False)
    t = 0
    d = 0
    BASE_NP = 3000001090
    ultimo = Presupuesto.objects.filter(numero__gte=BASE_NP).aggregate(
        models.Max('numero'))['numero__max']
    n_presupuesto = (ultimo + 1) if ultimo else BASE_NP + 1

    # Obtengo la instancia del cliente "Consumidor final"
    consumidor_final = Cliente.objects.get(nombre="Consumidor final")

    if editando_presup:
        # Busco el presupuesto que estoy editando con ayuda de la variable global
        pre_v = Presupuesto.objects.get(numero=np_global)
        cliente = pre_v.cliente if pre_v.cliente else consumidor_final
        # Creo un nuevo presupuesto con el mismo cliente que el anterior, o con "Consumidor final"
        try:
            pre_n = Presupuesto.objects.create(
                numero=n_presupuesto,
                cliente=cliente
            )
            Prods = ProductoCotizado.objects.filter(presupuesto=np_global)
            for p in Prods:
                p.presupuesto = pre_n
                t += p.resultado
                d += p.desc_plata
                p.save()
            pre_n.total = t
            pre_n.desc_plata = d
            pre_n.save()
            messages.success(
                request, f'Se ha creado y guardado el presupuesto {n_presupuesto} correctamente con el cliente {cliente}].')
        except Exception as e:
            messages.error(
                request, f'No se ha podido editar el presupuesto. Error({e})')
            return redirect('/presupuestos/inicio')
    else:
        client_input = request.session.get('cliente_input', '').strip()
        client_obj = parsear_cliente(client_input)

        try:
            pre = Presupuesto.objects.create(
                numero=n_presupuesto,
                cliente=client_obj
            )
            Prods = ProductoCotizado.objects.filter(
                presupuesto=None, resultado__gt=0)
            for p in Prods:
                p.presupuesto = pre
                t += p.resultado
                d += p.desc_plata
                p.save()

            pre.total = t
            pre.desc_plata = d
            pre.save()
            request.session.pop('cliente_input', None)
            messages.success(
                request, f'Se ha creado y guardado el presupuesto {n_presupuesto} correctamente.')
        except Exception as e:
            messages.error(
                request, f'No se ha podido guardar el presupuesto. Error({e})')
            return redirect('/presupuestos/inicio')
    if confirma:
        return redirect('/pedidos/v2')

    return redirect('/presupuestos')


# Vista que conduce a la vista del inicial del cotizador para agregar o modificar items en un presupuesto particular.


@login_required
def editar_presupuesto(request, np):
    autorizado = request.session.get('autorizado')
    usuario_nombre = request.session.get('usuario_nombre')
    img = request.session.get('img')
    request.session['editando_presup'] = True
    request.session['np_global'] = np
    request.session['confirma'] = False
    total = 0
    descuento = 0
    totalNeto = 0
    Cat = Categoria.objects.all()
    Prods = ProductoCotizado.objects.filter(presupuesto=np)
    for p in Prods:
        total += p.precio_bruto
        descuento += p.desc_plata
        totalNeto = total-descuento
    pres = Presupuesto.objects.get(numero=np)
    cli = pres.cliente
    cliente_str = f"{cli.id}|{cli.referencia}" if cli else ""

    data = {
        'usuario': usuario_nombre,
        'img': img,
        'autorizado': autorizado,
        'cliente': cliente_str,
        'np': np,
        'Cat': Cat,
        'Prods': Prods,
        'total': total,
        'descuento': descuento,
        'totalNeto': totalNeto
    }
    return render(request, 'presupuestos/inicio.html', data)

# Genera un pdf del presupuesto para que pueda enviarse al cliente.


@login_required
def generar_presupuesto_pdf(request, np):
    # Obtener el presupuesto junto con información relevante basado en el np

    total = 0
    descuento = 0
    total_neto = 0
    Prods = ProductoCotizado.objects.filter(presupuesto=np)
    for p in Prods:
        total += p.precio_bruto
        descuento += p.desc_plata
        total_neto = total-descuento
    pres = Presupuesto.objects.get(numero=np)
    cli = pres.cliente

    # Fecha de CREACIÓN del presupuesto (no la fecha actual): un presupuesto tiene
    # vigencia y sus precios pueden cambiar con el tiempo, así que al reenviarlo
    # debe conservar la fecha en que fue cotizado. `created` se guarda en UTC
    # (USE_TZ=True), por eso se convierte a hora local para que coincida con la
    # fecha de creación que muestra el listado.
    fecha = timezone.localtime(pres.created)

    # Seña del 50% para dar de alta el pedido (y saldo restante a la entrega).
    senia = round(total_neto / 2, 2)
    saldo = round(total_neto - senia, 2)

    # Alias de pago activo y texto del disclaimer (configurables desde Configuración).
    alias_pago = AliasPago.objects.filter(activo=True).first()
    disclaimer = ConfiguracionPresupuesto.load().disclaimer

    # Construir la URL base
    img_base = settings.IMG_BASE_PATH
    css_path = settings.CSS_PATH
    data = {
        'cliente': cli,
        'np': np,
        'dia': fecha.day,
        'mes': fecha.month,
        'anio': str(fecha.year)[2:4],
        'Prods': Prods,
        'total': total,
        'descuento': descuento,
        'total_neto': total_neto,
        'senia': senia,
        'saldo': saldo,
        'porcentaje_senia': 50,
        'alias_pago': alias_pago,
        'disclaimer': disclaimer,
        'img_base': img_base,
        'css_path': css_path
    }
    # Renderizar la plantilla HTML
    html_string = render_to_string(
        'presupuestos/descargar_presupuesto.html', data)

    # Generar el PDF
    html = HTML(string=html_string)
    pdf = html.write_pdf()

    # Crear la respuesta HTTP con el tipo de contenido 'application/pdf'
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Presupuesto_{np}.pdf"'

    return response


@require_POST
def cambiar_cliente(request):
    presupuesto_numero = request.POST.get('numero')
    nuevo_cliente_input = request.POST.get('cliente', '').strip()

    presupuesto = get_object_or_404(Presupuesto, numero=presupuesto_numero)

    # Nuevo sistema basado en ID
    client_obj = parsear_cliente(nuevo_cliente_input)

    presupuesto.cliente = client_obj
    presupuesto.save()

    return JsonResponse({
        'success': True,
        'nuevo_cliente': client_obj.referencia
    })


@login_required
def obtener_cliente(request):
    presupuesto_numero = request.GET.get('numero')

    try:
        presupuesto = Presupuesto.objects.get(numero=presupuesto_numero)
        cliente = presupuesto.cliente

        if cliente:
            return JsonResponse({
                'id': cliente.id,
                'referencia': cliente.referencia
            })
        else:
            return JsonResponse({
                'id': None,
                'referencia': ""
            })

    except Presupuesto.DoesNotExist:
        raise Http404("Presupuesto no encontrado")


@login_required
def info_prod_cotizado(request, producto_id):
    try:
        producto = ProductoCotizado.objects.get(id=producto_id)
        precio_hora = Producto.objects.get(
            nombre="Mano de obra").precio_proveedor
        precio_empaquetado = Producto.objects.get(
            nombre="Empaquetado").precio_proveedor
        data = {
            'producto_nombre': producto.insumo.nombre,
            'info_adicional': producto.info_adic,
            'precio': producto.precio_bruto,
            'resultado': producto.resultado,
            'descuento': producto.desc_porcentaje,
            'tiempo_estimado': producto.t_produccion,
            'empaquetado': producto.empaquetado,
            'precio_hora': precio_hora,
            'precio_empaquetado': precio_empaquetado,
            # Snapshots del momento de cotizar (Fase 3), para el semáforo (Fase 4).
            'cantidad': producto.cantidad,
            'precio_sugerido': producto.precio_sugerido,
            'piso_absoluto': producto.piso_absoluto,
            'piso_absorcion': producto.piso_absorcion,
            'precio_manual': producto.precio_manual,
            # El modal mueve los pisos con el empaquetado, igual que el servidor.
            'margen_snap': producto.margen_snap,
            'costo_empaquetado_snap': producto.costo_empaquetado_snap,
        }
        return JsonResponse(data)
    except ProductoCotizado.DoesNotExist:
        raise Http404("Producto no encontrado")


def bruto_producto_editado(producto, empaquetado):
    """Precio bruto de un producto cotizado después de editar el empaquetado.

    Parte del bruto vigente y le suma solo la diferencia, igual que la vista
    previa del modal. Vive en el servidor a propósito: el precio no puede
    depender de que el navegador haya calculado y enviado el número.

    El tiempo NO entra: mientras el método viejo cobre con `horas_legacy`
    (Fase 2), las horas del ítem no mueven el precio cobrado, así que editarlas
    acá tampoco debe moverlo. Por eso el modal ya no ofrece ese campo y
    `t_produccion` queda como se guardó al cotizar.

    `producto` se lee ANTES de mutarlo: `precio_bruto` y `empaquetado` son los
    valores previos a la edición.
    """
    if empaquetado == producto.empaquetado:
        return producto.precio_bruto.quantize(CENTAVO)

    delta = precio_empaquetado_vigente()
    if not empaquetado:
        delta = -delta
    return (producto.precio_bruto + delta).quantize(CENTAVO)


def precio_empaquetado_vigente():
    return Producto.objects.get(nombre="Empaquetado").precio_proveedor


def sincronizar_costos_por_empaquetado(producto, empaquetado):
    """Mueve los snapshots del método nuevo cuando se agrega o se quita el
    empaquetado al editar.

    Los snapshots son fotos del momento de cotizar y no se recalculan, pero el
    empaquetado es un componente del ítem: si se agrega o se quita, el costo
    variable cambia de verdad. Se mueve solo esa parte — la tasa horaria y el
    margen siguen siendo los del día que se cotizó — y el sugerido se rearma
    con el margen de entonces, igual que en `calcular_cotizacion_final`.

    Al quitarlo se descuenta exactamente lo que se había registrado, así que
    `costo_empaquetado_snap` vuelve a 0 y nunca queda negativo. Al agregarlo se
    usa el precio vigente, el mismo que mueve el precio cobrado.

    Un ítem cotizado antes de la Fase 3 no tiene snapshots (van todos en 0): no
    hay nada que sincronizar y hay que dejarlos así, o el semáforo empezaría a
    comparar contra pisos inventados.
    """
    if empaquetado == producto.empaquetado:
        return
    sin_snapshots = (producto.precio_sugerido <= 0
                     and producto.piso_absorcion <= 0
                     and producto.piso_absoluto <= 0)
    if sin_snapshots:
        return

    if empaquetado:
        delta = precio_empaquetado_vigente()
    else:
        delta = -producto.costo_empaquetado_snap

    producto.costo_empaquetado_snap += delta
    producto.piso_absoluto += delta
    producto.piso_absorcion += delta
    producto.precio_sugerido = (
        producto.piso_absorcion * producto.margen_snap).quantize(CENTAVO)


@login_required
def editar_producto_cotizado(request):
    editando_presup = request.session.get('editando_presup', False)
    np_global = request.session.get('np_global', 0)
    if request.method == 'POST':
        try:
            producto_id = request.POST.get('id_producto')
            producto = get_object_or_404(ProductoCotizado, id=producto_id)

            # Inputs del formulario
            info_adicional = request.POST.get('info_adicional', '').strip()
            empaquetado = request.POST.get('empaquetado') == 'on'
            precio_manual = request.POST.get('precio_manual') == 'on'
            # El precio arbitrario llega del input de texto en formato AR (y
            # puede traer "$"): parse_ar lo tolera.
            precio = parse_ar(request.POST.get('precio'))
            # El descuento llega en formato AR (coma decimal): usar el parser de
            # decimales chicos (el punto NO es separador de miles acá).
            descuento = parse_decimal_flexible(
                request.POST.get('descuento')) or Decimal('0')

            # Lógica de edición
            if precio_manual:
                producto.resultado = precio
                producto.desc_plata = 0
                producto.desc_porcentaje = 0
                # Precio fijado a mano: marca que se resignó (o sumó) margen a
                # propósito, para poder reportarlo después (Fase 4).
                producto.precio_manual = True
                # El tiempo de producción se conserva: precio y tiempo son
                # independientes (un ítem con precio manual ocupó el taller igual).
                messages.success(
                    request, f'Producto editado con precio arbitrario: ${precio:.2f}')
            else:
                # El precio se recalcula ACÁ, no se toma del formulario. Antes
                # llegaba en dos hidden que el JS solo poblaba al tocar tiempo,
                # descuento o empaquetado: editar únicamente "información
                # adicional" los mandaba vacíos y el ítem quedaba en $0, con
                # desc_plata en 0 y sin forma de recuperar el bruto.
                bruto = bruto_producto_editado(producto, empaquetado)
                producto.desc_plata = (bruto * descuento / 100).quantize(CENTAVO)
                producto.resultado = bruto - producto.desc_plata
                producto.desc_porcentaje = descuento
                # Precio calculado por la fórmula (con su descuento): no es manual.
                producto.precio_manual = False
                messages.success(
                    request,
                    f'Producto editado correctamente. Precio final: ${producto.resultado:.2f}')

            # El costo del ítem cambia con el empaquetado aunque el precio esté
            # puesto a mano: los pisos son costos, no dependen de lo que se cobre.
            sincronizar_costos_por_empaquetado(producto, empaquetado)

            # Al final: tanto `bruto_producto_editado` como la sincronización de
            # costos comparan el empaquetado nuevo contra el guardado.
            producto.info_adic = info_adicional
            producto.empaquetado = empaquetado
            producto.save()

        except Exception as e:
            messages.error(request, f'Error al editar el producto: {str(e)}')
    if editando_presup:
        return redirect(f'/presupuestos/verPresupuesto/{np_global}')
    else:
        return redirect('/presupuestos/inicio')


@login_required
def productos_por_presupuesto(request, presupuesto_numero):
    productos = ProductoCotizado.objects.filter(presupuesto=presupuesto_numero)
    data = [
        {"nombre": p.producto_final, "cantidad": p.cantidad}
        for p in productos
    ]
    return JsonResponse({"data": data})


@login_required
def set_cliente_session(request):
    cliente = request.POST.get('cliente', '').strip()
    if cliente.lower() in ["", "none", "null"]:
        cliente = ""
    request.session['cliente_input'] = cliente
    return JsonResponse({'ok': True})
