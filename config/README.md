# Configuración de Gmail

1. En Google Cloud, cree o seleccione un proyecto y habilite **Gmail API**.
2. Configure la pantalla de consentimiento OAuth y cree una credencial de tipo **Aplicación de escritorio**.
3. Descargue el JSON y guárdelo como `google_client_secret.json` en esta carpeta.
4. Ejecute `python manage.py autorizar_gmail` y autorice la cuenta en el navegador.
5. Después puede usar `python manage.py sincronizar_gmail` o pulsar **Sincronizar Gmail** desde la aplicación. El token se guarda como `google_token.json` para las siguientes sincronizaciones.

Los dos JSON contienen secretos o permisos de acceso, por lo que están excluidos de Git.

## Sincronización automática

Al iniciar el proyecto con `python manage.py runserver`, Gmail se sincroniza
automáticamente al arrancar y cada 300 segundos. Puede cambiar el intervalo
con la variable de entorno `GMAIL_AUTO_SYNC_INTERVAL` (mínimo 60 segundos) o
desactivarlo con `GMAIL_AUTO_SYNC_ENABLED=false`.
