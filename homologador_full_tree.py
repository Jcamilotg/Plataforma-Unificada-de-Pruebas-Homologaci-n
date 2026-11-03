import os
import sys
import time
import sqlite3
import datetime
import threading
import json
import re
import csv
import io
from urllib.parse import urlparse
from flask import Flask, request, jsonify, render_template_string, Response
import requests
from requests.auth import HTTPDigestAuth

app = Flask(__name__)
DB_PATH = "homologador_tree.db"

# Segundos mínimos entre un Connection Request y el siguiente
MIN_INTERVAL = 1.5
# Segundos máximos de espera por la respuesta de un nodo
NODE_TIMEOUT = 15.0


# --- BASE DE DATOS SQLITE (CONCURRENCIA OPTIMIZADA) ---
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
    except Exception:
        pass
    return conn


def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.executescript("""
    CREATE TABLE IF NOT EXISTS devices (
        serial_number TEXT PRIMARY KEY,
        ip_address TEXT,
        connection_url TEXT,
        last_inform DATETIME
    );

    CREATE TABLE IF NOT EXISTS test_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial_number TEXT,
        root_node TEXT DEFAULT 'AUTO',
        status TEXT, -- 'INIT', 'GETTING_NAMES', 'TESTING_NODES', 'COMPLETED', 'FAILED', 'STOPPED'
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS test_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER,
        param_name TEXT,
        param_value TEXT,
        param_type TEXT DEFAULT 'UNKNOWN',
        writable TEXT DEFAULT 'RO', -- Nuevo campo para Lectura/Escritura (RW/RO)
        status TEXT, -- 'PENDING', 'IN_PROGRESS', 'OK', 'FAIL'
        req_start_time REAL,
        response_ms REAL,
        cmd_sent INTEGER DEFAULT 0
    );

    CREATE INDEX IF NOT EXISTS idx_results_run_status ON test_results (run_id, status);
    """)
    
    # Intentar agregar la columna si la base de datos ya existía de antes
    try:
        cursor.execute("ALTER TABLE test_results ADD COLUMN writable TEXT DEFAULT 'RO'")
    except sqlite3.OperationalError:
        pass # La columna ya existe
        
    conn.commit()
    conn.close()


init_db()


# --- FUNCIONES DE SOPORTE TR-069 ---
FAULT_RE = re.compile(r'<(?:[\w.-]+:)?Fault[\s>]')

def is_soap_fault(xml_str):
    return bool(FAULT_RE.search(xml_str))

def extract_serial(xml_str):
    m = re.search(r'<SerialNumber[^>]*>(.*?)</SerialNumber>', xml_str, re.DOTALL)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None

def parse_inform_url(xml_str):
    m = re.search(r'<Name>[^<]*ConnectionRequestURL</Name>\s*<Value[^>]*>(.*?)</Value>', xml_str, re.DOTALL)
    return m.group(1).strip() if m else None

def get_serial_by_ip(ip):
    conn = get_db()
    try:
        row = conn.execute("SELECT serial_number FROM devices WHERE ip_address=?", (ip,)).fetchone()
    finally:
        conn.close()
    return row['serial_number'] if row else None

def trigger_connection_request(url):
    try:
        requests.get(url, auth=HTTPDigestAuth('sagemcom', 'sagemcom'), timeout=3)
    except Exception:
        pass


# --- PLANTILLAS SOAP ---
def build_inform_response(xml_str):
    m = re.search(r'<cwmp:ID[^>]*>(.*?)</cwmp:ID>', xml_str, re.IGNORECASE)
    cwmp_id = m.group(1).strip() if m else "1"
    prefix_match = re.search(r'<([a-zA-Z0-9_-]+):Envelope', xml_str)
    soap_prefix = prefix_match.group(1) if prefix_match else "SOAP-ENV"

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<{soap_prefix}:Envelope xmlns:{soap_prefix}="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0">
   <{soap_prefix}:Header><cwmp:ID {soap_prefix}:mustUnderstand="1">{cwmp_id}</cwmp:ID></{soap_prefix}:Header>
   <{soap_prefix}:Body><cwmp:InformResponse><MaxEnvelopes>1</MaxEnvelopes></cwmp:InformResponse></{soap_prefix}:Body>
</{soap_prefix}:Envelope>"""


def build_get_parameter_names(path):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0">
   <SOAP-ENV:Header><cwmp:ID SOAP-ENV:mustUnderstand="1">100</cwmp:ID></SOAP-ENV:Header>
   <SOAP-ENV:Body>
      <cwmp:GetParameterNames>
         <ParameterPath>{path}</ParameterPath>
         <NextLevel>0</NextLevel>
      </cwmp:GetParameterNames>
   </SOAP-ENV:Body>
</SOAP-ENV:Envelope>"""


def build_get_parameter_values(param):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/">
   <SOAP-ENV:Header><cwmp:ID SOAP-ENV:mustUnderstand="1">101</cwmp:ID></SOAP-ENV:Header>
   <SOAP-ENV:Body>
      <cwmp:GetParameterValues>
         <ParameterNames SOAP-ENC:arrayType="xsd:string[1]">
            <string>{param}</string>
         </ParameterNames>
      </cwmp:GetParameterValues>
   </SOAP-ENV:Body>
</SOAP-ENV:Envelope>"""


# --- HILO ORQUESTADOR (ROBUSTO Y SIN BLOQUEOS) ---
def orchestrator_cycle(last_request_time):
    conn = get_db()
    try:
        cursor = conn.cursor()

        cursor.execute("""
            SELECT r.id, r.req_start_time
            FROM test_results r
            JOIN test_runs t ON t.id = r.run_id
            WHERE r.status='IN_PROGRESS' AND t.status='TESTING_NODES'
        """)
        now = time.time()
        for row in cursor.fetchall():
            if row['req_start_time'] is not None and (now - row['req_start_time']) > NODE_TIMEOUT:
                cursor.execute(
                    "UPDATE test_results SET status='FAIL', param_value='TIMEOUT (>15s)', "
                    "param_type='N/A', response_ms=? WHERE id=?",
                    (NODE_TIMEOUT * 1000, row['id'])
                )
                conn.commit()

        cursor.execute("SELECT id, serial_number FROM test_runs WHERE status='INIT'")
        for run in cursor.fetchall():
            cursor.execute("UPDATE test_runs SET status='GETTING_NAMES' WHERE id=?", (run['id'],))
            conn.commit()
            dev = cursor.execute("SELECT connection_url FROM devices WHERE serial_number=?", (run['serial_number'],)).fetchone()
            if dev and dev['connection_url']:
                threading.Thread(target=trigger_connection_request, args=(dev['connection_url'],)).start()

        cursor.execute("SELECT id, serial_number FROM test_runs WHERE status='TESTING_NODES'")
        runs = cursor.fetchall()

        for run in runs:
            in_prog = cursor.execute("SELECT id FROM test_results WHERE run_id=? AND status='IN_PROGRESS'", (run['id'],)).fetchone()

            if not in_prog:
                if time.time() - last_request_time < MIN_INTERVAL:
                    break

                next_p = cursor.execute("SELECT id FROM test_results WHERE run_id=? AND status='PENDING' ORDER BY id ASC LIMIT 1", (run['id'],)).fetchone()

                if next_p:
                    start_t = time.time()
                    last_request_time = start_t

                    cursor.execute("UPDATE test_results SET status='IN_PROGRESS', req_start_time=?, cmd_sent=0 WHERE id=?", (start_t, next_p['id']))
                    conn.commit()

                    dev = cursor.execute("SELECT connection_url FROM devices WHERE serial_number=?", (run['serial_number'],)).fetchone()
                    if dev and dev['connection_url']:
                        threading.Thread(target=trigger_connection_request, args=(dev['connection_url'],)).start()
                else:
                    cursor.execute("UPDATE test_runs SET status='COMPLETED' WHERE id=?", (run['id'],))
                    conn.commit()
    finally:
        conn.close()

    return last_request_time


def orchestrator_thread():
    last_request_time = 0
    while True:
        time.sleep(0.2)
        try:
            last_request_time = orchestrator_cycle(last_request_time)
        except Exception as e:
            print(f"Error en orquestador: {e}")


threading.Thread(target=orchestrator_thread, daemon=True).start()


# --- ENDPOINT TR-069 PRINCIPAL ---
@app.route('/TR069ACS', methods=['POST'])
def tr069_acs():
    raw_xml = request.data.decode('utf-8', errors='ignore')
    client_ip = request.remote_addr

    serial = extract_serial(raw_xml)
    if serial:
        conn = get_db()
        try:
            url = parse_inform_url(raw_xml)
            if url:
                conn.execute(
                    "INSERT OR REPLACE INTO devices (serial_number, ip_address, connection_url, last_inform) "
                    "VALUES (?, ?, ?, datetime('now', 'localtime'))",
                    (serial, client_ip, url))
            else:
                conn.execute(
                    "UPDATE devices SET ip_address=?, last_inform=datetime('now', 'localtime') WHERE serial_number=?",
                    (client_ip, serial))

            conn.execute("UPDATE test_runs SET root_node=? WHERE serial_number=? AND root_node='AUTO'",
                         ("InternetGatewayDevice." if "InternetGatewayDevice" in raw_xml else "Device.", serial))
            conn.commit()
        finally:
            conn.close()
    else:
        serial = get_serial_by_ip(client_ip)

    if "cwmp:Inform" in raw_xml or "<Inform>" in raw_xml:
        return Response(build_inform_response(raw_xml), content_type='text/xml')

    if "GetParameterNamesResponse" in raw_xml:
        # Extraemos las estructuras completas para poder leer el <Name> y el <Writable>
        structs = re.findall(r'<ParameterInfoStruct>(.*?)</ParameterInfoStruct>', raw_xml, re.DOTALL)
        
        if serial:
            conn = get_db()
            try:
                run = conn.execute("SELECT id FROM test_runs WHERE serial_number=? AND status='GETTING_NAMES'", (serial,)).fetchone()
                if run:
                    insert_data = []
                    for s in structs:
                        m_name = re.search(r'<Name[^>]*>(.*?)</Name>', s)
                        m_writ = re.search(r'<Writable[^>]*>(.*?)</Writable>', s)
                        
                        if m_name:
                            name = m_name.group(1).strip()
                            # Solo guardar si es un parámetro hoja (no termina en punto)
                            if not name.endswith('.'):
                                is_writable = "RW" if m_writ and m_writ.group(1).strip().lower() in ('true', '1') else "RO"
                                insert_data.append((run['id'], name, 'PENDING', 'UNKNOWN', is_writable))

                    if insert_data:
                        conn.executemany(
                            "INSERT INTO test_results (run_id, param_name, status, param_type, writable) VALUES (?, ?, ?, ?, ?)",
                            insert_data)
                    conn.execute("UPDATE test_runs SET status='TESTING_NODES' WHERE id=?", (run['id'],))
                    conn.commit()
            finally:
                conn.close()
        return Response(status=204)

    soap_fault = is_soap_fault(raw_xml)

    if "GetParameterValuesResponse" in raw_xml or soap_fault:
        if serial:
            conn = get_db()
            try:
                if soap_fault:
                    run_names = conn.execute("SELECT id FROM test_runs WHERE serial_number=? AND status='GETTING_NAMES'", (serial,)).fetchone()
                    if run_names:
                        conn.execute("UPDATE test_runs SET status='FAILED' WHERE id=?", (run_names['id'],))
                        conn.commit()

                run = conn.execute("SELECT id FROM test_runs WHERE serial_number=? AND status='TESTING_NODES'", (serial,)).fetchone()
                if run:
                    res = conn.execute("SELECT id, param_name, req_start_time FROM test_results WHERE run_id=? AND status='IN_PROGRESS'", (run['id'],)).fetchone()
                    if res:
                        status = 'OK'
                        value = ''
                        p_type = 'UNKNOWN'

                        if soap_fault:
                            status = 'FAIL'
                            code = re.search(r'<FaultCode[^>]*>(\d+)</FaultCode>', raw_xml)
                            msg = re.search(r'<FaultString[^>]*>(.*?)</FaultString>', raw_xml, re.DOTALL)
                            if code or msg:
                                value = f"{code.group(1) if code else ''} {msg.group(1).strip() if msg else ''}".strip()
                            else:
                                m_f = re.search(r'<faultstring[^>]*>(.*?)</faultstring>', raw_xml, re.DOTALL)
                                value = m_f.group(1).strip() if m_f else 'FAULT'
                            p_type = 'N/A'
                        else:
                            m_n = re.search(r'<Name[^>]*>(.*?)</Name>', raw_xml)
                            if m_n and m_n.group(1).strip() != res['param_name']:
                                return Response(status=204)

                            m_v = re.search(r'<Value([^>]*)>(.*?)</Value>', raw_xml, re.DOTALL)
                            if m_v:
                                attrs = m_v.group(1)
                                value = m_v.group(2).strip()
                                m_t = re.search(r'xsi:type="xsd:([^"]+)"', attrs)
                                if m_t:
                                    p_type = m_t.group(1)
                            else:
                                m_v_empty = re.search(r'<Value([^>]*)/>', raw_xml)
                                if m_v_empty:
                                    value = ""
                                    m_t = re.search(r'xsi:type="xsd:([^"]+)"', m_v_empty.group(1))
                                    if m_t:
                                        p_type = m_t.group(1)

                        elapsed = (time.time() - res['req_start_time']) * 1000
                        conn.execute(
                            "UPDATE test_results SET status=?, param_value=?, param_type=?, response_ms=? WHERE id=?",
                            (status, value, p_type, elapsed, res['id']))
                        conn.commit()
            finally:
                conn.close()
        return Response(status=204)

    if not raw_xml.strip() and serial:
        conn = get_db()
        try:
            run = conn.execute("SELECT id, status, root_node FROM test_runs WHERE serial_number=? AND status IN ('GETTING_NAMES', 'TESTING_NODES')", (serial,)).fetchone()
            if run:
                if run['status'] == 'GETTING_NAMES':
                    return Response(build_get_parameter_names(run['root_node']), content_type='text/xml')
                elif run['status'] == 'TESTING_NODES':
                    res = conn.execute("SELECT id, param_name FROM test_results WHERE run_id=? AND status='IN_PROGRESS' AND cmd_sent=0", (run['id'],)).fetchone()
                    if res:
                        conn.execute("UPDATE test_results SET cmd_sent=1 WHERE id=?", (res['id'],))
                        conn.commit()
                        return Response(build_get_parameter_values(res['param_name']), content_type='text/xml')
        finally:
            conn.close()

    return Response(status=204)


# --- API WEB Y UI ---
@app.route('/api/devices')
def api_devices():
    conn = get_db()
    try:
        devs = conn.execute("SELECT serial_number FROM devices").fetchall()
    finally:
        conn.close()
    return jsonify([d['serial_number'] for d in devs])


@app.route('/api/start_test', methods=['POST'])
def api_start_test():
    serial = request.json.get('serial')
    conn = get_db()
    try:
        conn.execute("UPDATE test_runs SET status='COMPLETED' WHERE serial_number=? AND status NOT IN ('COMPLETED', 'FAILED', 'STOPPED')", (serial,))
        cursor = conn.cursor()
        cursor.execute("INSERT INTO test_runs (serial_number, status) VALUES (?, 'INIT')", (serial,))
        run_id = cursor.lastrowid
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "success", "run_id": run_id})


@app.route('/api/stop_test', methods=['POST'])
def api_stop_test():
    run_id = request.json.get('run_id')
    conn = get_db()
    try:
        conn.execute("UPDATE test_runs SET status='STOPPED' WHERE id=?", (run_id,))
        conn.execute("UPDATE test_results SET status='FAIL', param_value='Detenido manualmente', param_type='N/A' WHERE run_id=? AND status IN ('PENDING', 'IN_PROGRESS')", (run_id,))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"status": "success", "message": "Auditoría detenida."})


@app.route('/api/delete_run', methods=['POST'])
def api_delete_run():
    run_id = request.json.get('run_id')
    conn = get_db()
    try:
        conn.execute("DELETE FROM test_results WHERE run_id=?", (run_id,))
        conn.execute("DELETE FROM test_runs WHERE id=?", (run_id,))
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()
    return jsonify({"status": "success", "message": "Auditoría eliminada."})


@app.route('/api/delete_cpe', methods=['POST'])
def api_delete_cpe():
    serial = request.json.get('serial')
    conn = get_db()
    try:
        # 1. Identificamos todas las pruebas (runs) del dispositivo
        runs = conn.execute("SELECT id FROM test_runs WHERE serial_number=?", (serial,)).fetchall()

        # 2. Borramos todos los resultados asociados a esas pruebas
        for run in runs:
            conn.execute("DELETE FROM test_results WHERE run_id=?", (run['id'],))

        # 3. Borramos el registro de las pruebas en sí
        conn.execute("DELETE FROM test_runs WHERE serial_number=?", (serial,))

        # 4. Borramos el dispositivo de la tabla principal
        conn.execute("DELETE FROM devices WHERE serial_number=?", (serial,))

        conn.commit()
        conn.execute("VACUUM")  # Compacta la base de datos para liberar el espacio físico
    finally:
        conn.close()
    return jsonify(
        {"status": "success", "message": f"El CPE {serial} y todos sus datos fueron eliminados correctamente."})


@app.route('/api/history/<serial>')
def api_history(serial):
    conn = get_db()
    try:
        runs = conn.execute("SELECT id, root_node, status, created_at FROM test_runs WHERE serial_number=? ORDER BY id DESC", (serial,)).fetchall()
        history_list = []
        for r in runs:
            stats = conn.execute("SELECT COUNT(*) as total, SUM(CASE WHEN status='OK' THEN 1 ELSE 0 END) as ok_count FROM test_results WHERE run_id=?", (r['id'],)).fetchone()
            history_list.append({
                "id": r['id'],
                "status": r['status'],
                "created_at": r['created_at'],
                "total": stats['total'] or 0,
                "ok": stats['ok_count'] or 0
            })
    finally:
        conn.close()
    return jsonify(history_list)


@app.route('/api/test_status/<int:run_id>')
def api_test_status(run_id):
    conn = get_db()
    try:
        run = conn.execute("SELECT * FROM test_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            return jsonify({"error": "No encontrado"}), 404

        stats = conn.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN status='OK' THEN 1 ELSE 0 END) as ok_count,
                SUM(CASE WHEN status='FAIL' THEN 1 ELSE 0 END) as fail_count,
                SUM(CASE WHEN status IN ('PENDING', 'IN_PROGRESS') THEN 1 ELSE 0 END) as pending_count,
                AVG(CASE WHEN status='OK' THEN response_ms ELSE NULL END) as avg_time
            FROM test_results WHERE run_id=?
        """, (run_id,)).fetchone()

        done_results = conn.execute("SELECT * FROM test_results WHERE run_id=? AND status IN ('OK', 'FAIL') ORDER BY id DESC LIMIT 50", (run_id,)).fetchall()
        in_progress_res = conn.execute("SELECT * FROM test_results WHERE run_id=? AND status='IN_PROGRESS' LIMIT 1", (run_id,)).fetchall()
    finally:
        conn.close()

    latest = list(in_progress_res) + list(done_results)

    return jsonify({
        "status": run['status'],
        "serial": run['serial_number'],
        "root": run['root_node'],
        "total": stats['total'] or 0,
        "ok": stats['ok_count'] or 0,
        "fail": stats['fail_count'] or 0,
        "pending": stats['pending_count'] or 0,
        "avg_ms": round(stats['avg_time'] or 0, 2),
        "latest_results": [dict(r) for r in latest]
    })


@app.route('/api/download_csv/<int:run_id>')
def download_csv(run_id):
    conn = get_db()
    try:
        results = conn.execute(
            "SELECT param_name, param_value, param_type, writable, response_ms, status "
            "FROM test_results WHERE run_id=? ORDER BY param_name",
            (run_id,)).fetchall()
    finally:
        conn.close()

    si = io.StringIO()
    si.write('\ufeff')
    cw = csv.writer(si)
    # Se agregó la columna Permiso (RW/RO) al encabezado
    cw.writerow(['Nodo / Parámetro', 'Permiso', 'Tipo de Parámetro', 'Valor Obtenido', 'Tiempo de Respuesta Completo (ms)', 'Estado'])

    for r in results:
        cw.writerow([
            r['param_name'], 
            r['writable'], # Nuevo valor
            r['param_type'], 
            r['param_value'],
            round(r['response_ms'], 2) if r['response_ms'] is not None else '',
            r['status']
        ])

    return Response(si.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename=homologacion_completa_run_{run_id}.csv"})


@app.route('/api/active_run/<serial>')
def api_active_run(serial):
    conn = get_db()
    try:
        run = conn.execute("SELECT id FROM test_runs WHERE serial_number=? AND status IN ('INIT', 'GETTING_NAMES', 'TESTING_NODES') ORDER BY id DESC LIMIT 1", (serial,)).fetchone()
    finally:
        conn.close()
    if run:
        return jsonify({"has_active": True, "run_id": run['id']})
    return jsonify({"has_active": False})


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Homologador Árbol Completo TR-069</title>
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css">
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <style>
        body { background-color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }
        .card { box-shadow: 0 4px 6px rgba(0,0,0,0.1); border: none; border-radius: 8px; margin-bottom: 20px;}
        .header-bg { background-color: #0f172a; color: white; padding: 1rem; border-radius: 8px 8px 0 0; font-weight: bold;}
        .stat-box { background: #fff; padding: 15px; border-radius: 8px; border-left: 4px solid #3b82f6; box-shadow: 0 2px 4px rgba(0,0,0,0.05);}
        .stat-ok { border-left-color: #10b981; }
        .stat-fail { border-left-color: #ef4444; }
        .stat-time { border-left-color: #f59e0b; }
        .progress-bar-animated { transition: width 0.5s ease-in-out; }
    </style>
</head>
<body class="p-3 p-md-4">
    <div class="container-fluid">
        <h2 class="mb-4 fw-bold text-dark">Auditoría TR-069: Árbol Completo</h2>

        <div class="row g-4">
            <div class="col-md-3">
                <div class="card h-100">
                    <div class="header-bg">1. Seleccionar CPE</div>
                    <div class="card-body">
                        <div class="mb-3">
                            <label class="form-label fw-bold">Dispositivo (Serial):</label>
                            <select id="serialSelect" class="form-select"></select>
                        </div>
                        <button class="btn btn-primary w-100 fw-bold py-2 mb-2" onclick="iniciarTest()">▶ Iniciar Nueva Auditoría</button>
                        <button id="btnDetener" class="btn btn-danger w-100 fw-bold py-2 d-none" onclick="detenerTest()">⏸ Detener Auditoría Actual</button>
                        <button id="btnEliminarCPE" class="btn btn-outline-danger w-100 fw-bold py-2 mt-2" onclick="eliminarCPE()">🗑 Eliminar CPE Completamente</button>
                        <hr class="my-4">
                        <h6 class="fw-bold mb-3">Historial de Auditorías</h6>
                        <div id="historialContainer" style="max-height: 250px; overflow-y: auto;">
                            <div class="text-muted small">Seleccione un CPE para ver su historial...</div>
                        </div>
                    </div>
                </div>
            </div>

            <div class="col-md-9">
                <div class="card h-100">
                    <div class="header-bg d-flex justify-content-between align-items-center flex-wrap">
                        <span class="mb-2 mb-md-0">2. Monitoreo | ACS: http://192.168.35.9:9003/TR069ACS</span>
                        <div>
                            <span id="testStatus" class="badge bg-secondary">Esperando...</span>
                            <span id="rootNodeBadge" class="badge bg-info text-dark ms-2">Raíz: N/A</span>
                        </div>
                    </div>
                    <div class="card-body">
                        <div class="progress mb-4" style="height: 25px;">
                            <div id="progressBar" class="progress-bar progress-bar-striped progress-bar-animated bg-success" role="progressbar" style="width: 0%; font-weight: bold;">0% Completado</div>
                        </div>

                        <div class="row g-3 mb-4">
                            <div class="col-md-3"><div class="stat-box">Nodos Extraídos<h3 id="stTotal" class="text-primary">0</h3></div></div>
                            <div class="col-md-3"><div class="stat-box stat-ok">Respuestas (OK)<h3 id="stOk" class="text-success">0</h3></div></div>
                            <div class="col-md-3"><div class="stat-box stat-fail">Fallos / Timeout<h3 id="stFail" class="text-danger">0</h3></div></div>
                            <div class="col-md-3"><div class="stat-box stat-time">T. Promedio (ms)<h3 id="stAvg" class="text-warning">0</h3></div></div>
                        </div>

                        <div class="row align-items-center">
                            <div class="col-md-4"><canvas id="pieChart"></canvas></div>
                            <div class="col-md-8"><canvas id="barChart" height="120"></canvas></div>
                        </div>

                        <div class="mt-3 text-end">
                            <a id="btnDescargar" href="#" class="btn btn-success d-none fw-bold px-4 py-2">⬇ Descargar Reporte CSV (Prueba en curso)</a>
                        </div>
                    </div>
                </div>
            </div>

            <div class="col-md-12">
                <div class="card">
                    <div class="header-bg">3. Traza de los últimos nodos evaluados</div>
                    <div class="card-body p-0 table-responsive" style="max-height: 400px; overflow-y: auto;">
                        <table class="table table-hover align-middle mb-0">
                            <thead class="table-light sticky-top">
                                <tr>
                                    <th>Estado</th>
                                    <th>Nodo Evaluado</th>
                                    <th>Acceso</th>
                                    <th>Tipo</th>
                                    <th>Valor Obtenido</th>
                                    <th>Tiempo Total (ms)</th>
                                </tr>
                            </thead>
                            <tbody id="tablaResultados">
                                <tr><td colspan="6" class="text-center py-3 text-muted">No hay datos todavía.</td></tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <script>
        let currentRunId = null;
        let chartPie, chartBar;
        let pollGen = 0;
        let pollTimer = null;

        function escapeHtml(s) {
            const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
            return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, c => map[c]);
        }

        function initCharts() {
            const ctxPie = document.getElementById('pieChart').getContext('2d');
            chartPie = new Chart(ctxPie, {
                type: 'doughnut',
                data: { labels: ['Exitosos (OK)', 'Fallidos / Timeout', 'En Cola'], datasets: [{ data: [0,0,1], backgroundColor: ['#10b981', '#ef4444', '#cbd5e1'] }] },
                options: { responsive: true, plugins: { legend: { position: 'bottom' } } }
            });

            const ctxBar = document.getElementById('barChart').getContext('2d');
            chartBar = new Chart(ctxBar, {
                type: 'line',
                data: { labels: [], datasets: [{ label: 'Tiempo de Respuesta (ms)', data: [], borderColor: '#3b82f6', backgroundColor: 'rgba(59, 130, 246, 0.2)', fill: true, tension: 0.2 }] },
                options: { responsive: true, scales: { y: { beginAtZero: true } } }
            });
        }

        function cargarDispositivos() {
            fetch('/api/devices').then(r => r.json()).then(data => {
                const sel = document.getElementById('serialSelect');
                sel.innerHTML = '';
                data.forEach(sn => {
                    const opt = document.createElement('option');
                    opt.value = sn;
                    opt.textContent = sn;
                    sel.appendChild(opt);
                });
                if (sel.value) {
                    consultarPruebaActiva(sel.value);
                    cargarHistorial(sel.value);
                }
            });
        }

        function cargarHistorial(serial) {
            fetch(`/api/history/${encodeURIComponent(serial)}`).then(r => r.json()).then(data => {
                const container = document.getElementById('historialContainer');
                container.innerHTML = '';
                
                if(data.length === 0) {
                    container.innerHTML = '<div class="text-muted small">No hay pruebas guardadas.</div>';
                    return;
                }
                
                data.forEach(run => {
                    let bgStatus = run.status === 'COMPLETED' ? 'success' : (run.status === 'STOPPED' || run.status === 'FAILED' ? 'danger' : 'warning');
                    
                    container.innerHTML += `
                        <div class="card mb-2 bg-light border-0 shadow-sm">
                            <div class="card-body p-2 small">
                                <div class="d-flex justify-content-between mb-1">
                                    <span class="fw-bold">Run #${run.id}</span>
                                    <span class="badge bg-${bgStatus}">${run.status}</span>
                                </div>
                                <div class="text-muted mb-2">${run.created_at}</div>
                                <div>Nodos OK: ${run.ok} / ${run.total}</div>
                                <div class="mt-2 d-flex gap-1">
                                    <a href="/api/download_csv/${run.id}" class="btn btn-sm btn-success w-50 py-1" style="font-size: 0.75rem;">⬇ CSV</a>
                                    <button class="btn btn-sm btn-outline-danger w-50 py-1" style="font-size: 0.75rem;" onclick="eliminarPrueba(${run.id})">🗑 Borrar</button>
                                </div>
                            </div>
                        </div>
                    `;
                });
            });
        }

        function eliminarPrueba(run_id) {
            if(!confirm(`¿Estás seguro de eliminar todo el registro y reporte de la prueba #${run_id}? Esto liberará espacio en disco y no se puede deshacer.`)) return;
            
            fetch('/api/delete_run', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({run_id: run_id})
            }).then(r => r.json()).then(data => {
                const serial = document.getElementById('serialSelect').value;
                if(currentRunId === run_id) {
                    if (pollTimer) clearTimeout(pollTimer);
                    currentRunId = null;
                    document.getElementById('btnDescargar').classList.add('d-none');
                }
                cargarHistorial(serial);
            });
        }

        function eliminarCPE() {
            const serial = document.getElementById('serialSelect').value;
            if (!serial) return alert("Seleccione un dispositivo primero.");
            
            // Confirmación de seguridad
            if(!confirm(`¿Estás TOTALMENTE SEGURO de eliminar el dispositivo ${serial}? Esto borrará su registro, su IP, todas sus auditorías y todos los resultados de la base de datos. ESTO NO SE PUEDE DESHACER.`)) return;
            
            // Llamada a la nueva ruta en Python
            fetch('/api/delete_cpe', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({serial: serial})
            }).then(r => r.json()).then(data => {
                alert(data.message);
                
                // Detener cualquier sondeo de monitoreo activo
                if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
                currentRunId = null;
                
                // Resetear elementos de la interfaz a 0
                document.getElementById('btnDetener').classList.add('d-none');
                document.getElementById('btnDescargar').classList.add('d-none');
                document.getElementById('tablaResultados').innerHTML = '<tr><td colspan="6" class="text-center py-3 text-muted">No hay datos todavía.</td></tr>';
                document.getElementById('testStatus').textContent = 'Esperando...';
                document.getElementById('testStatus').className = 'badge bg-secondary';
                document.getElementById('rootNodeBadge').textContent = 'Raíz: N/A';
                document.getElementById('progressBar').style.width = '0%';
                document.getElementById('progressBar').textContent = '0% Completado';
                document.getElementById('stTotal').textContent = '0';
                document.getElementById('stOk').textContent = '0';
                document.getElementById('stFail').textContent = '0';
                document.getElementById('stAvg').textContent = '0 ms';
                document.getElementById('historialContainer').innerHTML = '<div class="text-muted small">Seleccione un CPE para ver su historial...</div>';
                
                // Resetear Gráficos
                chartBar.data.labels = [];
                chartBar.data.datasets[0].data = [];
                chartBar.update('none');
                chartPie.data.datasets[0].data = [0,0,1];
                chartPie.update();
                
                // Refrescar el selector (el equipo ya no aparecerá)
                cargarDispositivos();
            });
        }

        function consultarPruebaActiva(serial) {
            fetch(`/api/active_run/${encodeURIComponent(serial)}`).then(r => r.json()).then(data => {
                if (data.has_active) {
                    currentRunId = data.run_id;
                    document.getElementById('btnDescargar').href = `/api/download_csv/${currentRunId}`;
                    document.getElementById('btnDescargar').classList.remove('d-none');
                    document.getElementById('btnDetener').classList.remove('d-none');
                    monitorearTest();
                } else {
                    document.getElementById('btnDetener').classList.add('d-none');
                }
            });
        }

        document.getElementById('serialSelect').addEventListener('change', function() {
            if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
            currentRunId = null;
            document.getElementById('btnDetener').classList.add('d-none');
            document.getElementById('btnDescargar').classList.add('d-none');
            consultarPruebaActiva(this.value);
            cargarHistorial(this.value);
        });

        function detenerTest() {
            if(!currentRunId) return;
            if(!confirm("¿Estás seguro de que quieres detener la auditoría en curso? Los nodos pendientes se marcarán como cancelados.")) return;
            
            fetch('/api/stop_test', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({run_id: currentRunId})
            }).then(r => r.json()).then(data => {
                document.getElementById('btnDetener').classList.add('d-none');
                cargarHistorial(document.getElementById('serialSelect').value);
            });
        }

        function iniciarTest() {
            const serial = document.getElementById('serialSelect').value;
            if (!serial) return alert("Seleccione un dispositivo.");

            fetch('/api/start_test', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({serial: serial})
            }).then(r => r.json()).then(data => {
                currentRunId = data.run_id;
                document.getElementById('btnDescargar').href = `/api/download_csv/${currentRunId}`;
                document.getElementById('btnDescargar').classList.remove('d-none');
                document.getElementById('btnDetener').classList.remove('d-none');
                document.getElementById('tablaResultados').innerHTML = '';
                chartBar.data.labels = [];
                chartBar.data.datasets[0].data = [];
                chartBar.update('none');
                cargarHistorial(serial);
                monitorearTest();
            });
        }

        function renderFila(r) {
            if (r.status === 'IN_PROGRESS') {
                return `<tr class="table-warning">
                    <td><span class="badge bg-warning text-dark"><span class="spinner-border spinner-border-sm me-1"></span>Evaluando...</span></td>
                    <td style="word-break: break-all; font-size: 0.85rem; font-family: monospace;">${escapeHtml(r.param_name)}</td>
                    <td>-</td><td>-</td><td>-</td><td>-</td>
                </tr>`;
            }
            const bg = r.status === 'OK' ? 'bg-success' : 'bg-danger';
            const val = escapeHtml(r.param_value);
            const rw_badge = r.writable === 'RW' ? '<span class="badge bg-primary">RW</span>' : '<span class="badge bg-secondary">RO</span>';
            return `<tr>
                <td><span class="badge ${bg}">${escapeHtml(r.status)}</span></td>
                <td style="word-break: break-all; font-size: 0.85rem; font-family: monospace;">${escapeHtml(r.param_name)}</td>
                <td>${rw_badge}</td>
                <td>${escapeHtml(r.param_type) || '-'}</td>
                <td style="max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.9rem;" title="${val}">${val || '-'}</td>
                <td class="fw-bold ${r.status === 'FAIL' ? 'text-danger' : ''}">${r.response_ms !== null && r.response_ms !== undefined ? r.response_ms.toFixed(1) : '-'}</td>
            </tr>`;
        }

        function monitorearTest() {
            if (!currentRunId) return;
            if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
            const gen = ++pollGen;

            fetch(`/api/test_status/${currentRunId}`).then(r => r.json()).then(data => {
                if (gen !== pollGen) return;   // otro bucle más nuevo tomó el control
                if (data.error) return;

                document.getElementById('testStatus').textContent = data.status;
                let bgClass = 'bg-warning';
                if (data.status === 'COMPLETED') bgClass = 'bg-success';
                if (data.status === 'FAILED' || data.status === 'STOPPED') { bgClass = 'bg-danger'; document.getElementById('btnDetener').classList.add('d-none'); }
                if (data.status === 'GETTING_NAMES') bgClass = 'bg-info text-dark';
                document.getElementById('testStatus').className = `badge ${bgClass}`;
                document.getElementById('rootNodeBadge').textContent = `Raíz: ${data.root}`;

                document.getElementById('stTotal').textContent = data.total;
                document.getElementById('stOk').textContent = data.ok;
                document.getElementById('stFail').textContent = data.fail;
                document.getElementById('stAvg').textContent = data.avg_ms + ' ms';

                const totalProcessed = data.ok + data.fail;
                const percent = data.total > 0 ? Math.round((totalProcessed / data.total) * 100) : 0;
                const pb = document.getElementById('progressBar');
                pb.style.width = percent + '%';
                pb.textContent = percent + '% Completado';

                if (data.total > 0) {
                    chartPie.data.datasets[0].data = [data.ok, data.fail, data.pending];
                    chartPie.update();
                }

                if (data.latest_results.length > 0) {
                    // Tabla: más reciente arriba (el IN_PROGRESS ya viene primero)
                    document.getElementById('tablaResultados').innerHTML =
                        data.latest_results.map(renderFila).join('');

                    // Gráfica: orden cronológico, solo nodos ya evaluados
                    const done = data.latest_results
                        .filter(r => (r.status === 'OK' || r.status === 'FAIL') && r.response_ms !== null)
                        .reverse();
                    if (done.length > 0) {
                        chartBar.data.labels = done.map(r => {
                            const p = r.param_name.split('.');
                            return p.length > 1 ? p[p.length - 2] : r.param_name;
                        });
                        chartBar.data.datasets[0].data = done.map(r => r.response_ms);
                        chartBar.update('none');
                    }
                }

                if (data.status !== 'COMPLETED' && data.status !== 'FAILED' && data.status !== 'STOPPED') {
                    pollTimer = setTimeout(monitorearTest, 1000);
                } else if (data.status === 'COMPLETED') {
                    pb.style.width = '100%';
                    pb.textContent = '¡Homologación Finalizada (100%)!';
                    document.getElementById('btnDetener').classList.add('d-none');
                    cargarHistorial(document.getElementById('serialSelect').value);
                } else if (data.status === 'STOPPED') {
                    cargarHistorial(document.getElementById('serialSelect').value);
                }
            }).catch(() => {
                if (gen === pollGen) pollTimer = setTimeout(monitorearTest, 3000);
            });
        }

        initCharts();
        cargarDispositivos();
    </script>
</body>
</html>"""


@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)


if __name__ == '__main__':
    print("Iniciando Homologador TR-069 (Árbol Completo - 1 CR por Nodo) en puerto 9003...")
    app.run(host='0.0.0.0', port=9003, threaded=True, use_reloader=False)
