#!/usr/bin/env bash
# Despliega el Monitor de jobs SAP en SAP BTP Cloud Foundry. Se puede ejecutar varias
# veces: la primera vez crea todo y las siguientes actualizan el código.
#
# Los sistemas no se configuran acá: son destinations de la subcuenta (ver README).
#
# Uso (después de `cf login`):  bash deploy.sh [archivo de variables]
# Cada cliente tiene su archivo de variables con su URL, por ejemplo:
#   bash deploy.sh vars-ips-dev.yml
# Sin argumento usa vars.yml.
set -euo pipefail
cd "$(dirname "$0")"
vars="${1:-vars.yml}"
if [ ! -f "$vars" ]; then
  echo "No existe el archivo de variables $vars"
  exit 1
fi

if ! cf target >/dev/null 2>&1; then
  echo "Primero iniciá sesión:  cf login -a https://api.cf.us10-001.hana.ondemand.com"
  exit 1
fi

wait_for_service() {
  until cf service "$1" | grep -q "succeeded"; do
    if cf service "$1" | grep -q "failed"; then
      cf service "$1"
      exit 1
    fi
    sleep 5
  done
}

echo "==> Servicio de login (XSUAA)"
if cf service monitor-jobs-xsuaa >/dev/null 2>&1; then
  cf update-service monitor-jobs-xsuaa -c xs-security.json
else
  cf create-service xsuaa application monitor-jobs-xsuaa -c xs-security.json
fi
wait_for_service monitor-jobs-xsuaa

echo "==> Destination service (lista de sistemas)"
if ! cf service monitor-jobs-destination >/dev/null 2>&1; then
  cf create-service destination lite monitor-jobs-destination
fi
wait_for_service monitor-jobs-destination

echo "==> Connectivity service (acceso on-premise por Cloud Connector)"
if ! cf service monitor-jobs-connectivity >/dev/null 2>&1; then
  cf create-service connectivity lite monitor-jobs-connectivity
fi
wait_for_service monitor-jobs-connectivity

echo "==> Subiendo la app (la primera vez tarda unos minutos)"
cf push --vars-file "$vars"

suffix=$(sed -n 's/^suffix: *//p' "$vars")
domain=$(sed -n 's/^domain: *//p' "$vars")
echo
echo "Listo: https://monitor-jobs-${suffix}.${domain}"
echo "Si es la primera vez, asignate la role collection MonitorJobs_Viewer en el BTP Cockpit"
echo "y creá una destination por cada sistema SAP (ver README)."
