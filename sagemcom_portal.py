import socket
import subprocess
import time
from flask import Flask, render_template_string, request, jsonify

app = Flask(__name__)

# --- DIRECCIÓN IP BASE DEL SERVIDOR PRINCIPAL ---
SERVER_IP = "192.168.35.9"

# --- DEFINICIÓN DE SERVICIOS Y NODOS DE RED SAGEMCOM ---
# Nota: el campo "id" ya no se usa para el DOM (se usa loop.index en la plantilla),
# así que puede repetirse sin romper el estado de las tarjetas.
SERVICES = [
    {
        "id": "acs-ipv4",
        "name": "Servidor ACS IPv4 TR-069",
        "host": SERVER_IP,
        "port": 9034,
        "url": f"http://{SERVER_IP}:9034",
        "icon": "bi-router-fill",
        "color": "primary",
        "user": None,
        "pass": None,
        "description": "IPv4 Gestión, provisión, informes y Connection Request de CPEs bajo protocolo TR-069/CWMP."
    },
    {
        "id": "acs-ipv6",
        "name": "Servidor ACS IPv6 TR-069",
        "host": SERVER_IP,
        "port": 9002,
        "url": f"http://{SERVER_IP}:9002",
        "icon": "bi-router-fill",
        "color": "primary",
        "user": None,
        "pass": None,
        "description": "IPv6 Gestión, provisión, informes y Connection Request de CPEs bajo protocolo TR-069/CWMP."
    },
    {
        "id": "acs-tree",
        "name": "TR69 Nodos Tree",
        "host": SERVER_IP,
        "port": 9003,
        "url": f"http://{SERVER_IP}:9003",
        "icon": "bi-router-fill",
        "color": "primary",
        "user": None,
        "pass": None,
        "description": "TR69 Nodos Tree"
    },
    {
        "id": "monitoreo",
        "name": "Monitoreo de CPE",
        "host": SERVER_IP,
        "port": 9035,
        "url": f"http://{SERVER_IP}:9035",
        "icon": "bi-activity",
        "color": "success",
        "user": None,
        "pass": None,
        "description": "Telemetría en tiempo real, salud de red, métricas Wi-Fi, DOCSIS, SNMP y estado de línea."
    },
    {
        "id": "auditoria",
        "name": "Suite de Auditoría v4.0",
        "host": SERVER_IP,
        "port": 9036,
        "url": f"http://{SERVER_IP}:9036/",
        "icon": "bi-shield-lock-fill",
        "color": "info",
        "user": None,
        "pass": None,
        "description": "Escaneo 1-65535, fuerza bruta SNMP, prueba Open Resolver DNS, TR-069 y auditoría de backups."
    },
    {
        "id": "firmware",
        "name": "Servidor de Firmware",
        "host": SERVER_IP,
        "port": 80,
        "url": f"http://{SERVER_IP}/fw/",
        "icon": "bi-file-earmark-binary-fill",
        "color": "warning",
        "user": None,
        "pass": None,
        "description": "Repositorio central de imágenes binarias (.bin, .img), notas de versión y archivos de actualización."
    },
    {
        "id": "cmts",
        "name": "CMTS (Listado Cable Modems)",
        "host": "192.168.35.4",
        "port": 80,
        "url": "http://192.168.35.4/pages/CmList/CmList.html",
        "icon": "bi-hdd-rack-fill",
        "color": "danger",
        "user": "admin",
        "pass": "admin",
        "description": "Monitoreo de estado DOCSIS, potencias Rx/Tx, SNR y listado de Cable Modems conectados."
    },
    {
        "id": "olt",
        "name": "OLT GPON",
        "host": "192.168.35.10",
        "port": 443,
        "url": "https://192.168.35.10",
        "icon": "bi-ethernet",
        "color": "secondary",
        "user": "sagemcom",
        "pass": "sagemcom",
        "description": "Gestión de ONTs/ONUs, enlaces ópticos de fibra GPON, perfiles de tráfico y VLANs."
    },
    {
        "id": "mikrotik",
        "name": "Router Principal MikroTik",
        "host": "192.168.35.1",
        "port": 80,
        "url": "http://192.168.35.1/webfig/#IP:DHCP_Server.Leases",
        "icon": "bi-diagram-3-fill",
        "color": "light",
        "user": "admin",
        "pass": "$agem001",
        "description": "CCR2004 WebFig: DHCP Server Leases, mapeo de IPs/MACs activas y control general de red."
    },
    {
        "id": "provisioner",
        "name": "Aprovisionador DOCSIS & eMTA",
        "host": SERVER_IP,
        "port": 9037,
        "url": f"http://{SERVER_IP}:9037",
        "icon": "bi-cpu-fill",
        "color": "warning",
        "user": None,
        "pass": None,
        "description": "Gestor grafico de reservaciones DHCP (MAC/IP), compilador DOCSIS (docsis -p) y repositorio TFTP."
    },
    {
        "id": "ssh-log",
        "name": "SSH LOG",
        "host": SERVER_IP,
        "port": 9001,
        "url": f"http://{SERVER_IP}:9001",
        "icon": "bi-cpu-fill",
        "color": "primary",
        "user": None,
        "pass": None,
        "description": "Monitor SSH de logs con palabras claves"
    },
    {
        "id": "exploit",
        "name": "Nmap y Exploit",
        "host": SERVER_IP,
        "port": 9039,
        "url": f"http://{SERVER_IP}:9039",
        "icon": "bi-cpu-fill",
        "color": "warning",
        "user": None,
        "pass": None,
        "description": "Nmap Puertos y Exploit"
    },
    {
        "id": "ia",
        "name": "Ollama IA",
        "host": SERVER_IP,
        "port": 3001,
        "url": f"http://{SERVER_IP}:3001",
        "icon": "bi-cpu-fill",
        "color": "primary",
        "user": None,
        "pass": None,
        "description": "Ollama IA"
    }
]

# --- PLANTILLA HTML5 / BOOTSTRAP 5 / MATRIX NEON THEME ---
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Sagemcom - Hub Central de Laboratorio</title>
    <!-- Bootstrap 5 CSS & Icons -->
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css">
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.0/font/bootstrap-icons.css">
    <style>
        body {
            /* Fondo transparente para dejar ver el canvas de Matrix */
            background-color: transparent !important;
            color: #e2e8f0;
            min-height: 100vh;
            font-family: 'Courier New', Courier, monospace;
            overflow-x: hidden;
        }

        /* Lluvia Matrix Background */
        #matrixCanvas {
            position: fixed;
            top: 0;
            left: 0;
            width: 100vw;
            height: 100vh;
            z-index: -1;
            background: #000;
        }

        /* Envoltura para darle oscuridad y contraste sobre la lluvia matrix */
        .main-wrapper {
            background: rgba(0, 0, 0, 0.65);
            min-height: 100vh;
            width: 100%;
        }

        /* Títulos iluminados */
        .neon-title {
            color: #0f0;
            text-shadow: 0 0 10px #0f0, 0 0 20px #0f0;
            letter-spacing: 2px;
        }

        .navbar-brand-custom {
            font-weight: 900;
            letter-spacing: 2px;
            color: #0f0;
            text-shadow: 0 0 8px #0f0;
            font-size: 1.6rem;
        }

        /* Animación continua de flotación para tarjetas */
        @keyframes float {
            0% { transform: translateY(0px); }
            50% { transform: translateY(-8px); }
            100% { transform: translateY(0px); }
        }

        .card-tool {
            background: rgba(0, 15, 0, 0.75);
            border: 1px solid rgba(0, 255, 0, 0.4);
            border-radius: 12px;
            backdrop-filter: blur(6px);
            transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
            animation: float 6s ease-in-out infinite;
            box-shadow: 0 0 15px rgba(0, 255, 0, 0.15);
        }

        /* Desfase de animación para que no todas floten al mismo tiempo */
        .card-tool:nth-child(even) { animation-delay: 1.5s; }
        .card-tool:nth-child(3n) { animation-delay: 3s; }

        .card-tool:hover {
            transform: scale(1.03) translateY(-10px);
            border-color: #0f0;
            box-shadow: 0 0 25px rgba(0, 255, 0, 0.6);
            z-index: 10;
        }

        .icon-box {
            width: 55px;
            height: 55px;
            border-radius: 12px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.8rem;
            text-shadow: 0 0 8px currentColor;
        }

        /* Puntos de estado LED brillantes */
        .status-dot {
            height: 12px;
            width: 12px;
            border-radius: 50%;
            display: inline-block;
            margin-right: 8px;
        }
        .dot-checking { background-color: #f59e0b; box-shadow: 0 0 12px #f59e0b, 0 0 20px #f59e0b; }
        .dot-online { background-color: #10b981; box-shadow: 0 0 12px #10b981, 0 0 20px #10b981; }
        .dot-offline { background-color: #ef4444; box-shadow: 0 0 12px #ef4444, 0 0 20px #ef4444; }

        /* EFECTOS NEÓN EXTREMOS PARA LOS ENLACES/BOTONES */
        .btn-outline-primary { color: #0ff; border-color: #0ff; box-shadow: 0 0 10px #0ff, inset 0 0 5px #0ff; text-shadow: 0 0 5px #0ff; }
        .btn-outline-primary:hover { background: #0ff; color: #000; box-shadow: 0 0 25px #0ff, inset 0 0 15px #0ff; text-shadow: none; font-weight: bold; }

        .btn-outline-success { color: #0f0; border-color: #0f0; box-shadow: 0 0 10px #0f0, inset 0 0 5px #0f0; text-shadow: 0 0 5px #0f0; }
        .btn-outline-success:hover { background: #0f0; color: #000; box-shadow: 0 0 25px #0f0, inset 0 0 15px #0f0; text-shadow: none; font-weight: bold; }

        .btn-outline-warning { color: #ff0; border-color: #ff0; box-shadow: 0 0 10px #ff0, inset 0 0 5px #ff0; text-shadow: 0 0 5px #ff0; }
        .btn-outline-warning:hover { background: #ff0; color: #000; box-shadow: 0 0 25px #ff0, inset 0 0 15px #ff0; text-shadow: none; font-weight: bold; }

        .btn-outline-danger { color: #f00; border-color: #f00; box-shadow: 0 0 10px #f00, inset 0 0 5px #f00; text-shadow: 0 0 5px #f00; }
        .btn-outline-danger:hover { background: #f00; color: #000; box-shadow: 0 0 25px #f00, inset 0 0 15px #f00; text-shadow: none; font-weight: bold; }

        .btn-outline-info { color: #0cc; border-color: #0cc; box-shadow: 0 0 10px #0cc, inset 0 0 5px #0cc; text-shadow: 0 0 5px #0cc; }
        .btn-outline-info:hover { background: #0cc; color: #000; box-shadow: 0 0 25px #0cc, inset 0 0 15px #0cc; text-shadow: none; font-weight: bold; }

        .btn-outline-secondary, .btn-outline-light { color: #fff; border-color: #fff; box-shadow: 0 0 10px #fff, inset 0 0 5px #fff; text-shadow: 0 0 5px #fff; }
        .btn-outline-secondary:hover, .btn-outline-light:hover { background: #fff; color: #000; box-shadow: 0 0 25px #fff, inset 0 0 15px #fff; text-shadow: none; font-weight: bold; }

        /* Botones de IP Rápidos Iluminados */
        .quick-ip-btn {
            background: rgba(0, 20, 0, 0.8);
            border: 1px solid #0f0;
            color: #0f0;
            text-shadow: 0 0 5px #0f0;
            box-shadow: 0 0 8px rgba(0,255,0,0.4);
            transition: all 0.3s ease;
        }
        .quick-ip-btn:hover {
            background: #0f0;
            color: #000;
            box-shadow: 0 0 20px #0f0, inset 0 0 10px #0f0;
            text-shadow: none;
            transform: scale(1.05);
            font-weight: bold;
        }

        .cred-badge {
            background: rgba(0, 10, 0, 0.9);
            border: 1px dashed #0f0;
            box-shadow: inset 0 0 5px rgba(0,255,0,0.3);
            font-size: 0.8rem;
            color: #0f0 !important;
        }

        .form-control:focus {
            background-color: #000;
            border-color: #0f0;
            color: #0f0;
            box-shadow: 0 0 15px rgba(0,255,0,0.5);
        }
    </style>
</head>
<body>

    <!-- SCRIPT DE MATRIX RAIN BACKGROUND -->
    <canvas id="matrixCanvas"></canvas>
    <script>
        const canvas = document.getElementById('matrixCanvas');
        const ctx = canvas.getContext('2d');
        canvas.width = window.innerWidth;
        canvas.height = window.innerHeight;
        const matrixChars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@#$%^&*()ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ'.split('');
        const fontSize = 16;
        const columns = canvas.width / fontSize;
        const drops = [];
        for (let x = 0; x < columns; x++) drops[x] = 1;

        function drawMatrix() {
            ctx.fillStyle = 'rgba(0, 0, 0, 0.05)';
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.fillStyle = '#0F0';
            ctx.font = fontSize + 'px monospace';

            for (let i = 0; i < drops.length; i++) {
                const text = matrixChars[Math.floor(Math.random() * matrixChars.length)];
                ctx.fillText(text, i * fontSize, drops[i] * fontSize);
                if (drops[i] * fontSize > canvas.height && Math.random() > 0.975) drops[i] = 0;
                drops[i]++;
            }
        }
        setInterval(drawMatrix, 35);
        window.addEventListener('resize', () => {
            canvas.width = window.innerWidth;
            canvas.height = window.innerHeight;
        });
    </script>

    <div class="main-wrapper d-flex flex-column justify-content-between">

        <!-- NAVBAR SUPERIOR -->
        <nav class="navbar navbar-expand-lg navbar-dark bg-dark bg-opacity-75 border-bottom border-success px-4" style="box-shadow: 0 2px 15px rgba(0,255,0,0.2);">
            <div class="container-fluid">
                <a class="navbar-brand navbar-brand-custom d-flex align-items-center gap-2" href="#">
                    <i class="bi bi-cpu-fill text-success" style="text-shadow: 0 0 10px #0f0;"></i>
                    <span>SAGEMCOM</span>
                    <span class="badge bg-success text-dark fs-6 ms-2" style="box-shadow: 0 0 10px #0f0;">Lab Central</span>
                </a>
                <div class="d-flex align-items-center gap-3">
                    <span class="text-success small font-monospace d-none d-md-inline" style="text-shadow: 0 0 5px #0f0;">
                        <i class="bi bi-hdd-network me-1"></i>Server: {{ server_ip }}
                    </span>

                    <!-- BARRAS DE USO DE CPU Y RAM (MODIFICADAS A ROJO BRILLANTE PARA MÁXIMA VISIBILIDAD) -->
                    <div class="d-none d-lg-flex align-items-center gap-3 font-monospace small px-3 py-1 bg-black bg-opacity-75 border border-danger rounded" style="box-shadow: 0 0 12px rgba(255,0,0,0.5);">
                        <div style="width: 100px;">
                            <div class="d-flex justify-content-between text-danger fw-bold" style="font-size: 0.75rem; text-shadow: 0 0 5px #f00;">
                                <span>CPU</span><span id="cpuText">0%</span>
                            </div>
                            <div class="progress bg-dark border border-danger" style="height: 7px; box-shadow: inset 0 0 3px #f00;">
                                <div id="cpuBar" class="progress-bar bg-danger" role="progressbar" style="width: 0%; box-shadow: 0 0 10px #f00;"></div>
                            </div>
                        </div>
                        <div style="width: 100px;">
                            <div class="d-flex justify-content-between text-danger fw-bold" style="font-size: 0.75rem; text-shadow: 0 0 5px #f00;">
                                <span>RAM</span><span id="ramText">0%</span>
                            </div>
                            <div class="progress bg-dark border border-danger" style="height: 7px; box-shadow: inset 0 0 3px #f00;">
                                <div id="ramBar" class="progress-bar bg-danger" role="progressbar" style="width: 0%; box-shadow: 0 0 10px #f00;"></div>
                            </div>
                        </div>
                    </div>

                    <!-- BOTÓN DE REBOOT AL SERVIDOR -->
                    <button onclick="triggerReboot()" class="btn btn-sm btn-outline-danger fw-bold px-3 py-1 font-monospace d-flex align-items-center gap-1" title="Reiniciar Servidor (Reboot)">
                        <i class="bi bi-power"></i> REBOOT
                    </button>

                    <span class="badge bg-dark border border-success text-success font-monospace px-3 py-2" id="liveClock" style="box-shadow: inset 0 0 5px #0f0, 0 0 8px #0f0;">
                        00:00:00
                    </span>
                </div>
            </div>
        </nav>

        <!-- CONTENIDO PRINCIPAL -->
        <div class="container my-5" style="max-width: 1300px;">

            <!-- ENCABEZADO -->
            <div class="text-center mb-5">
                <h1 class="fw-bold display-5 mb-2 neon-title">Plataforma Unificada de Pruebas & Homologación</h1>
                <p class="text-success lead fs-6 font-monospace" style="text-shadow: 0 0 5px rgba(0,255,0,0.5);">
                    >_ Acceso centralizado a servidores TR-069, telemétrica de CPEs, CMTS, OLT, MikroTik Router y auditorías.
                </p>
            </div>

            <!-- TARJETAS DE HERRAMIENTAS Y NODOS DE RED -->
            <div class="row g-4 mb-5">
                {% for s in services %}
                <div class="col-md-6 col-lg-4">
                    <div class="card card-tool h-100 p-3 d-flex flex-column justify-content-between">
                        <div>
                            <div class="d-flex justify-content-between align-items-start mb-3">
                                <div class="icon-box border border-{{ s.color }} text-{{ s.color }}" style="box-shadow: 0 0 15px currentColor, inset 0 0 10px currentColor; background: rgba(0,0,0,0.5);">
                                    <i class="bi {{ s.icon }}"></i>
                                </div>
                                <span class="badge bg-dark border border-secondary px-2 py-1 font-monospace" id="status-badge-{{ loop.index }}">
                                    <span class="status-dot dot-checking" id="dot-{{ loop.index }}"></span>
                                    <span id="text-{{ loop.index }}">Verificando...</span>
                                </span>
                            </div>
                            <h5 class="fw-bold text-white mb-1" style="text-shadow: 0 0 5px #fff;">{{ s.name }}</h5>
                            <p class="text-light small mb-2" style="opacity: 0.8;">{{ s.description }}</p>

                            <!-- CREDENCIALES DE ACCESO EN CASO DE EXISTIR -->
                            {% if s.user %}
                            <div class="cred-badge p-2 rounded mb-3 font-monospace d-flex justify-content-between align-items-center">
                                <span><i class="bi bi-person-fill text-success me-1"></i><strong>{{ s.user }}</strong></span>
                                <span><i class="bi bi-key-fill text-success me-1"></i><strong>{{ s.pass }}</strong></span>
                            </div>
                            {% endif %}
                        </div>
                        <div>
                            <hr class="border-success opacity-50 my-2" style="box-shadow: 0 0 5px #0f0;">
                            <div class="d-flex justify-content-between align-items-center">
                                <span class="text-info font-monospace small" style="text-shadow: 0 0 5px #0ff;"><i class="bi bi-hdd-stack me-1"></i>{{ s.host }}:{{ s.port }}</span>
                                <a href="{{ s.url }}" target="_blank" class="btn btn-sm btn-outline-{{ s.color }} fw-bold px-3">
                                    Abrir <i class="bi bi-box-arrow-up-right ms-1"></i>
                                </a>
                            </div>
                        </div>
                    </div>
                </div>
                {% endfor %}
            </div>

            <!-- PANEL DE UTILIDADES Y ACCESOS RÁPIDOS -->
            <div class="row g-4 pb-5">

                <!-- ACCESO RÁPIDO A CPEs -->
                <div class="col-md-7">
                    <div class="card card-tool p-4 h-100">
                        <h5 class="fw-bold text-success mb-3" style="text-shadow: 0 0 8px #0f0;"><i class="bi bi-router me-2"></i>Gateways de Prueba LAN / DOCSIS</h5>
                        <p class="text-light small mb-3">Puertas de enlace predeterminadas para ingresar a la GUI local de los módems/routers en prueba:</p>
                        <div class="d-flex flex-wrap gap-2">
                            <a href="http://192.168.1.1" target="_blank" class="btn quick-ip-btn btn-sm font-monospace">🔗 192.168.1.1 (LAN Standard)</a>
                            <a href="http://192.168.0.1" target="_blank" class="btn quick-ip-btn btn-sm font-monospace">🔗 192.168.0.1 (DOCSIS Default)</a>
                            <a href="http://192.168.100.1" target="_blank" class="btn quick-ip-btn btn-sm font-monospace">🔗 192.168.100.1 (CableModem Status)</a>
                            <a href="http://192.168.35.1" target="_blank" class="btn quick-ip-btn btn-sm font-monospace">🔗 192.168.35.1 (Lab Gateway)</a>
                        </div>
                    </div>
                </div>

                <!-- TEST DE PING RÁPIDO -->
                <div class="col-md-5">
                    <div class="card card-tool p-4 h-100">
                        <h5 class="fw-bold text-info mb-2" style="text-shadow: 0 0 8px #0ff;"><i class="bi bi-terminal me-2"></i>Ping de Conectividad Rápido</h5>
                        <p class="text-light small mb-3">Comprueba respuesta ICMP hacia cualquier dispositivo del laboratorio:</p>
                        <form id="pingForm" class="input-group">
                            <input type="text" id="pingIp" class="form-control bg-dark text-success border-success font-monospace" placeholder="Ej: 192.168.35.4" required>
                            <button type="submit" class="btn btn-outline-info fw-bold">Probar</button>
                        </form>
                        <div id="pingResult" class="mt-3 font-monospace small text-warning" style="display: none; text-shadow: 0 0 5px currentColor;"></div>
                    </div>
                </div>

            </div>

        </div>

        <!-- FOOTER -->
        <footer class="text-center py-3 border-top border-success bg-dark bg-opacity-75 text-success font-monospace small" style="box-shadow: 0 -2px 15px rgba(0,255,0,0.2); text-shadow: 0 0 5px #0f0;">
            >_ Sagemcom Broadband Lab Hub &copy; 2026 — Plataforma Unificada de Homologación & Telemetría
        </footer>

    </div> <!-- FIN WRAPPER -->

    <!-- JS BOOTSTRAP Y LÓGICA DE MONITOREO EN TIEMPO REAL -->
    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script>
    <script>
        // Reloj en tiempo real
        function updateClock() {
            const now = new Date();
            document.getElementById('liveClock').textContent = now.toLocaleTimeString('es-MX');
        }
        setInterval(updateClock, 1000);
        updateClock();

        // Función para reiniciar el servidor Debian vía API
        function triggerReboot() {
            if (confirm("⚠️ ¿ESTÁS SEGURO DE REINICIAR EL SERVIDOR LINUX? El sistema se apagará y reiniciará inmediatamente.")) {
                fetch('/api/reboot', { method: 'POST' })
                    .then(res => res.json())
                    .then(data => {
                        alert(data.message || "Comando de reinicio enviado.");
                    })
                    .catch(() => {
                        alert("Se envió la orden de reinicio. El servidor se está reiniciando...");
                    });
            }
        }

        // Actualizar métricas de CPU y RAM del servidor Debian
        function updateSystemStats() {
            fetch('/api/system_stats')
                .then(res => res.json())
                .then(data => {
                    const cpu = data.cpu || 0;
                    const ram = data.ram || 0;

                    document.getElementById('cpuText').textContent = cpu + '%';
                    document.getElementById('cpuBar').style.width = cpu + '%';

                    document.getElementById('ramText').textContent = ram + '%';
                    document.getElementById('ramBar').style.width = ram + '%';
                })
                .catch(() => {});
        }
        setInterval(updateSystemStats, 2500);
        updateSystemStats();

        // Estado visual de una tarjeta
        function setStatus(id, state) {
            const dot = document.getElementById('dot-' + id);
            const text = document.getElementById('text-' + id);
            if (!dot || !text) return;

            if (state === 'online') {
                dot.className = "status-dot dot-online";
                text.textContent = "ONLINE";
                text.style.color = "#10b981";
                text.style.textShadow = "0 0 8px #10b981";
            } else if (state === 'offline') {
                dot.className = "status-dot dot-offline";
                text.textContent = "OFFLINE";
                text.style.color = "#ef4444";
                text.style.textShadow = "0 0 8px #ef4444";
            } else {
                dot.className = "status-dot dot-offline";
                text.textContent = "ERROR";
                text.style.color = "#f59e0b";
                text.style.textShadow = "0 0 8px #f59e0b";
            }
        }

        // Verificación de estado de los servicios (HealthCheck multihost/puerto)
        function checkServiceStatus(id, host, port) {
            const ctrl = new AbortController();
            const timer = setTimeout(() => ctrl.abort(), 5000);

            fetch('/api/check_port?host=' + encodeURIComponent(host) + '&port=' + port, { signal: ctrl.signal })
                .then(res => {
                    if (!res.ok) throw new Error('HTTP ' + res.status);
                    return res.json();
                })
                .then(data => setStatus(id, data.online ? 'online' : 'offline'))
                .catch(() => setStatus(id, 'error'))
                .finally(() => clearTimeout(timer));
        }

        // Ejecutar chequeo de estado de todos los equipos al cargar y cada 15 segundos
        function runAllStatusChecks() {
            {% for s in services %}
            checkServiceStatus('{{ loop.index }}', '{{ s.host }}', {{ s.port }});
            {% endfor %}
        }
        runAllStatusChecks();
        setInterval(runAllStatusChecks, 15000);

        // Lógica para prueba de Ping Rápido
        document.getElementById('pingForm').addEventListener('submit', function(e) {
            e.preventDefault();
            const ip = document.getElementById('pingIp').value.trim();
            const resDiv = document.getElementById('pingResult');
            resDiv.style.display = 'block';
            resDiv.className = 'mt-3 font-monospace small text-info';
            resDiv.textContent = '⏳ Enviando paquetes ICMP ping a ' + ip + '...';

            fetch('/api/ping?ip=' + encodeURIComponent(ip))
                .then(r => r.json())
                .then(data => {
                    if (data.success) {
                        resDiv.className = 'mt-3 font-monospace small text-success';
                        resDiv.textContent = '✅ ' + data.message;
                    } else {
                        resDiv.className = 'mt-3 font-monospace small text-danger';
                        resDiv.textContent = '❌ ' + data.message;
                    }
                })
                .catch(err => {
                    resDiv.className = 'mt-3 font-monospace small text-danger';
                    resDiv.textContent = 'Error al ejecutar la prueba de ping.';
                });
        });
    </script>
</body>
</html>
"""


# --- RUTAS Y APIS DEL SERVIDOR FLASK ---

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE, server_ip=SERVER_IP, services=SERVICES)


@app.route('/api/system_stats')
def api_system_stats():
    """Calcula y retorna el porcentaje de uso de CPU y RAM nativo de Linux (Debian)."""
    # 1. Calcular RAM usando /proc/meminfo
    mem_total = 0
    mem_available = 0
    try:
        with open('/proc/meminfo', 'r') as f:
            for line in f:
                if line.startswith('MemTotal:'):
                    mem_total = int(line.split()[1])
                elif line.startswith('MemAvailable:'):
                    mem_available = int(line.split()[1])
        ram_used = mem_total - mem_available
        ram_percent = round((ram_used / mem_total) * 100, 1) if mem_total > 0 else 0
    except Exception:
        ram_percent = 0

    # 2. Calcular CPU usando /proc/stat
    def read_cpu():
        with open('/proc/stat', 'r') as f:
            line = f.readline()
        fields = [float(x) for x in line.split()[1:]]
        idle = fields[3]
        total = sum(fields)
        return idle, total

    try:
        idle1, total1 = read_cpu()
        time.sleep(0.1)
        idle2, total2 = read_cpu()
        total_delta = total2 - total1
        idle_delta = idle2 - idle1
        cpu_percent = round(((total_delta - idle_delta) / total_delta) * 100, 1) if total_delta > 0 else 0
    except Exception:
        cpu_percent = 0

    return jsonify({"cpu": cpu_percent, "ram": ram_percent})


@app.route('/api/reboot', methods=['POST'])
def api_reboot():
    """Ejecuta el reinicio del servidor Debian mediante init 6 / reboot."""
    try:
        # Nota: Asegúrate de que el usuario que ejecuta el script Flask tenga permisos sudo sin password para reboot, o ejecútalo con privilegios adecuados.
        subprocess.Popen(["sudo", "reboot"])
        return jsonify({"success": True, "message": "Orden de reinicio enviada al servidor."})
    except Exception as e:
        try:
            subprocess.Popen(["sudo", "init", "6"])
            return jsonify({"success": True, "message": "Orden init 6 enviada al servidor."})
        except Exception as ex:
            return jsonify({"success": False, "message": f"Error al intentar reiniciar: {ex}"}), 500


@app.route('/api/check_port')
def api_check_port():
    """Verifica la conectividad TCP a cualquier IP/puerto de la red."""
    host = request.args.get('host', SERVER_IP).strip()
    port = request.args.get('port', type=int)

    if not port:
        return jsonify({"error": "Puerto invalido"}), 400

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1.2)
        result = sock.connect_ex((host, port))
        sock.close()
        return jsonify({"host": host, "port": port, "online": (result == 0)})
    except Exception:
        return jsonify({"host": host, "port": port, "online": False})


@app.route('/api/ping')
def api_ping():
    """Ejecuta un comando ping rápido hacia una IP objetivo."""
    ip = request.args.get('ip', '').strip()
    if not ip:
        return jsonify({"success": False, "message": "Dirección IP vacía"})

    try:
        cmd = ["ping", "-c", "1", "-W", "2", ip]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)

        if res.returncode == 0:
            return jsonify({"success": True, "message": f"El equipo {ip} responde correctamente."})
        else:
            return jsonify({"success": False, "message": f"Sin respuesta ICMP de {ip} (Host inalcanzable)."})
    except Exception as e:
        return jsonify({"success": False, "message": f"Error ejecutando ping: {e}"})


if __name__ == '__main__':
    print(f"🚀 Iniciando Portal Principal SAGEMCOM en puerto 9000 (http://{SERVER_IP}:9000)...")
    app.run(host='0.0.0.0', port=9000, debug=True)