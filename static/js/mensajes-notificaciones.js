(() => {
    let consultando = false;
    let contextoAudio = null;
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

    function actualizarBotonNotificaciones() {
        const boton = document.getElementById('activar-notificaciones');
        if (!boton || !('Notification' in window)) {
            if (boton) boton.hidden = true;
            return;
        }

        if (Notification.permission === 'granted') {
            boton.innerHTML = '<i class="bi bi-bell-fill"></i> Notificaciones activadas';
            boton.disabled = true;
        } else if (Notification.permission === 'denied') {
            boton.textContent = 'Notificaciones bloqueadas';
            boton.disabled = true;
            boton.title = 'Permite las notificaciones desde la configuración del navegador.';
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
            const permiso = await Notification.requestPermission();
            actualizarBotonNotificaciones();
            if (permiso === 'granted') await consultarMensajesNoLeidos();
        } catch (error) {
            console.error('No se pudo solicitar permiso para notificaciones.', error);
        }
    });

    if ('Notification' in window && Notification.permission === 'granted') {
        consultarMensajesNoLeidos();
    }
    window.setInterval(consultarMensajesNoLeidos, 4000);
    actualizarBotonNotificaciones();

    window.MiObraMessages = {playSound: reproducirSonido};
})();
