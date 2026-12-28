# Checar desde el celular — puesta en marcha

Los trabajadores abren una página (checar.html) en su celular, escriben su número de empleado, el celular revisa que estén dentro de la zona, se toman una selfie y listo. La checada aparece en el Control de Asistencia junto con las del reloj (en "Checadas de Hoy" se ve con su foto).

## Pasos (una sola vez)

1. **Usuario administrador en Firebase.** Consola de Firebase > Authentication > Método de acceso: activa **Correo electrónico/contraseña** (deja también activo **Anónimo**, lo usan los celulares). En la pestaña Usuarios, "Agregar usuario" con un correo y una contraseña tuyos.
2. **Ponlo en la app.** Control de Asistencia > Configuración > Sincronización en la nube: escribe ese correo y contraseña y da "Conectar y sincronizar". Da "Sincronizar ahora" para comprobar que sigue funcionando. NO sigas al paso 6 si esto falla.
3. **Zonas.** Configuración > "Checar desde el celular". Párate en la fábrica/oficina con tu celular, abre la app ahí y da "Usar mi ubicación actual" (o abre `checar.html?coords` para ver las coordenadas). Ponle nombre y radio (150 m es buen inicio) y "Agregar zona". Una por cada lugar.
4. **Descarga `checar.html`** (botón en esa misma sección) y súbelo a GitHub, en la misma carpeta que `index.html`. Queda en `https://TU-USUARIO.github.io/CALCULO-DE-HORAS/checar.html`.
5. **Programa en la computadora.** Copia `procesar_celular.py` y `ejecutar_celular.bat` a la carpeta donde ya tienes `firebase-credenciales.json` (la misma de sync_checador.py) y dale doble clic a `ejecutar_celular.bat`. Debe quedar abierto en una computadora prendida en horario de trabajo (cada minuto revisa lo que llegó).
6. **Reglas de seguridad (al final).** Firebase > Firestore Database > Reglas: pega el contenido de `firestore.rules` (cambia `CORREO_ADMIN@TUEMPRESA.COM` por tu correo) y "Publicar". Con esto los trabajadores solo pueden mandar su checada; no pueden leer empleados, sueldos ni nada más.
7. **Comparte el enlace** con los trabajadores. En el celular: menú del navegador > "Agregar a pantalla de inicio".

## Notas
- La hora de la checada es la del **servidor**, no la del celular.
- La app solo deja checar dentro de la zona y con GPS de ±150 m o mejor. Las checadas fuera de zona, de números inexistentes o duplicadas (menos de 1 minuto) se guardan en `bm160sync_rechazadas` con el motivo.
- El GPS se puede engañar con apps de ubicación falsa: por eso se pide la selfie. Revisa las fotos en Checadas de Hoy > "Checadas por celular de hoy".
- Cada checada gasta unas 3 escrituras y la foto pesa ~20 KB en Firestore. Con ~100 trabajadores y 4 checadas al día cabe en el plan gratuito, pero las fotos se acumulan; conviene borrarlas cada cierto tiempo.
- Avisa a tus trabajadores que se guarda su ubicación al checar y su foto (aviso de privacidad / consentimiento).
