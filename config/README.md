# Configuración de Gmail

1. En Google Cloud, cree o seleccione un proyecto y habilite **Gmail API**.
2. Configure la pantalla de consentimiento OAuth y cree una credencial de tipo **Aplicación de escritorio**.
3. Descargue el JSON y guárdelo como `google_client_secret.json` en esta carpeta.
4. Ejecute `python manage.py autorizar_gmail` y autorice la cuenta en el navegador.
5. Después puede usar `python manage.py sincronizar_gmail` o pulsar **Sincronizar Gmail** desde la aplicación. El token se guarda como `google_token.json` para las siguientes sincronizaciones.

Los dos JSON contienen secretos o permisos de acceso, por lo que están excluidos de Git.

## Sincronización automática

**En desarrollo** (`python manage.py runserver`), Gmail se sincroniza solo al
arrancar y cada 60 segundos. Puede cambiar el intervalo con la variable de
entorno `GMAIL_AUTO_SYNC_INTERVAL` (mínimo 60 segundos) o desactivarlo con
`GMAIL_AUTO_SYNC_ENABLED=false`.

**En producción** (waitress, gunicorn, IIS…) ese hilo automático **no existe**.
Use una de estas dos opciones:

1. **Proceso permanente (recomendado):**

   ```
   python manage.py sincronizar_gmail --continuo
   ```

   Queda corriendo y sincroniza cada `GMAIL_AUTO_SYNC_INTERVAL` segundos. Si
   una pasada falla (sin red, token vencido) lo informa y reintenta en la
   siguiente. Instálelo como servicio para que arranque con el equipo:
   - Windows: con [NSSM](https://nssm.cc/) (`nssm install SGES-Gmail`) o el
     Programador de tareas ("Al iniciar el equipo", reiniciar si falla).
   - Linux: un servicio `systemd` con `Restart=always`.

2. **Tarea programada cada minuto:** `python manage.py sincronizar_gmail`
   (una pasada y termina) desde el Programador de tareas o `cron`.

Nunca se procesa dos veces el mismo correo: la sincronización usa un bloqueo en
PostgreSQL (`pg_advisory_lock`), así que es seguro que coincidan el servicio, el botón **Sincronizar
Gmail** o más de un servidor.

## Adjuntos y paquetes .zip

Al radicar un correo con adjuntos, el sistema los descarga y arma
`RAD-AAAA-NNNNNN.zip` (PDF del radicado + carpeta `adjuntos/`), que se guarda
en `media/paquetes/` y en la carpeta RADICADOS de Drive. Las imágenes
incrustadas en el cuerpo (logos de la firma) no se cuentan como adjuntos.

Los consecutivos pueden llevar anexos (máx. 20 MB c/u y 24 MB en total). Al
firmarse se arma `N.1.014-NNNN-AA.zip` (PDF firmado + anexos) en la carpeta
CONSECUTIVOS de Drive, y el correo al destinatario lleva el PDF y los anexos.

Para los radicados anteriores a esta función (solo se marcaban "con adjuntos"):

```
python manage.py descargar_adjuntos --simular   # muestra cuáles faltan
python manage.py descargar_adjuntos             # los descarga y arma el .zip
```

## Notificaciones de escritorio

El navegador solo las permite si el sistema se abre por **HTTPS** (o como
`localhost`/`127.0.0.1`). Por `http://` con IP o nombre de servidor solo se ven
los avisos dentro de la página. Cada responsable debe tener su **Usuario del
sistema** (Reglas → editar responsable): sin ese enlace, ese usuario no ve lo
que se le delega ni recibe avisos, salvo que su correo coincida con el del
responsable.

## Reglas, filtros y alertas

Las reglas de delegación, los filtros y las alertas comparan el **texto propio**
del correo: el asunto y el cuerpo sin el historial citado de las respuestas
("El lun… escribió:", "De: / Enviado:") ni la firma. En un reenvío ("RV:",
"Fwd:") el mensaje reenviado sí cuenta, porque es el contenido que importa.

- **Prioridad de reglas** (Reglas → editar regla): si un correo coincide con
  varias, se delega según la de menor número (a igual número, la más antigua).
- **Alertas** (admin → Reglas de alertas): "Buscar también en el cuerpo" revisa
  el texto además del asunto. Un correo en cuarentena o con amenaza confirmada
  no genera alertas; si se libera, se crean con el plazo contado desde la
  recepción.

## Seguridad del correo

En **Seguridad → Configuración** el Administrador define los dominios de
confianza, los dominios o correos bloqueados (quedan en cuarentena), palabras
sospechosas propias y los umbrales de "sospechoso" y "peligroso". Aplica a los
correos que lleguen después de guardar. **Seguridad → Reporte** resume lo
analizado en un periodo (niveles, amenazas, señales, dominios, tiempo de
decisión) y se descarga en Excel.

# Puesta en producción

Las variables se definen en el archivo `.env` de la raíz del proyecto (copie
`.env.ejemplo`) o como variables de entorno del sistema, que tienen prioridad.
El `.env` no se sube al repositorio. `DJANGO_SECRET_KEY` y `DB_PASSWORD` son
obligatorias: sin ellas la aplicación no arranca.

| Variable | Producción | Para qué |
|---|---|---|
| `DJANGO_DEBUG` | `false` | Oculta errores internos y deja de servir `/media/` públicamente. |
| `DJANGO_SECRET_KEY` | una clave larga y secreta | Firma de sesiones. Genérela con `python -c "import secrets; print(secrets.token_urlsafe(50))"`. |
| `DJANGO_ALLOWED_HOSTS` | `sges.dominio.edu.co` | Dominio(s) del sitio, separados por coma. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://sges.dominio.edu.co` | Necesario si se publica detrás de un proxy con HTTPS. |
| `DJANGO_HTTPS` | `true` | Cookies seguras y redirección a HTTPS (requiere certificado). |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` | `rpa` / usuario propio / clave segura | Base de datos PostgreSQL. No use el usuario `postgres` en producción. |
| `DB_HOST` / `DB_PORT` | `127.0.0.1` / `5432` | Servidor PostgreSQL. |
| `GMAIL_AUTO_SYNC_INTERVAL` | `60` | Segundos entre sincronizaciones. |
| `AVISOS_POR_CORREO` | `true` | Avisos por correo entre usuarios. Actívelo **solo** cuando cada usuario tenga su correo real en su perfil. |

Pasos:

1. Definir las variables anteriores.
2. `python manage.py migrate`
3. `python manage.py collectstatic` (copia los estáticos a `staticfiles/`, que debe servir el servidor web).
4. Servir la aplicación con un servidor WSGI (`waitress-serve --port=8000 automatiza.wsgi:application` en Windows, o `gunicorn automatiza.wsgi` en Linux).
5. Iniciar la sincronización de Gmail como servicio (ver arriba).
6. Verificar con `python manage.py check --deploy`. La única advertencia esperada es `security.W004` (HSTS): actívelo (`SECURE_HSTS_SECONDS`) solo cuando todo el dominio funcione con HTTPS, porque no se puede revertir en los navegadores que ya lo recibieron.

**No publique la carpeta `media/` en el servidor web:** contiene PDF y firmas.
Los documentos se entregan desde la aplicación (con sesión iniciada) y desde
Google Drive.
