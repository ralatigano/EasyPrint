/**
 * Productos estándar en el cotizador (PLAN_v3.10.md, lote E).
 *
 * Dos cosas:
 *   1. "Guardar como estándar" en el modal del precio: manda la receta (los
 *      inputs del gráfico) para poder repetir la cotización. Los números que
 *      definen el precio NO viajan desde acá: el backend los toma de la
 *      cotización que quedó en sesión.
 *   2. Precarga del formulario desde /presupuestos/inicio?estandar=N (cotizar
 *      el pack) o ?base=N (abrir la receta para modificarla).
 *
 * Depende de funciones globales de cotizacion.js (seleccionarOpcion,
 * cargarProductosPorCategoria, obtenerDimensionesProducto, getCookie…), que se
 * carga antes.
 */

// Datos de la última cotización calculada, para armar el nombre y el resumen.
let estandarCtx = { cantidadProducto: 0, subtotalMaterial: 0, baseNombre: "" };

/** Unidad de la magnitud que consume un pack, según el tipo de cálculo. */
const _UNIDAD_PACK = { A: "pliegos", B: "m²", C: "m", D: "unidades" };

/**
 * Guarda del modal de resultado lo que hace falta para el bloque de estándar.
 * La llama mostrarModalResultado con la respuesta del backend.
 */
function prepararGuardarEstandar(data) {
  estandarCtx = {
    cantidadProducto: Number(data.cantidad_producto) || 0,
    subtotalMaterial: Number(data.subtotal_material) || 0,
    baseNombre: data.insumo || "",
  };

  const bloque = document.getElementById("bloqueGuardarEstandar");
  if (bloque) bloque.classList.add("d-none");       // arranca cerrado
  const feedback = document.getElementById("estandar_feedback");
  if (feedback) { feedback.textContent = ""; feedback.className = "small"; }

  const tipo = tipoCalculoActual();
  const resumen = document.getElementById("estandar_resumen_pack");
  if (resumen) {
    const unidad = _UNIDAD_PACK[tipo] || "unidades";
    resumen.textContent =
      `${_cantidadCorta(estandarCtx.cantidadProducto)} ${unidad} de ${_sinRango(estandarCtx.baseNombre)}`;
  }
  const precio = document.getElementById("estandar_precio_pack");
  if (precio) precio.textContent = formatearNumeroLocal(estandarCtx.subtotalMaterial);

  const input = document.getElementById("inputNombreEstandar");
  if (input) input.value = nombreSugeridoEstandar();

  const btnGuardar = document.getElementById("btnConfirmarEstandar");
  if (btnGuardar) btnGuardar.disabled = false;
}

/**
 * Nombre propuesto, armado con la receta: "Tarjetas · 9×5 cm · Papel obra ·
 * ×100". Es editable; sin un nombre distinguible proliferan estándares casi
 * iguales e indistinguibles en el desplegable.
 */
function nombreSugeridoEstandar() {
  const tipo = tipoCalculoActual();
  const partes = [];
  const productoFinal = (document.getElementById("inputProductoFinal").value || "").trim();
  const ancho = document.getElementById("inputAnchoElemento").value;
  const alto = document.getElementById("inputAltoElemento").value;
  const cantidad = document.getElementById("cantidadElementos").value;

  if (productoFinal) partes.push(productoFinal);
  if (tipo !== "D" && ancho && alto) partes.push(`${ancho}×${alto} cm`);
  // Sin el rango de familia: el "[1-5]" es un detalle del tier resuelto, no
  // parte del nombre del trabajo.
  if (estandarCtx.baseNombre) partes.push(_sinRango(estandarCtx.baseNombre));
  if (cantidad) partes.push(`×${cantidad}`);
  return partes.join(" · ").slice(0, 100);
}

/** "Papel A3 [1-5]" → "Papel A3". */
function _sinRango(nombre) {
  const m = typeof RANGO_RE !== "undefined" ? RANGO_RE.exec(nombre || "") : null;
  return m ? m[1].trim() : (nombre || "");
}

/** 5 → "5"; 5,25 → "5,25" (sin los dos decimales fijos del formato de dinero). */
function _cantidadCorta(valor) {
  const n = Number(valor);
  if (isNaN(n)) return "0";
  return n.toLocaleString("es-AR", { maximumFractionDigits: 3 });
}

/** Los inputs del gráfico, que son los que permiten "Usar como base". */
function recetaActual() {
  const num = id => {
    const v = parseFloat(document.getElementById(id).value);
    return isNaN(v) ? null : v;
  };
  return {
    tipo: tipoCalculoActual(),
    ancho_elemento: num("inputAnchoElemento"),
    alto_elemento: num("inputAltoElemento"),
    separacion: num("separacionElementos"),
    cantidad_piezas: num("cantidadElementos"),
    algoritmo: (typeof ALGORITMOS_PACKING !== "undefined" && typeof algoritmoActual !== "undefined")
      ? ALGORITMOS_PACKING[algoritmoActual] : "",
    producto_final: document.getElementById("inputProductoFinal").value || "",
    info_adic: document.getElementById("inputInfoAdic").value || "",
    empaquetado: document.getElementById("checkEmpaquetado").checked,
    partir: typeof particion !== "undefined" ? !!particion.activo : false,
    solapamiento: typeof particion !== "undefined" ? particion.solapamiento : 5,
  };
}

function guardarEstandar() {
  const input = document.getElementById("inputNombreEstandar");
  const feedback = document.getElementById("estandar_feedback");
  const boton = document.getElementById("btnConfirmarEstandar");
  const nombre = (input.value || "").trim();

  if (!nombre) {
    feedback.textContent = "Poné un nombre para encontrarlo después.";
    feedback.className = "small text-danger";
    input.focus();
    return;
  }

  boton.disabled = true;
  feedback.textContent = "Guardando…";
  feedback.className = "small text-secondary";

  fetch("/productos/estandares/guardar", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": getCookie("csrftoken"),
    },
    body: JSON.stringify({ nombre: nombre, receta: recetaActual() }),
  })
    .then(res => res.json())
    .then(data => {
      if (!data.ok) {
        feedback.textContent = data.mensaje || "No se pudo guardar.";
        feedback.className = "small text-danger";
        boton.disabled = false;
        return;
      }
      feedback.innerHTML =
        `<span class="text-success">Guardado.</span> ` +
        `<a href="/productos/estandares/" target="_blank" rel="noopener">Ver estándares</a>`;
      input.disabled = true;
    })
    .catch(err => {
      console.error("Error al guardar el estándar:", err);
      feedback.textContent = "No se pudo guardar (error de red).";
      feedback.className = "small text-danger";
      boton.disabled = false;
    });
}

document.getElementById("btnGuardarEstandar")?.addEventListener("click", function () {
  const bloque = document.getElementById("bloqueGuardarEstandar");
  if (!bloque) return;
  bloque.classList.toggle("d-none");
  if (!bloque.classList.contains("d-none")) {
    const input = document.getElementById("inputNombreEstandar");
    input.focus();
    input.select();
  }
});

document.getElementById("btnConfirmarEstandar")?.addEventListener("click", guardarEstandar);

// El bloque vive dentro de un <form>: Enter enviaría el formulario y saldría
// de la página en vez de guardar.
document.getElementById("inputNombreEstandar")?.addEventListener("keydown", function (e) {
  if (e.key === "Enter") {
    e.preventDefault();
    guardarEstandar();
  }
});


// ── Precarga desde un estándar ───────────────────────────────────────────────

/**
 * Si la URL trae ?estandar=N o ?base=N, carga el cotizador con eso y devuelve
 * true (cotizacion.js entonces no restaura "Agregar y cotizar otro").
 * @param {Promise} cargaCategorias - promesa de cargarCategoriasDesdeBackend().
 */
function precargarDesdeEstandar(cargaCategorias) {
  const params = new URLSearchParams(window.location.search);
  const idEstandar = params.get("estandar");
  const idBase = params.get("base");
  if (!idEstandar && !idBase) return false;

  const id = idEstandar || idBase;
  fetch(`/productos/estandares/${encodeURIComponent(id)}/receta`)
    .then(res => res.json())
    .then(data => idEstandar
      ? _cargarComoPack(data, id, cargaCategorias)
      : _cargarComoBase(data, cargaCategorias))
    .catch(err => console.error("Error al cargar el estándar:", err));
  return true;
}

/** "Cotizar": el pack es un producto tipo D, solo falta la cantidad. */
async function _cargarComoPack(data, id, cargaCategorias) {
  _marcarTipo("D");
  await cargaCategorias;
  if (!data.estandar_categoria_id) return;
  seleccionarOpcion("selectCategoria", String(data.estandar_categoria_id));
  await cargarProductosPorCategoria(data.estandar_categoria_id);
  seleccionarOpcion("selectProducto", String(id));

  const receta = data.receta || {};
  document.getElementById("cantidadElementos").value = 1;
  document.getElementById("inputProductoFinal").value = receta.producto_final || data.nombre || "";
  document.getElementById("checkEmpaquetado").checked = receta.empaquetado !== false;
  precargarTiempoEstimado(true);
  _enfocarCantidad();
}

/** "Usar como base": vuelve el formulario al estado de la cotización original. */
async function _cargarComoBase(data, cargaCategorias) {
  const receta = data.receta || {};
  _marcarTipo(receta.tipo || "D");
  await cargaCategorias;

  if (data.categoria_id) {
    seleccionarOpcion("selectCategoria", String(data.categoria_id));
    await cargarProductosPorCategoria(data.categoria_id);
    if (data.base_id) {
      // El tier vuelve a resolverse al generar el dibujo con la cantidad nueva.
      seleccionarOpcion("selectProducto", String(data.base_id));
      if ((receta.tipo || "D") !== "D") await obtenerDimensionesProducto(data.base_id);
    }
  }

  const campos = {
    inputAnchoElemento: receta.ancho_elemento,
    inputAltoElemento: receta.alto_elemento,
    separacionElementos: receta.separacion,
    cantidadElementos: receta.cantidad_piezas,
    inputProductoFinal: receta.producto_final,
    inputInfoAdic: receta.info_adic,
  };
  Object.entries(campos).forEach(([id, valor]) => {
    const el = document.getElementById(id);
    if (el && valor !== null && valor !== undefined && valor !== "") el.value = valor;
  });
  document.getElementById("checkEmpaquetado").checked = receta.empaquetado !== false;
  if (typeof particion !== "undefined" && receta.solapamiento != null) {
    particion.solapamiento = receta.solapamiento;
  }
  if (!data.ok && data.mensaje) alert(data.mensaje);
  precargarTiempoEstimado(true);
  _enfocarCantidad();
}

function _marcarTipo(tipo) {
  const radio = document.querySelector(`input[name="tipoProducto"][value="${tipo}"]`);
  if (radio) {
    radio.checked = true;
    actualizarVisibilidadPorTipo();
  }
}

function _enfocarCantidad() {
  const cantidad = document.getElementById("cantidadElementos");
  if (!cantidad) return;
  document.getElementById("bloqueDimensiones")
    ?.scrollIntoView({ block: "center", behavior: "instant" });
  cantidad.focus({ preventScroll: true });
  cantidad.select();
}
