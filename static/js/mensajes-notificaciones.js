(() => {
    let consultando = false;
    let contextoAudio = null;
    let pushSubscriptionActiva = false;
    let configPush = null;
    const ultimoIdPorTag = new Map();

    function prepararAudio() {
        if (!contextoAudio) {
            const AudioContext = window.AudioContext || window.webkitAudioContext;
            if (!AudioContext) return;
            contextoAudio = new AudioContext();
        }
        if (contextoAudio.state === 'suspended') {
            contextoAudio.resume().catch(error => {
                console.error('No se pudo activar el sonido de mensajes.', error);
            });
        }
    }

    function reproducirSonido() {
        prepararAudio();
        if (!contextoAudio || contextoAudio.state !== 'running') return;

        const ahora = contextoAudio.currentTime;
        const golpe = contextoAudio.createOscillator();
        const volumen = contextoAudio.createGain();
        const impacto = contextoAudio.createOscillator();
        const volumenImpacto = contextoAudio.createGain();
        golpe.type = 'triangle';
        golpe.frequency.setValueAtTime(190, ahora);
        golpe.frequency.exponentialRampToValueAtTime(55, ahora + 0.13);
        volumen.gain.setValueAtTime(0.95, ahora);
        volumen.gain.exponentialRampToValueAtTime(0.001, ahora + 0.15);
        golpe.connect(volumen);
        volumen.connect(contextoAudio.destination);
        golpe.start(ahora);
        golpe.stop(ahora + 0.16);

        impacto.type = 'square';
        impacto.frequency.setValueAtTime(900, ahora);
        impacto.frequency.exponentialRampToValueAtTime(320, ahora + 0.035);
        volumenImpacto.gain.setValueAtTime(0.2, ahora);
        volumenImpacto.gain.exponentialRampToValueAtTime(0.001, ahora + 0.045);
        impacto.connect(volumenImpacto);
        volumenImpacto.connect(contextoAudio.destination);
        impacto.start(ahora);
        impacto.stop(ahora + 0.05);
    }

    async function cerrarNotificacionesLeidas(registro, tagsActivos) {
        const notificaciones = await registro.getNotifications();
        notificaciones.forEach(notificacion => {
            if (
                notificacion.tag.startsWith('miobra-chat-')
                && !tagsActivos.has(notificacion.tag)
            ) {
                notificacion.close();
            }
        });
    }

    async function obtenerConfigPush() {
        const respuesta = await fetch('/api/push/config');
        if (!respuesta.ok) {
            throw new Error(`No se pudo consultar Web Push (${respuesta.status}).`);
        }
        configPush = await respuesta.json();
        return configPush;
    }

    function convertirClavePublica(clave) {
        const base64 = clave.replace(/-/g, '+').replace(/_/g, '/');
        const binario = window.atob(base64 + '='.repeat((4 - base64.length % 4) % 4));
        return Uint8Array.from(binario, caracter => caracter.charCodeAt(0));
    }

    async function guardarSuscripcion(suscripcion) {
        const respuesta = await fetch('/api/push/suscripcion', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
            },
            body: JSON.stringify(suscripcion)
        });
        if (!respuesta.ok) {
            throw new Error(`No se pudo guardar la suscripción (${respuesta.status}).`);
        }
    }

    async function consultarMensajesNoLeidos() {
        if (consultando) return;
        consultando = true;
        try {
            const respuesta = await fetch('/api/mensajes/no_leidos');
            if (!respuesta.ok) {
                throw new Error(`No se pudieron consultar mensajes (${respuesta.status}).`);
            }
            const mensajes = await respuesta.json();
            const totalNoLeidos = mensajes.reduce(
                (total, mensaje) => total + mensaje.cantidad,
                0
            );
            const mensajesPorChat = new Map(
                mensajes.map(mensaje => [mensaje.url, mensaje.cantidad])
            );
            document.querySelectorAll('[data-total-mensajes]').forEach(badge => {
                badge.textContent = totalNoLeidos;
                badge.hidden = totalNoLeidos === 0;
            });
            document.querySelectorAll('.chat-item').forEach(chat => {
                const badge = chat.querySelector('[data-unread-chat-badge]');
                if (!badge) return;
                const cantidad = mensajesPorChat.get(chat.getAttribute('href')) || 0;
                badge.textContent = cantidad;
                badge.hidden = cantidad === 0;
            });
            document.querySelectorAll('a[href="/chats"]').forEach(link => {
                link.setAttribute(
                    'aria-label',
                    totalNoLeidos
                        ? `Chats, ${totalNoLeidos} mensajes sin leer`
                        : 'Chats'
                );
            });
            let registro = null;
            if (
                'Notification' in window
                && Notification.permission === 'granted'
                && 'serviceWorker' in navigator
            ) {
                try {
                    registro = await navigator.serviceWorker.ready;
                    if (registro.pushManager) {
                        pushSubscriptionActiva = Boolean(
                            await registro.pushManager.getSubscription()
                        );
                    }
                } catch (error) {
                    console.error('No se pudo acceder al service worker para notificar.', error);
                }
            }
            const tagsActivos = new Set(mensajes.map(mensaje => mensaje.tag));

            for (const mensaje of mensajes) {
                const idAnterior = ultimoIdPorTag.get(mensaje.tag);
                const esNuevo = idAnterior !== undefined && mensaje.id > idAnterior;
                ultimoIdPorTag.set(mensaje.tag, mensaje.id);

                const chatAbierto = window.location.pathname === mensaje.url;
                if (esNuevo && !chatAbierto) reproducirSonido();

                if (
                    registro
                    && 'Notification' in window
                    && Notification.permission === 'granted'
                    && !pushSubscriptionActiva
                    && !chatAbierto
                ) {
                    await registro.showNotification(
                        `Nuevo mensaje de ${mensaje.remitente}`,
                        {
                            body: `${mensaje.contenido.slice(0, 160)}${mensaje.contenido.length > 160
                                ? '...'
                                : ''}${mensaje.cantidad > 1
                                ? ` (${mensaje.cantidad} mensajes sin leer)`
                                : ''}`,
                            icon: '/static/icon-192.png',
                            badge: '/static/icon-192.png',
                            tag: mensaje.tag,
                            renotify: esNuevo,
                            vibrate: [250, 100, 250],
                            data: {url: mensaje.url}
                        }
                    );
                }
            }

            if (registro) {
                await cerrarNotificacionesLeidas(registro, tagsActivos);
            }
        } catch (error) {
            console.error('No se pudieron actualizar las notificaciones de mensajes.', error);
        } finally {
            consultando = false;
        }
    }

    async function actualizarBotonNotificaciones() {
        const boton = document.getElementById('activar-notificaciones');
        if (!boton || !('Notification' in window)) {
            if (boton) boton.hidden = true;
            return;
        }

        if (Notification.permission === 'granted') {
            try {
                const config = configPush || await obtenerConfigPush();
                if (!config.enabled) {
                    boton.textContent = 'Avisos activos mientras MiObra está abierta';
                    boton.disabled = true;
                    boton.title = 'El administrador debe configurar Web Push para avisos con la app cerrada.';
                    return;
                }
                if (!('PushManager' in window)) {
                    boton.textContent = 'Notificaciones no compatibles';
                    boton.disabled = true;
                    return;
                }
                const registro = await navigator.serviceWorker.ready;
                const suscripcion = await registro.pushManager.getSubscription();
                pushSubscriptionActiva = Boolean(suscripcion);
                if (suscripcion) {
                    await guardarSuscripcion(suscripcion);
                    boton.innerHTML = '<i class="bi bi-bell-fill"></i> Notificaciones activadas';
                    boton.disabled = true;
                } else {
                    boton.textContent = 'Activar avisos aunque cierre MiObra';
                    boton.disabled = false;
                }
            } catch (error) {
                console.error('No se pudo preparar Web Push.', error);
                boton.textContent = 'Reintentar activación';
                boton.disabled = false;
            }
        } else if (Notification.permission === 'denied') {
            boton.textContent = 'Notificaciones bloqueadas';
            boton.disabled = true;
            boton.title = 'Permite las notificaciones desde la configuración del navegador.';
        } else {
            boton.textContent = 'Activar notificaciones';
            boton.disabled = false;
        }
    }

    document.addEventListener('pointerdown', prepararAudio, {once: true});
    document.addEventListener('keydown', prepararAudio, {once: true});
    document.getElementById('activar-notificaciones')?.addEventListener('click', async event => {
        const boton = event.currentTarget;
        prepararAudio();
        if (!('Notification' in window)) {
            boton.hidden = true;
            return;
        }

        try {
            const permiso = Notification.permission === 'granted'
                ? 'granted'
                : await Notification.requestPermission();
            if (permiso !== 'granted') {
                await actualizarBotonNotificaciones();
                return;
            }
            const config = configPush || await obtenerConfigPush();
            if (!config.enabled) {
                await actualizarBotonNotificaciones();
                await consultarMensajesNoLeidos();
                return;
            }
            if (!('PushManager' in window)) {
                throw new Error('Este navegador no es compatible con Web Push.');
            }
            const registro = await navigator.serviceWorker.ready;
            let suscripcion = await registro.pushManager.getSubscription();
            if (!suscripcion) {
                suscripcion = await registro.pushManager.subscribe({
                    userVisibleOnly: true,
                    applicationServerKey: convertirClavePublica(config.public_key)
                });
            }
            await guardarSuscripcion(suscripcion);
            pushSubscriptionActiva = true;
            await actualizarBotonNotificaciones();
            await consultarMensajesNoLeidos();
        } catch (error) {
            console.error('No se pudo solicitar permiso para notificaciones.', error);
            window.alert(
                'No se pudo activar la notificación en segundo plano. Verifica que MiObra esté instalada y que las notificaciones estén permitidas en el celular.'
            );
        }
    });

    if ('Notification' in window && Notification.permission === 'granted') {
        consultarMensajesNoLeidos();
    }
    window.setInterval(consultarMensajesNoLeidos, 4000);
    actualizarBotonNotificaciones();

    window.MiObraMessages = {playSound: reproducirSonido};
})();
