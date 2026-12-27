# Conecta Suite

Proyecto propio para administrar contactos con opt-in, campanas, bandeja de mensajes y un puente WhatsApp Web con QR para enrolar una cuenta.

Este proyecto no copia el codigo, marca ni interfaz del software comprado. Es una base original para construir tu version.

## Estado del MVP

- Panel web local.
- Contactos con consentimiento.
- Campanas por plantilla aprobada o texto de servicio.
- Modo seguro `dry-run` activado por defecto.
- Registro local de mensajes en SQLite.
- Puente WhatsApp Web con QR para enrolar una cuenta.
- Bandeja de mensajes recibidos/enviados recientes.
- Webhook GET para verificacion y POST para eventos.
- API JSON basica para salud y envio individual.

## Ejecutar

Opcion facil: doble clic en `iniciar_app.bat`.

Opcion por consola, si quieres ver logs:

```powershell
cd "C:\Users\PH\Desktop\Chat Whatsapp\mi-whatsapp-suite"
.\run.ps1
```

Abre:

```text
http://127.0.0.1:8010
```

Entra a `Dispositivo` y pulsa `Iniciar QR`. Si la sesion anterior quedo cerrada y no aparece QR, pulsa `Nuevo QR`. Escanea el QR con WhatsApp desde:

```text
WhatsApp > Dispositivos vinculados > Vincular dispositivo
```

Para detenerlo:

Opcion facil: doble clic en `detener_app.bat`.

Opcion por consola:

```powershell
.\stop.ps1
```

## Configuracion

Copia `.env.example` a `.env` si quieres guardar tus variables. Este MVP tambien lee variables desde el entorno del sistema.

Para enviar desde la cuenta enrolada:

- Ejecuta `iniciar_app.bat`.
- Abre `Dispositivo`.
- Pulsa `Iniciar QR`.
- Escanea el QR con WhatsApp.
- Usa `Enviar prueba`, `Contactos`, `Campanas` o `Mensajes`.

Si mas adelante quieres usar la API oficial de Meta en lugar de WhatsApp Web, configura:

- `WHATSAPP_DRY_RUN=false`
- `WHATSAPP_ACCESS_TOKEN`
- `WHATSAPP_PHONE_NUMBER_ID`
- `WHATSAPP_GRAPH_VERSION`
- Plantillas aprobadas para campanas fuera de la ventana de atencion.

## Notas importantes

- Usa contactos con consentimiento. El envio a listas no solicitadas puede violar politicas de WhatsApp y leyes locales.
- El panel no trae login todavia. Usalo localmente o agrega autenticacion antes de publicarlo.
- Para produccion conviene agregar usuarios, roles, auditoria, colas de envio, limites por cuenta y backups.
