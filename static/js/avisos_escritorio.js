/*
 * Avisos de nuevos correos y trámites (estilo Outlook).
 *
 * Cada 30 segundos consulta los pendientes del usuario (/avisos/estado/) y,
 * cuando aparece uno NUEVO (radicado asignado, correo radicado, consecutivo
 * por firmar, observaciones…):
 *   1. Muestra una tarjeta en la esquina inferior derecha de la página
 *      (siempre: no necesita permisos).
 *   2. Muestra la notificación de Windows en el escritorio, si el usuario dio
 *      permiso al navegador.
 *   3. Pone el contador en el título de la pestaña: "(2) Nuevos avisos · …".
 * También actualiza la campana sin recargar la página.
 *
 * Si la pestaña está en segundo plano y no hay permiso de escritorio, el aviso
 * queda guardado y se muestra al volver a la pestaña (no se pierde).
 *
 * Requisitos del navegador para las notificaciones de escritorio: el sitio
 * debe abrirse por HTTPS (o como localhost/127.0.0.1) y el usuario debe dar
 * permiso. Se muestran con un service worker (avisos_sw.js) cuando se puede,
 * que es lo que exigen Chrome/Edge en Android, y si no con Notification.
 * Con varias pestañas abiertas, un candado evita avisar dos veces lo mismo.
 */
(function () {
    "use strict";

    var config = document.getElementById("avisosConfig");
    if (!config) return;

    var URL_ESTADO = config.dataset.url;
    var URL_INICIO = config.dataset.inicio;
    var URL_SW = config.dataset.sw;
    var ICONO = config.dataset.icono;
    var CLAVE_VISTOS = "sges_avisos_vistos_" + config.dataset.usuario;
    var CLAVE_BANDA = "sges_banda_avisos_cerrada_" + config.dataset.usuario;
    var INTERVALO_MS = 30000;
    var MAXIMO_GUARDADO = 600;
    var MAXIMO_INDIVIDUALES = 3;
    var TITULO_ORIGINAL = document.title;

    var soporta = "Notification" in window;
    var seguro = window.isSecureContext !== false;
    var sinLeer = 0;
    var registroSW = null;
    var temporizador = null;

    // ---------------------------------------------------------------
    // Almacenamiento (puede no estar disponible: modo privado, etc.).
    // Sin localStorage se recuerda en memoria mientras la página esté
    // abierta; antes, en ese caso, nunca se avisaba nada.
    // ---------------------------------------------------------------
    var memoria = {};
    function leer(clave) {
        try { return localStorage.getItem(clave); } catch (e) { return memoria[clave] || null; }
    }
    function escribir(clave, valor) {
        memoria[clave] = valor;
        try { localStorage.setItem(clave, valor); } catch (e) { /* queda en memoria */ }
    }
    function leerVistos() {
        try {
            var valor = JSON.parse(leer(CLAVE_VISTOS));
            return Array.isArray(valor) ? valor : null;
        } catch (e) { return null; }
    }
    function guardarVistos(lista) {
        escribir(CLAVE_VISTOS, JSON.stringify(lista.slice(-MAXIMO_GUARDADO)));
    }

    function permisoEscritorio() {
        if (!soporta) return "no-soportado";
        if (!seguro) return "inseguro";
        return Notification.permission;
    }

    // ---------------------------------------------------------------
    // Service worker (solo para mostrar notificaciones y atender el clic)
    // ---------------------------------------------------------------
    if (seguro && URL_SW && "serviceWorker" in navigator) {
        navigator.serviceWorker.register(URL_SW)
            .then(function (registro) { registroSW = registro; })
            .catch(function () { registroSW = null; });
        navigator.serviceWorker.addEventListener("message", function (e) {
            if (e.data && e.data.tipo === "sges-abrir" && e.data.url) {
                window.location.href = e.data.url;
            }
        });
    }

    // ---------------------------------------------------------------
    // 1. Tarjeta dentro de la página (estilo Outlook)
    // ---------------------------------------------------------------
    var pila = document.createElement("div");
    pila.id = "avisosToasts";
    pila.setAttribute("aria-live", "polite");
    document.body.appendChild(pila);

    function tarjeta(evento) {
        var el = document.createElement("div");
        el.className = "aviso-toast";
        el.setAttribute("role", "status");

        var icono = document.createElement("span");
        icono.className = "material-symbols-outlined aviso-toast-icono";
        icono.setAttribute("translate", "no");
        icono.textContent = "mail";

        var cuerpo = document.createElement("div");
        cuerpo.className = "aviso-toast-cuerpo";
        var titulo = document.createElement("strong");
        titulo.textContent = evento.titulo;
        var texto = document.createElement("span");
        texto.textContent = evento.cuerpo;
        cuerpo.appendChild(titulo);
        cuerpo.appendChild(texto);

        var cerrar = document.createElement("button");
        cerrar.type = "button";
        cerrar.className = "aviso-toast-cerrar";
        cerrar.setAttribute("aria-label", "Cerrar aviso");
        cerrar.textContent = "×";

        el.appendChild(icono);
        el.appendChild(cuerpo);
        el.appendChild(cerrar);
        pila.appendChild(el);

        var quitar = function () {
            el.classList.add("saliendo");
            setTimeout(function () { el.remove(); }, 250);
        };
        cerrar.addEventListener("click", function (e) { e.stopPropagation(); quitar(); });
        el.addEventListener("click", function () {
            if (evento.url) window.location.href = evento.url;
            quitar();
        });
        setTimeout(quitar, 12000);
    }

    // ---------------------------------------------------------------
    // 2. Notificación de Windows
    // ---------------------------------------------------------------
    function escritorio(evento) {
        if (permisoEscritorio() !== "granted") return false;
        var opciones = {
            body: evento.cuerpo,
            tag: evento.clave,   // si dos pestañas avisan lo mismo, se ve una sola
            icon: ICONO,
            data: { url: evento.url || URL_INICIO }
        };
        if (registroSW && registroSW.showNotification) {
            registroSW.showNotification(evento.titulo, opciones).catch(function () {
                notificacionDirecta(evento, opciones);
            });
            return true;
        }
        return notificacionDirecta(evento, opciones);
    }

    function notificacionDirecta(evento, opciones) {
        try {
            var aviso = new Notification(evento.titulo, opciones);
            aviso.onclick = function () {
                window.focus();
                if (evento.url) window.location.href = evento.url;
                aviso.close();
            };
            return true;
        } catch (e) {
            return false;
        }
    }

    // ---------------------------------------------------------------
    // 3. Contador en el título de la pestaña
    // ---------------------------------------------------------------
    function actualizarTitulo() {
        document.title = sinLeer ? "(" + sinLeer + ") Nuevos avisos · " + TITULO_ORIGINAL : TITULO_ORIGINAL;
    }
    document.addEventListener("visibilitychange", function () {
        if (!document.hidden) {
            sinLeer = 0;
            actualizarTitulo();
            revisar();
        }
    });

    function avisar(eventos) {
        var resumen = eventos.length > MAXIMO_INDIVIDUALES
            ? [{
                clave: "resumen-" + Date.now(),
                titulo: "Tiene " + eventos.length + " novedades",
                cuerpo: eventos.slice(0, MAXIMO_INDIVIDUALES).map(function (e) { return e.titulo; }).join(" · "),
                url: URL_INICIO
            }]
            : eventos;
        resumen.forEach(function (evento) {
            tarjeta(evento);
            escritorio(evento);
        });
        if (document.hidden) {
            sinLeer += eventos.length;
            actualizarTitulo();
        }
    }

    // ---------------------------------------------------------------
    // Banda de activación y botones de la campana
    // ---------------------------------------------------------------
    var banda = document.getElementById("bandaAvisos");
    var bandaTexto = document.getElementById("bandaAvisosTexto");
    var bandaBoton = document.getElementById("bandaAvisosBoton");
    var boton = document.getElementById("btnActivarAvisos");
    var probar = document.getElementById("btnProbarAvisos");
    var estado = document.getElementById("estadoAvisos");

    function pintarPermiso() {
        var permiso = permisoEscritorio();
        var mensaje = {
            "granted": "Notificaciones de escritorio activas.",
            "denied": "El navegador tiene bloqueadas las notificaciones de este sitio. Haga clic en el icono a la izquierda de la dirección (" + window.location.host + ") → Configuración del sitio → Notificaciones: Permitir, y recargue la página.",
            "default": "Active las notificaciones de escritorio para enterarse cuando le lleguen correos, aunque esté en otra ventana.",
            "inseguro": "Las notificaciones de escritorio solo funcionan si el sistema se abre con https:// (esta página usa " + window.location.protocol + "//" + window.location.host + "). Mientras tanto verá los avisos dentro del sistema.",
            "no-soportado": "Este navegador no permite notificaciones de escritorio; verá los avisos dentro del sistema."
        }[permiso];

        if (estado) estado.textContent = permiso === "default" ? "" : mensaje;
        if (boton) boton.hidden = permiso !== "default";

        if (banda) {
            var cerrada = leer(CLAVE_BANDA) === "1";
            banda.hidden = permiso === "granted" || permiso === "no-soportado" || (cerrada && permiso !== "denied");
            if (bandaTexto) bandaTexto.textContent = mensaje;
            if (bandaBoton) bandaBoton.hidden = permiso !== "default";
        }
    }

    function pedirPermiso(evento) {
        if (evento) { evento.preventDefault(); evento.stopPropagation(); }
        if (!soporta) return;
        var resultado = Notification.requestPermission(function () {});  // navegadores antiguos
        Promise.resolve(resultado).then(function () {
            pintarPermiso();
            var prueba = {
                clave: "prueba-" + Date.now(),
                titulo: permisoEscritorio() === "granted" ? "Notificaciones activadas" : "Notificaciones de escritorio no activadas",
                cuerpo: permisoEscritorio() === "granted"
                    ? "Le avisaremos aquí y en el escritorio cuando le lleguen correos o trámites."
                    : "Seguirá viendo los avisos dentro del sistema. Revise el icono a la izquierda de la dirección para permitirlas.",
                url: ""
            };
            tarjeta(prueba);
            escritorio(prueba);
        });
    }

    [boton, bandaBoton].forEach(function (b) { if (b) b.addEventListener("click", pedirPermiso); });

    if (probar) {
        probar.addEventListener("click", function (e) {
            e.preventDefault();
            e.stopPropagation();
            var prueba = {
                clave: "prueba-" + Date.now(),
                titulo: "Nuevo correo radicado (prueba)",
                cuerpo: "Así se verá el aviso cuando le llegue un correo.",
                url: ""
            };
            tarjeta(prueba);
            if (!escritorio(prueba) && estado) {
                estado.textContent = permisoEscritorio() === "granted"
                    ? "Chrome tiene el permiso, pero Windows no mostró el aviso: revise Configuración → Sistema → Notificaciones (Chrome activado y \"No molestar\" apagado)."
                    : "Solo se vio el aviso dentro del sistema: falta permitir las notificaciones de escritorio.";
            }
        });
    }

    var cerrarBanda = document.getElementById("bandaAvisosCerrar");
    if (cerrarBanda) {
        cerrarBanda.addEventListener("click", function () {
            escribir(CLAVE_BANDA, "1");
            banda.hidden = true;
        });
    }

    // ---------------------------------------------------------------
    // Campana
    // ---------------------------------------------------------------
    function pintarCampana(datos) {
        var contador = document.getElementById("avisosContador");
        var lista = document.getElementById("avisosLista");
        if (contador) {
            contador.textContent = datos.total;
            contador.hidden = !datos.total;
        }
        if (!lista) return;
        lista.textContent = "";
        if (!datos.avisos.length) {
            var vacio = document.createElement("div");
            vacio.className = "avisos-vacio";
            var ic = document.createElement("span");
            ic.className = "material-symbols-outlined";
            ic.setAttribute("translate", "no");
            ic.textContent = "task_alt";
            vacio.appendChild(ic);
            vacio.appendChild(document.createTextNode(" No tiene trámites pendientes."));
            lista.appendChild(vacio);
            return;
        }
        datos.avisos.forEach(function (a) {
            var enlace = document.createElement("a");
            enlace.className = "avisos-item";
            enlace.href = a.url;
            var icono = document.createElement("span");
            icono.className = "material-symbols-outlined";
            icono.setAttribute("translate", "no");
            icono.textContent = a.icono;
            var texto = document.createElement("span");
            texto.textContent = a.texto;
            enlace.appendChild(icono);
            enlace.appendChild(texto);
            lista.appendChild(enlace);
        });
    }

    // ---------------------------------------------------------------
    // Consulta periódica
    // ---------------------------------------------------------------
    // Con varias pestañas abiertas, el candado hace que revisen de a una: la
    // segunda ya ve como "vistos" los avisos que mostró la primera.
    function revisar() {
        if (navigator.locks && navigator.locks.request) {
            navigator.locks.request("sges-avisos-" + config.dataset.usuario, consultar)
                .catch(function () { /* se reintenta en el siguiente ciclo */ });
        } else {
            consultar();
        }
    }

    function consultar() {
        return fetch(URL_ESTADO, { credentials: "same-origin", headers: { "Accept": "application/json" } })
            .then(function (respuesta) {
                // Sesión vencida: el servidor redirige al inicio de sesión
                // (HTML). Se deja de consultar hasta que vuelva a entrar.
                var tipo = respuesta.headers.get("Content-Type") || "";
                if (respuesta.redirected || tipo.indexOf("application/json") === -1) {
                    if (temporizador) { clearInterval(temporizador); temporizador = null; }
                    return null;
                }
                return respuesta.ok ? respuesta.json() : null;
            })
            .then(function (datos) {
                if (!datos) return;
                pintarCampana(datos);

                var claves = datos.eventos.map(function (e) { return e.clave; });
                var vistos = leerVistos();
                if (vistos === null) {
                    // Primera vez en este navegador: lo actual se toma como
                    // visto para no inundar de avisos viejos.
                    guardarVistos(claves);
                    return;
                }
                var conocidos = new Set(vistos);
                var nuevos = datos.eventos.filter(function (e) { return !conocidos.has(e.clave); });
                if (!nuevos.length) return;

                // En segundo plano y sin permiso de escritorio nadie lo vería:
                // se deja pendiente hasta que el usuario vuelva a la pestaña.
                if (document.hidden && permisoEscritorio() !== "granted") return;

                guardarVistos(vistos.concat(nuevos.map(function (e) { return e.clave; })));
                avisar(nuevos);
            })
            .catch(function () { /* sin conexión momentánea: se reintenta luego */ });
    }

    pintarPermiso();
    revisar();
    temporizador = setInterval(revisar, INTERVALO_MS);
})();
