// Logs de los motores en directo (fase 2d-3b; desde la 4c, de la tabla log_motor). Sin dependencias y sin HTML desde el servidor:
// cada línea llega como JSON por SSE y se pinta con textContent. Sin JavaScript, la página
// funciona igual; solo hay que recargar para ver las líneas nuevas.
(function () {
  "use strict";
  var caja = document.getElementById("directo");
  var cuerpo = document.getElementById("lineas-logs");
  if (!caja || !cuerpo || !window.EventSource) { return; }
  var estado = document.getElementById("estado-directo");
  var boton = document.getElementById("pausar-directo");
  var MAX_FILAS = 1000;
  var conMotor = caja.getAttribute("data-motor") === "1"; // columna Motor (4c, más de un motor)
  var pausado = false;
  var pendientes = [];
  caja.hidden = false;

  function celda(texto, clase, etiqueta) {
    var td = document.createElement("td");
    td.className = clase;
    td.setAttribute("data-etiqueta", etiqueta);
    td.textContent = texto;
    return td;
  }

  function fila(d) {
    var tr = document.createElement("tr");
    tr.className = "nivel-" + String(d.nivel).toLowerCase() + (d.grave ? " grave" : "") + " nueva";
    tr.appendChild(celda(d.hora, "m fecha", "Hora"));
    if (conMotor) { tr.appendChild(celda(d.motor, "m", "Motor")); }
    tr.appendChild(celda(d.nivel, "m nivel", "Nivel"));
    tr.appendChild(celda(d.componente, "m", "Componente"));
    tr.appendChild(celda(d.busqueda || "—", "m", "Búsqueda"));
    var msg = celda(d.mensaje, "m mensaje", "Mensaje");
    if (d.traza) {
      var det = document.createElement("details");
      var sum = document.createElement("summary");
      sum.textContent = "traza";
      var pre = document.createElement("pre");
      pre.textContent = d.traza;
      det.appendChild(sum);
      det.appendChild(pre);
      msg.appendChild(det);
    }
    tr.appendChild(msg);
    return tr;
  }

  function pintar(d) {
    var vacia = cuerpo.querySelector("tr.sin-lineas");
    if (vacia) { vacia.remove(); }
    cuerpo.insertBefore(fila(d), cuerpo.firstChild);
    while (cuerpo.rows.length > MAX_FILAS) { cuerpo.deleteRow(-1); }
  }

  function mostrarEstado() {
    if (pausado) {
      estado.textContent = "En pausa" + (pendientes.length ? " · " + pendientes.length + " nueva" + (pendientes.length === 1 ? "" : "s") : "");
      boton.textContent = "Seguir";
    } else {
      estado.textContent = "En directo";
      boton.textContent = "Pausar";
    }
  }

  var fuente = new EventSource(caja.getAttribute("data-url"));
  fuente.onopen = function () { if (!pausado) { mostrarEstado(); } };
  fuente.onerror = function () {
    if (fuente.readyState !== EventSource.CLOSED && !pausado) { estado.textContent = "Reconectando…"; }
  };
  fuente.onmessage = function (e) {
    var d;
    try { d = JSON.parse(e.data); } catch (err) { return; }
    if (pausado) { pendientes.push(d); mostrarEstado(); } else { pintar(d); }
  };
  fuente.addEventListener("dia", function () {
    fuente.close();
    estado.textContent = "Ha cambiado el día: recarga la página";
    boton.hidden = true;
  });

  boton.addEventListener("click", function () {
    pausado = !pausado;
    if (!pausado) {
      pendientes.forEach(pintar);
      pendientes = [];
    }
    mostrarEstado();
  });
}());
