#!/bin/bash

# Directorio de trabajo
cd /home/sagemcom/script

# Levantar aplicaciones Python en segundo plano
python3 acs_server_v2.py &
sleep 1
python3 cpe_sentinel.py &
sleep 1
python3 compliance_lab_full.py &
sleep 1
python3 sagemcom_portal.py &
sleep 1
python3 docsis_provisioner.py &
sleep 1
python3 acs_server_v2_cpe.py &
sleep 1
python3 ssh_log.py &
sleep 1
python3 nmap.py &
sleep 1
python3 ollama_cli_web.py &
sleep 1
python3 acs_server_v2_IPv6.py &
sleep 1
python3 homologador_full_tree.py &

exit 0
