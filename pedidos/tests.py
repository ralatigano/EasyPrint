import json
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from clientes.models import Cliente
from facturacion.models import Ambiente, Comprobante
from facturacion.services import config
from pedidos import views
from pedidos.models import Pedido
from presupuestos.models import Presupuesto


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class CalendarioEntregasTests(TestCase):
    """Fase 6: vista calendario (accesoria, solo lectura) de entregas."""

    def setUp(self):
        User.objects.create_user("v", password="pw12345")
        self.client.login(username="v", password="pw12345")

    def test_muestra_pedido_en_su_dia(self):
        Pedido.objects.create(
            numero=1, descripcion="x", precio=1000, saldo=500,
            producto="10 Tarjetas", fecha_entrega=date(2026, 6, 15))
        resp = self.client.get("/pedidos/calendario?anio=2026&mes=6")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "10 Tarjetas")
        self.assertContains(resp, "Debe $ 500")

    def test_excluye_cancelados(self):
        Pedido.objects.create(
            numero=2, descripcion="x", precio=1000, producto="Cancelado SA",
            fecha_entrega=date(2026, 6, 15), bloqueado_cancelado=True)
        resp = self.client.get("/pedidos/calendario?anio=2026&mes=6")
        self.assertNotContains(resp, "Cancelado SA")

    def test_navegacion_meses(self):
        # Enero -> anterior diciembre del año previo; siguiente febrero.
        resp = self.client.get("/pedidos/calendario?anio=2026&mes=1")
        self.assertEqual(resp.context["prev_mes"], 12)
        self.assertEqual(resp.context["prev_anio"], 2025)
        self.assertEqual(resp.context["next_mes"], 2)
        self.assertEqual(resp.context["next_anio"], 2026)


class CambiarClientePedidoTests(TestCase):
    """Regresión: el modal arma "<id>|<referencia>|<pedido>|<presupuesto>" y la
    referencia de un cliente con negocio trae '|' ("Apu | Kwik-E-Mart"), lo que
    corría los campos y hacía Pedido.objects.get(numero=" Kwik-E-Mart") → 500."""

    URL = '/pedidos/cambiarClientePedido'

    def setUp(self):
        self.client.force_login(User.objects.create_user('vendedor', password='x'))
        self.anterior = Cliente.objects.create(nombre='Homero')
        self.nuevo = Cliente.objects.create(nombre='Apu', negocio='Kwik-E-Mart')
        Presupuesto.objects.create(numero=500, cliente=self.anterior)
        self.pedido = Pedido.objects.create(
            numero=100, descripcion='x', precio=1000, cliente=self.anterior,
            presupuesto=500)

    def _post(self, pedido, presupuesto):
        return self.client.post(self.URL, {
            'pedidoNumero': pedido,
            'presupuestoNumero': presupuesto,
            'nuevoCliente': f'{self.nuevo.id}|{self.nuevo.referencia}',
        })

    def test_cambia_cliente_con_referencia_que_trae_barra(self):
        resp = self._post('100', '500')
        self.assertEqual(resp.status_code, 302)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.cliente, self.nuevo)
        self.assertEqual(Presupuesto.objects.get(numero=500).cliente, self.nuevo)

    def test_numero_de_pedido_invalido_no_rompe(self):
        resp = self._post(' Kwik-E-Mart', '100')
        self.assertEqual(resp.status_code, 302)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.cliente, self.anterior)

    def test_pedido_sin_presupuesto(self):
        self.pedido.presupuesto = None
        self.pedido.save()
        resp = self._post('100', 'None')
        self.assertEqual(resp.status_code, 302)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.cliente, self.nuevo)


STATIC = override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})

OTRO_AMBIENTE = {
    Ambiente.PRODUCCION: Ambiente.HOMOLOGACION,
    Ambiente.HOMOLOGACION: Ambiente.PRODUCCION,
}


def _comprobante(pedido, estado, tipo=Comprobante.Tipo.FACTURA_C, ambiente=None):
    return Comprobante.objects.create(
        pedido=pedido,
        ambiente=ambiente or config.ambiente_actual(),
        tipo_cbte=tipo,
        punto_venta=1,
        numero=1,
        fecha_emision=date(2026, 11, 10),
        importe_total=Decimal("1000"),
        estado=estado,
    )


class MarcaFacturadoTests(TestCase):
    """La marca de facturado se anota en la queryset, no se consulta por fila.

    La tabla trae todos los pedidos: una consulta por fila serían cientos.
    """

    def setUp(self):
        self.pedido = Pedido.objects.create(
            numero=1, descripcion="x", precio=1000, producto="Tarjetas")

    def _anotado(self, numero=1):
        return views._pedidos_con_facturacion().get(numero=numero)

    def test_sin_comprobantes_no_esta_facturado(self):
        p = self._anotado()
        self.assertFalse(p.facturado)
        self.assertFalse(p.error_facturacion)

    def test_una_factura_autorizada_lo_marca(self):
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO)
        self.assertTrue(self._anotado().facturado)

    def test_un_borrador_no_lo_marca(self):
        _comprobante(self.pedido, Comprobante.Estado.BORRADOR)
        p = self._anotado()
        self.assertFalse(p.facturado)
        self.assertFalse(p.error_facturacion)

    def test_un_intento_con_error_se_distingue_de_sin_facturar(self):
        _comprobante(self.pedido, Comprobante.Estado.ERROR)
        p = self._anotado()
        self.assertFalse(p.facturado)
        self.assertTrue(p.error_facturacion)

    def test_un_comprobante_de_otro_ambiente_no_cuenta(self):
        """Una factura de homologación no es una factura real."""
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO,
                     ambiente=OTRO_AMBIENTE[config.ambiente_actual()])
        self.assertFalse(self._anotado().facturado)

    def test_una_nota_de_credito_sola_no_marca_facturado(self):
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO,
                     tipo=Comprobante.Tipo.NOTA_CREDITO_C)
        self.assertFalse(self._anotado().facturado)

    def test_facturado_le_gana_a_un_intento_fallido_previo(self):
        """Se reintentó y salió: el pedido está facturado."""
        _comprobante(self.pedido, Comprobante.Estado.ERROR)
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO)
        p = self._anotado()
        self.assertTrue(p.facturado)

    def test_no_consulta_una_vez_por_pedido(self):
        for n in range(2, 12):
            Pedido.objects.create(numero=n, descripcion="x", precio=1,
                                  producto="p")
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO)
        with self.assertNumQueries(1):
            list(views._pedidos_con_facturacion().values("numero", "facturado"))


@STATIC
class TablaPedidosTests(TestCase):
    def setUp(self):
        User.objects.create_user("v", password="pw12345")
        self.client.login(username="v", password="pw12345")
        self.pedido = Pedido.objects.create(
            numero=1, descripcion="x", precio=1000, producto="Tarjetas",
            fecha_entrega=date(2026, 6, 15))

    # Se busca el icono completo y no solo la clase: el nombre de la clase
    # tambien aparece en el bloque <style> del template, asi que buscarlo
    # suelto daria positivo siempre.
    ICONO_OK = 'fa-receipt marca-facturado'
    ICONO_ERROR = 'fa-triangle-exclamation marca-factura-error'

    def test_la_marca_aparece_cuando_hay_factura(self):
        _comprobante(self.pedido, Comprobante.Estado.AUTORIZADO)
        resp = self.client.get("/pedidos/v2")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.ICONO_OK)
        self.assertNotContains(resp, self.ICONO_ERROR)

    def test_un_intento_fallido_muestra_otra_marca(self):
        _comprobante(self.pedido, Comprobante.Estado.ERROR)
        resp = self.client.get("/pedidos/v2")
        self.assertContains(resp, self.ICONO_ERROR)
        self.assertNotContains(resp, self.ICONO_OK)

    def test_sin_factura_no_hay_marca(self):
        resp = self.client.get("/pedidos/v2")
        self.assertNotContains(resp, self.ICONO_OK)
        self.assertNotContains(resp, self.ICONO_ERROR)

    def test_la_fecha_de_entrega_va_en_iso_para_el_filtro(self):
        """El filtro de rango compara texto: la celda visible va en formato AR."""
        resp = self.client.get("/pedidos/v2")
        self.assertContains(resp, 'data-entrega="2026-06-15"')

    def test_estan_los_campos_del_rango(self):
        resp = self.client.get("/pedidos/v2")
        self.assertContains(resp, 'id="filtroDesde"')
        self.assertContains(resp, 'id="filtroHasta"')


@STATIC
class FiltroInsumoTests(TestCase):
    """Filtro "Material" de la tabla: el Producto que se elige en el cotizador."""

    @classmethod
    def setUpTestData(cls):
        from productos.models import Categoria, Producto, ProductoCotizado

        papeles = Categoria.objects.create(nombre="Papeles")
        pers = Categoria.objects.create(nombre="Personalizados")
        # Dos escalones de la misma familia, con distinta capitalización.
        cls.obra_1 = Producto.objects.create(
            nombre="Papel obra A4 BYN [1-5]", categoria=papeles)
        cls.obra_2 = Producto.objects.create(
            nombre="Papel obra A4 byn [6-30]", categoria=papeles)
        cls.ilus = Producto.objects.create(
            nombre="Ilustración 300g [1-5]", categoria=papeles)
        cls.taza = Producto.objects.create(nombre="Taza", categoria=pers)
        # En el catálogo pero en ningún pedido: no tiene que ser opción.
        Producto.objects.create(nombre="Gorra", categoria=pers)

        def cotizar(numero, *productos):
            pre = Presupuesto.objects.create(numero=numero)
            for prod in productos:
                ProductoCotizado.objects.create(insumo=prod, presupuesto=pre)

        cotizar(1, cls.obra_1, cls.taza)
        cotizar(2, cls.obra_2)
        cotizar(3, cls.ilus)
        # Presupuesto sin pedido: sus productos tampoco son opción.
        Producto.objects.create(nombre="Lona", categoria=papeles)
        cotizar(9, Producto.objects.get(nombre="Lona"))

        for n in (1, 2, 3):
            Pedido.objects.create(numero=n, presupuesto=n, precio=1,
                                  descripcion="x")
        Pedido.objects.create(numero=4, presupuesto=None, precio=1,
                              descripcion="cargado a mano")

    def setUp(self):
        User.objects.create_user("v", password="pw12345")
        self.client.login(username="v", password="pw12345")

    def clave(self, producto, familia):
        return f"{producto.categoria_id}|{familia}"

    def test_familia_saca_el_escalon(self):
        from pedidos.filtro_insumos import familia
        self.assertEqual(familia("Papel obra A4 [301-INF]"), "Papel obra A4")
        self.assertEqual(familia("Taza"), "Taza")
        # Doble espacio en el catálogo: sigue siendo la misma familia.
        self.assertEqual(familia("Matelina de  300g [6-30]"), "Matelina de 300g")

    def test_opciones_solo_lo_usado_agrupado_por_categoria(self):
        from pedidos.filtro_insumos import insumos_de_pedidos
        with self.assertNumQueries(1):
            opciones, _ = insumos_de_pedidos({1, 2, 3})
        self.assertEqual(opciones, [
            ("Papeles", [
                (self.clave(self.ilus, "ilustración 300g"), "Ilustración 300g"),
                # Los dos escalones son UNA opción, con el nombre del más viejo.
                (self.clave(self.obra_1, "papel obra a4 byn"), "Papel obra A4 BYN"),
            ]),
            ("Personalizados", [(self.clave(self.taza, "taza"), "Taza")]),
        ])

    def test_cada_presupuesto_lleva_sus_familias(self):
        from pedidos.filtro_insumos import insumos_de_pedidos
        _, por_presupuesto = insumos_de_pedidos({1, 2, 3})
        obra = self.clave(self.obra_1, "papel obra a4 byn")
        self.assertEqual(por_presupuesto[1],
                         sorted([obra, self.clave(self.taza, "taza")]))
        # Otro escalón de la misma familia da la misma clave.
        self.assertEqual(por_presupuesto[2], [obra])

    def test_la_tabla_marca_cada_fila(self):
        resp = self.client.get("/pedidos/v2")
        filas = {p.numero: json.loads(p.insumos_json)
                 for p in resp.context["Peds"]}
        self.assertEqual(filas[2], [self.clave(self.obra_1, "papel obra a4 byn")])
        # Sin presupuesto no hay productos: nunca coincide con el filtro.
        self.assertEqual(filas[4], [])
        self.assertContains(resp, 'data-insumos="[]"')

    def test_el_select_reemplaza_al_de_producto(self):
        resp = self.client.get("/pedidos/v2")
        self.assertContains(resp, 'id="filtroInsumo"')
        # Se rotula "Material" y no "Insumo": en el manual, insumo es lo que
        # se compra (el stock), no lo que se elige en el cotizador.
        self.assertContains(resp, 'for="filtroInsumo">Material</label>')
        self.assertContains(resp, '<optgroup label="Personalizados">')
        self.assertNotContains(resp, "Gorra")
        self.assertNotContains(resp, 'id="filtroProducto"')

    def test_el_filtro_producto_se_puede_reponer(self):
        from unittest import mock
        with mock.patch.object(views, "MOSTRAR_FILTRO_PRODUCTO", True):
            resp = self.client.get("/pedidos/v2")
        self.assertContains(resp, 'id="filtroProducto"')
        self.assertContains(resp, 'id="filtroInsumo"')
