"""Productos estándar (PLAN_v3.10.md, lote E).

Lo que estos tests fijan, en orden de importancia:

1. **No se cuenta dos veces la mano de obra.** Cotizar un pack tiene que dar lo
   mismo que la cotización que lo originó. Es la trampa del §5.4 del plan y la
   razón de que el estándar guarde sólo material con markup y `factor = 1`.
2. La cascada `Insumo → Producto → estándar` mantiene el precio del pack, sin
   recalcularlo desde sus componentes (eso le borraría el markup).
3. El consumo de insumos de un pack es el del material × lo que consume el
   pack, para que el circuito de faltantes siga andando.
"""

from decimal import Decimal

from django.contrib.auth.models import User, Group
from django.test import TestCase, override_settings

from core.models import ParametrosProduccion
from productos import estandares
from productos.models import (Categoria, ComponenteProducto, Insumo, Producto,
                              ProductoCotizado)


def _usuario_gerencia(username='ger_est'):
    user = User.objects.create_user(username=username, password='x')
    grupo, _ = Group.objects.get_or_create(name='Gerencia')
    user.groups.add(grupo)
    return user


class EstandarBaseTestCase(TestCase):
    """Escenario común: un papel de $20/hoja con markup ×10 y un pack de 13 hojas."""

    def setUp(self):
        self.user = _usuario_gerencia()
        self.client.force_login(self.user)

        self.cat = Categoria.objects.create(nombre='Papeles')
        self.insumo = Insumo.objects.create(
            nombre='Papel obra 300g', unidad_medida='resma',
            unidad_composicion='hoja', factor_conversion=100,
            precio=Decimal('2000'), stock=10)          # $20 por hoja
        self.base = Producto.objects.create(
            nombre='Papel obra 300g 50x70', categoria=self.cat,
            ancho=50, alto=70, precio=Decimal('20'), factor=Decimal('10'),
            tiempo_setup=Decimal('0.5'), tiempo_unitario=Decimal('0.01'))
        ComponenteProducto.objects.create(
            producto=self.base, insumo=self.insumo, cantidad=1)

        # Pseudo-productos que usa la fórmula del cotizador.
        Producto.objects.create(nombre='Mano de obra',
                                precio_proveedor=Decimal('500'))
        Producto.objects.create(nombre='Empaquetado',
                                precio_proveedor=Decimal('300'))

        p = ParametrosProduccion.load()
        p.factor_correccion_tiempos = Decimal('1')
        p.horas_legacy = Decimal('1')
        p.save()

    def _crear_estandar(self, nombre='Tarjetas ×100', cantidad_base=13,
                        t_produccion='2', receta=None):
        return estandares.crear_estandar(
            nombre=nombre, base=self.base, cantidad_base=cantidad_base,
            t_produccion=t_produccion, factor_correccion=Decimal('1'),
            receta=receta or {})


class PrecioDelPackTests(EstandarBaseTestCase):

    def test_guarda_solo_material_con_markup_y_factor_1(self):
        # 13 hojas × $20 × factor 10 = $2.600. El factor queda en 1 para que la
        # fórmula del cotizador no lo vuelva a aplicar.
        est = self._crear_estandar()
        self.assertEqual(est.precio, Decimal('2600.00'))
        self.assertEqual(est.factor, Decimal('1'))
        self.assertFalse(est.tercerizado)
        self.assertEqual(est.producto_base, self.base)
        self.assertEqual(est.categoria.nombre, estandares.CATEGORIA_ESTANDAR)

    def test_cotizar_un_pack_da_lo_mismo_que_la_cotizacion_original(self):
        """La trampa del §5.4: si el estándar guardara el precio final del pack,
        la fórmula le volvería a sumar mano de obra y empaquetado."""
        original = self.client.post('/presupuestos/calcularCotizacionFinal', {
            'producto_id': self.base.id, 'cantidadElementos': 100,
            'inputTiempo': '2', 'empaquetado': 'true', 'tipoCotizacion': 'A',
            'descuento': '0', 'resultado_grafico': '13',
        }).json()

        est = self._crear_estandar(cantidad_base=13)
        pack = self.client.post('/presupuestos/calcularCotizacionFinal', {
            'producto_id': est.id, 'cantidadElementos': 1,
            'inputTiempo': '2', 'empaquetado': 'true', 'tipoCotizacion': 'D',
            'descuento': '0',
        }).json()

        self.assertEqual(Decimal(pack['precio_total']),
                         Decimal(original['precio_total']))

    def test_dos_packs_duplican_solo_el_material(self):
        est = self._crear_estandar(cantidad_base=13)
        uno = self.client.post('/presupuestos/calcularCotizacionFinal', {
            'producto_id': est.id, 'cantidadElementos': 1, 'inputTiempo': '2',
            'empaquetado': 'false', 'tipoCotizacion': 'D', 'descuento': '0',
        }).json()
        dos = self.client.post('/presupuestos/calcularCotizacionFinal', {
            'producto_id': est.id, 'cantidadElementos': 2, 'inputTiempo': '2',
            'empaquetado': 'false', 'tipoCotizacion': 'D', 'descuento': '0',
        }).json()
        # material ×2, mano de obra (horas_legacy × $500) una sola vez
        self.assertEqual(Decimal(dos['precio_total']) - Decimal(uno['precio_total']),
                         Decimal('2600.00'))

    def test_un_estandar_de_un_estandar_se_rechaza(self):
        est = self._crear_estandar()
        with self.assertRaises(ValueError):
            estandares.crear_estandar(
                nombre='Otro', base=est, cantidad_base=1, t_produccion='1',
                factor_correccion=Decimal('1'))

    def test_nombre_repetido_se_rechaza(self):
        self._crear_estandar(nombre='Tarjetas ×100')
        with self.assertRaises(ValueError):
            self._crear_estandar(nombre='tarjetas ×100')

    def test_sin_cantidad_de_material_se_rechaza(self):
        with self.assertRaises(ValueError):
            self._crear_estandar(cantidad_base=0)


class ComponentesDelPackTests(EstandarBaseTestCase):

    def test_el_pack_consume_los_insumos_del_base_por_la_cantidad(self):
        est = self._crear_estandar(cantidad_base=13)
        comp = ComponenteProducto.objects.get(producto=est)
        self.assertEqual(comp.insumo, self.insumo)
        self.assertAlmostEqual(comp.cantidad, 13)

    def test_descontar_stock_usa_el_consumo_del_pack(self):
        from productos.stock import descontar_producto
        est = self._crear_estandar(cantidad_base=13)
        # 10 resmas × 100 = 1000 hojas; 2 packs = 26 hojas.
        descontar_producto(est, 2)
        self.insumo.refresh_from_db()
        self.assertAlmostEqual(self.insumo.stock_real(), 1000 - 26, places=4)


class TiemposDelPackTests(EstandarBaseTestCase):

    def test_hereda_el_setup_y_el_resto_queda_por_pack(self):
        est = self._crear_estandar(t_produccion='2')
        self.assertEqual(est.tiempo_setup, Decimal('0.5'))
        # 2 h de la cotización − 0,5 h de setup = 1,5 h por pack
        self.assertEqual(est.tiempo_unitario, Decimal('1.5000'))

    def test_cotizar_un_pack_reproduce_el_tiempo_original(self):
        est = self._crear_estandar(t_produccion='2')
        resp = self.client.get(f'/productos/obtenerTiempos/{est.id}?cantidad=1')
        self.assertAlmostEqual(resp.json()['tiempo_estimado'], 2.0, places=2)

    def test_tres_packs_no_triplican_el_setup(self):
        est = self._crear_estandar(t_produccion='2')
        resp = self.client.get(f'/productos/obtenerTiempos/{est.id}?cantidad=3')
        # 0,5 + 1,5×3 = 5 h (y no 2×3 = 6)
        self.assertAlmostEqual(resp.json()['tiempo_estimado'], 5.0, places=2)

    def test_el_tiempo_nunca_queda_negativo(self):
        est = self._crear_estandar(nombre='Rapidito', t_produccion='0.1')
        self.assertEqual(est.tiempo_unitario, Decimal('0'))


class CascadaDePreciosTests(EstandarBaseTestCase):

    def test_subir_el_insumo_actualiza_el_pack(self):
        est = self._crear_estandar(cantidad_base=13)
        self.client.post('/productos/guardarInsumo/', {
            'id_insumo': self.insumo.id, 'nombre': self.insumo.nombre,
            'unidad_medida': 'resma', 'unidad_composicion': 'hoja',
            'factor_conversion': 100, 'precio_unitario': '4000',
            'stock': '10', 'activo': 'on',
        })
        self.base.refresh_from_db()
        est.refresh_from_db()
        self.assertEqual(self.base.precio, Decimal('40'))      # $40 por hoja
        # 13 × 40 × 10 = 5.200: el markup del base sigue aplicado.
        self.assertEqual(est.precio, Decimal('5200.00'))

    def test_el_pack_no_se_recalcula_desde_sus_componentes(self):
        """El bug que esto evita: tratar al estándar como un producto más deja
        su precio en 13 × $20 = $260, sin el markup ×10."""
        est = self._crear_estandar(cantidad_base=13)
        self.client.post('/productos/recalcularPrecios')
        est.refresh_from_db()
        self.assertEqual(est.precio, Decimal('2600.00'))

    def test_editar_el_producto_base_arrastra_al_pack(self):
        est = self._crear_estandar(cantidad_base=13)
        self.client.post('/productos/guardarProducto', {
            'id_producto': self.base.id,
            'productoNombre': self.base.nombre,
            'productoCategoria': self.cat.id,
            'productoAncho': 50, 'productoAlto': 70,
            'productoPrecio': 0, 'productoMargen': '20',
            'insumo_0_id': self.insumo.id, 'insumo_0_cantidad': 1,
        })
        est.refresh_from_db()
        # El precio del base sigue saliendo de los insumos ($20) pero el markup
        # pasó a ×20: 13 × 20 × 20 = 5.200.
        self.assertEqual(est.precio, Decimal('5200.00'))

    def test_editar_el_estandar_desde_la_abm_no_le_borra_el_markup(self):
        """Guardar un estándar desde la pantalla de productos recalcula el
        precio desde sus componentes; para un estándar eso le sacaría el markup
        del material, así que se vuelve a derivar del base."""
        est = self._crear_estandar(cantidad_base=13)
        self.client.post('/productos/guardarProducto', {
            'id_producto': est.id,
            'productoNombre': est.nombre,
            'productoCategoria': est.categoria_id,
            'productoAncho': 0, 'productoAlto': 0,
            'productoPrecio': 0, 'productoMargen': '1',
            'insumo_0_id': self.insumo.id, 'insumo_0_cantidad': 13,
        })
        est.refresh_from_db()
        self.assertEqual(est.precio, Decimal('2600.00'))

    def test_si_cambia_la_composicion_del_base_cambia_la_del_pack(self):
        est = self._crear_estandar(cantidad_base=13)
        otro = Insumo.objects.create(
            nombre='Laminado', unidad_medida='rollo', unidad_composicion='hoja',
            factor_conversion=1, precio=Decimal('5'), stock=100)
        ComponenteProducto.objects.create(
            producto=self.base, insumo=otro, cantidad=2)
        estandares.recalcular_estandares(bases=[self.base])
        cantidades = {c.insumo.nombre: c.cantidad
                      for c in ComponenteProducto.objects.filter(producto=est)}
        self.assertEqual(cantidades, {'Papel obra 300g': 13, 'Laminado': 26})


class AvisosTests(EstandarBaseTestCase):

    def _receta_con_snapshot(self):
        return {'base': {'id': self.base.id, 'nombre': self.base.nombre,
                         'ancho': self.base.ancho, 'alto': self.base.alto}}

    def test_sin_novedades_no_hay_avisos(self):
        est = self._crear_estandar(receta=self._receta_con_snapshot())
        self.assertEqual(estandares.avisos(est), [])

    def test_avisa_si_el_base_esta_desactivado(self):
        est = self._crear_estandar(receta=self._receta_con_snapshot())
        self.base.activo = False
        self.base.save()
        est.refresh_from_db()
        self.assertEqual(len(estandares.avisos(est)), 1)
        self.assertIn('desactivado', estandares.avisos(est)[0])

    def test_avisa_si_cambio_la_medida_del_pliego(self):
        est = self._crear_estandar(receta=self._receta_con_snapshot())
        self.base.ancho = 70
        self.base.save()
        est.refresh_from_db()
        avisos = estandares.avisos(est)
        self.assertTrue(any('medida' in a for a in avisos), avisos)

    def test_avisa_si_el_base_ya_no_existe(self):
        est = self._crear_estandar(receta=self._receta_con_snapshot())
        precio_antes = est.precio
        self.base.delete()
        est.refresh_from_db()
        self.assertIsNone(est.producto_base)
        # El precio queda congelado, no en cero.
        self.assertEqual(est.precio, precio_antes)
        self.assertIn('ya no existe', estandares.avisos(est)[0])


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class VistasEstandaresTests(EstandarBaseTestCase):

    def test_la_lista_muestra_los_estandares(self):
        self._crear_estandar(nombre='Tarjetas ×100')
        resp = self.client.get('/productos/estandares/')
        self.assertContains(resp, 'Tarjetas ×100')
        self.assertContains(resp, 'Usar como base')

    def test_guardar_desde_la_cotizacion_en_sesion(self):
        self.client.post('/presupuestos/calcularCotizacionFinal', {
            'producto_id': self.base.id, 'cantidadElementos': 100,
            'inputTiempo': '2', 'empaquetado': 'true', 'tipoCotizacion': 'A',
            'descuento': '0', 'resultado_grafico': '13',
        })
        resp = self.client.post(
            '/productos/estandares/guardar',
            data={'nombre': 'Tarjetas 9×5 ×100',
                  'receta': {'tipo': 'A', 'ancho_elemento': 9,
                             'alto_elemento': 5, 'cantidad_piezas': 100,
                             'producto_final': 'Tarjetas personales'}},
            content_type='application/json')
        self.assertTrue(resp.json()['ok'], resp.json())

        est = estandares.estandares().get(nombre='Tarjetas 9×5 ×100')
        self.assertEqual(est.producto_base, self.base)
        self.assertAlmostEqual(est.cantidad_base, 13)
        self.assertEqual(est.precio, Decimal('2600.00'))
        # El snapshot del base lo arma el backend, no el navegador.
        self.assertEqual(est.receta_cotizacion['base']['ancho'], 50)
        self.assertEqual(est.receta_cotizacion['producto_final'],
                         'Tarjetas personales')

    def test_guardar_sin_cotizacion_en_sesion_avisa(self):
        resp = self.client.post('/productos/estandares/guardar',
                                data={'nombre': 'X'},
                                content_type='application/json')
        self.assertFalse(resp.json()['ok'])

    def test_la_receta_sirve_para_precargar_el_cotizador(self):
        est = self._crear_estandar(receta={'tipo': 'A', 'ancho_elemento': 9,
                                           'alto_elemento': 5,
                                           'cantidad_piezas': 100})
        data = self.client.get(f'/productos/estandares/{est.id}/receta').json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['base_id'], self.base.id)
        self.assertEqual(data['categoria_id'], self.cat.id)
        self.assertEqual(data['estandar_categoria_id'], est.categoria_id)
        self.assertEqual(data['receta']['cantidad_piezas'], 100)

    def test_borrar_un_estandar_ya_cotizado_lo_desactiva(self):
        est = self._crear_estandar()
        ProductoCotizado.objects.create(insumo=est, cantidad=1)
        self.client.post(f'/productos/estandares/{est.id}/borrar')
        est.refresh_from_db()
        self.assertFalse(est.activo)

    def test_borrar_un_estandar_sin_uso_lo_elimina(self):
        est = self._crear_estandar()
        self.client.post(f'/productos/estandares/{est.id}/borrar')
        self.assertFalse(Producto.objects.filter(id=est.id).exists())

    def test_ventas_no_puede_borrar(self):
        est = self._crear_estandar()
        vendedor = User.objects.create_user('vendedor_est', password='x')
        self.client.force_login(vendedor)
        self.client.post(f'/productos/estandares/{est.id}/borrar')
        self.assertTrue(Producto.objects.filter(id=est.id).exists())

    def test_aparece_en_el_desplegable_del_cotizador(self):
        est = self._crear_estandar()
        data = self.client.get(
            f'/productos/productosPorCategoria/{est.categoria_id}').json()
        self.assertEqual([p['id'] for p in data], [est.id])

    def test_desactivado_no_aparece_en_el_cotizador(self):
        est = self._crear_estandar()
        self.client.post(f'/productos/estandares/{est.id}/alternar')
        data = self.client.get(
            f'/productos/productosPorCategoria/{est.categoria_id}').json()
        self.assertEqual(data, [])

    def test_el_excel_de_productos_no_exporta_estandares(self):
        import io
        import openpyxl
        self._crear_estandar(nombre='Tarjetas ×100')
        resp = self.client.get('/productos/exportarProductos')
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        nombres = [fila[0] for fila in wb.active.iter_rows(min_row=2, values_only=True)]
        self.assertIn(self.base.nombre, nombres)
        self.assertNotIn('Tarjetas ×100', nombres)
