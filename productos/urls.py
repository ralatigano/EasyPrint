from django.urls import path
from .views import (
    productos, importar_productos_excel, borrar_producto, guardar_producto, datos_insumo, insumos_select, categorias_select, obtener_producto,
    exportar_productos_excel, borrar_todos_productos, obtener_dimensiones_producto, obtener_productos_categoria,
    categorias, guardar_categoria, borrar_categoria, obtener_categoria, listar_categorias,
    insumos, guardar_insumo, borrar_insumo, info_insumo, importar_insumos_excel, exportar_insumos_excel, borrar_todos_insumos,
    recalcular_precios_productos, resolver_tier_producto, obtener_tiempos_producto,
    guardar_tiempos_producto,
    proveedores, obtener_proveedor, guardar_proveedor, borrar_proveedor,
    faltantes, registrar_compra, lista_compra_excel,
    estandares_lista, guardar_estandar, receta_estandar, borrar_estandar,
    alternar_estandar,
)

urlpatterns = [
    # Tabla productos
    path('', productos, name='productos'),
    # Productos estándar (recetas de cotización guardadas, lote E)
    path('estandares/', estandares_lista, name='estandares'),
    path('estandares/guardar', guardar_estandar, name='guardar_estandar'),
    path('estandares/<int:producto_id>/receta', receta_estandar,
         name='receta_estandar'),
    path('estandares/<int:producto_id>/borrar', borrar_estandar,
         name='borrar_estandar'),
    path('estandares/<int:producto_id>/alternar', alternar_estandar,
         name='alternar_estandar'),
    # CRUD productos
    path('guardarProducto', guardar_producto, name='guardarProducto'),
    # Borra un producto desde la tabla de productos.
    path('borrarProducto/<int:producto_id>',
         borrar_producto, name='borrarProducto'),
    # Borra todos los productos de la base de datos.
    path('borrarProductos', borrar_todos_productos,
         name='borrar_todos_productos'),
    path('recalcularPrecios', recalcular_precios_productos,
         name='recalcular_precios'),
    path('resolverTier', resolver_tier_producto,
         name='resolver_tier'),
    # Importar o exportar productos desde o hacia un archivo excel
    path('importarProductos/', importar_productos_excel, name='importarProcutos'),
    path('exportarProductos', exportar_productos_excel, name='exportar_productos'),
    path('obtenerProducto/<int:producto_id>',
         obtener_producto, name='obtenerProducto'),
    path('obtenerDimensiones/<int:producto_id>',
         obtener_dimensiones_producto, name='obtenerDimensiones'),
    path('obtenerTiempos/<int:producto_id>',
         obtener_tiempos_producto, name='obtenerTiempos'),
    path('guardarTiempos', guardar_tiempos_producto, name='guardarTiempos'),
    path('obtenerInsumos', insumos_select, name='obtener_insumos'),
    path('datosInsumo/<int:id>', datos_insumo, name='datos_insumo'),
    path('obtenerCategorias', categorias_select, name='obtener_categorias'),
    path('obtenerInfoCategoria/<int:categoria_id>',
         obtener_categoria, name='obtener_info_categoria'),
    path('productosPorCategoria/<int:categoria_id>',
         obtener_productos_categoria, name='obtener_productos_categoria'),
    # Tabla categorias
    path('categorias/', categorias, name='categorias'),
    # CRUD categorias
    path('guardarCategoria/', guardar_categoria, name='guardar_categoria'),
    path('borrarCategoria/<int:categoria_id>',
         borrar_categoria, name='borrar_categoria'),
    # Envía los datos de categorías al frontend para colaborar con distitnas funciones.
    path('obtenerCategoria/<int:categoria_id>/',
         obtener_categoria, name='obtener_categoria'),
    path('listarCategorias/', listar_categorias, name='listar_categorias'),
    # Tabla insumos
    path('insumos/', insumos, name='insumos'),
    # CRUD insumos
    path('guardarInsumo/', guardar_insumo, name='guardar_insumo'),
    path('borrarInsumo/<int:insumo_id>', borrar_insumo, name='borrar_insumo'),
    path('borrarTodosInsumos/', borrar_todos_insumos,
         name='borrarTodosInsumos'),
    # Envía los datos de insumos al frontend para colaborar con distitnas funciones.
    path('infoInsumo/<int:insumo_id>', info_insumo, name='info_insumo'),
    # Importar o exportar insumos desde o hacia un archivo excel
    path('importarInsumos/', importar_insumos_excel,
         name='importarInsumos'),
    path('exportarInsumos/', exportar_insumos_excel,
         name='exportarInsumos'),
    # Faltantes de insumos: vista consolidada, lista de compra y registro de compra
    path('insumos/faltantes/', faltantes, name='faltantes'),
    path('insumos/faltantes/listaCompra/', lista_compra_excel,
         name='lista_compra_excel'),
    path('insumos/registrarCompra/', registrar_compra,
         name='registrar_compra'),
    # Proveedores
    path('proveedores/', proveedores, name='proveedores'),
    path('guardarProveedor/', guardar_proveedor, name='guardar_proveedor'),
    path('borrarProveedor/<int:proveedor_id>',
         borrar_proveedor, name='borrar_proveedor'),
    path('obtenerProveedor/<int:proveedor_id>/',
         obtener_proveedor, name='obtener_proveedor'),
]
