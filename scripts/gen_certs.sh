#!/bin/bash

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CERT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)/certs"

SERVERS=("irc0" "irc1" "irc2")

ROOT_CA_KEY="rootCA.key"
ROOT_CA_CERT="rootCA.cert"

gen_root_cert() {
	openssl genrsa -out "$ROOT_CA_KEY"  2048
	openssl req -new -x509 -key "$ROOT_CA_KEY" \
		-subj "/C=US/ST=TN/L=Anywhere/O=groovycorp/CN=IRC CA Root" \
		-days 365 -out "$ROOT_CA_CERT" \
		-addext "basicConstraints = critical, CA:TRUE" \
		-addext "keyUsage = critical, digitalSignature, cRLSign, keyCertSign"
}

gen_certs() {

	for srv in "${SERVERS[@]}"; do
		openssl req -x509 -newkey rsa:2048 -noenc \
			-keyout "${srv}.key" \
			-subj "/CN=${srv}" \
			-addext "subjectAltName = DNS:${srv}" \
			-addext "extendedKeyUsage = serverAuth, clientAuth" \
			-addext "basicConstraints = critical, CA:FALSE" \
			-addext "keyUsage = critical, digitalSignature, keyEncipherment" \
			-CA "$ROOT_CA_CERT" \
			-CAkey "$ROOT_CA_KEY" \
			-days 365 \
			-out "${srv}.cert"
	done
}

fix_perms() {
	for crt in irc[012].{cert,key}; do
		chmod 644 "$crt"
	done
}

main() {
	mkdir -p "$CERT_DIR"
	cd "$CERT_DIR"

	gen_root_cert

	gen_certs

	fix_perms
}

main
