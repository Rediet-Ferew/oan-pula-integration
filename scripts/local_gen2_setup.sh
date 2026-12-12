#!/bin/sh
# Set up the Gen 2 route on the local registry stack (farmer-upstream-*). Safe to run again.
#
#  * Keycloak: a service account, pula-writer, that may make change requests ("Data Editor"). It cannot approve anything. Its name is what the
#    registry shows as the creator, and a submission without one is refused.
#  * Partner Management: pula-partner, and the public key its messages are checked with.
#  * Registry DB: a login, pula_reader, that may only read the tables the service looks at.
#
# The settings, with the secrets, go into .env.gen2, which git ignores. Copy what you need
# into .env. Everything here is for a local stack; a deployment's administrators do the same.
set -eu
cd "$(dirname "$0")/.."
ENV_FILE=.env.gen2
client=pula-writer
value() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null || true; }
secret=$(value MAVUNO_GEN2_CLIENT_SECRET)
secret=${secret:-$(openssl rand -hex 24)}
password=$(value PULA_READER_PASSWORD)
password=${password:-$(openssl rand -hex 24)}

docker exec -e CLIENT="$client" -e SECRET="$secret" farmer-upstream-keycloak sh -c '
    kc=/opt/keycloak/bin/kcadm.sh
    $kc config credentials --server http://localhost:8080 --realm master --config /tmp/kc.cfg \
        --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1
    id=$($kc get clients -r farmer -q clientId="$CLIENT" --fields id --format csv --noquotes --config /tmp/kc.cfg)
    if [ -z "$id" ]; then
        $kc create clients -r farmer --config /tmp/kc.cfg -s clientId="$CLIENT" -s enabled=true \
            -s publicClient=false -s serviceAccountsEnabled=true -s standardFlowEnabled=false \
            -s directAccessGrantsEnabled=false -s secret="$SECRET" >/dev/null 2>&1
        echo "keycloak: created $CLIENT"
    else
        $kc update "clients/$id" -r farmer --config /tmp/kc.cfg -s secret="$SECRET" >/dev/null 2>&1
        echo "keycloak: $CLIENT already exists"
    fi
    user=$($kc get users -r farmer -q username="service-account-$CLIENT" --fields id --format csv --noquotes --config /tmp/kc.cfg)
    $kc update "users/$user" -r farmer --config /tmp/kc.cfg -s firstName=Pula -s lastName=Integration
    # "Intake Officer" stays: the registry asks for it to upload the files of an update.
    for role in "Intake Officer" "Data Editor"; do
        $kc add-roles -r farmer --config /tmp/kc.cfg --uusername "service-account-$CLIENT" \
            --cclientid farmer-registry-staff-portal --rolename "$role"
    done
    echo "keycloak: $CLIENT may make change requests"'

docker exec -i farmer-upstream-postgres psql -U postgres -d farmer_registry_db -q -v ON_ERROR_STOP=1 <<SQL
DO \$\$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pula_reader') THEN
        CREATE ROLE pula_reader LOGIN;
    END IF;
END \$\$;
ALTER ROLE pula_reader PASSWORD '$password';
GRANT CONNECT ON DATABASE farmer_registry_db TO pula_reader;
GRANT USAGE ON SCHEMA public TO pula_reader;
GRANT SELECT ON g2p_register_farmers, g2p_register_households, g2p_register_household_members,
    g2p_register_farmer_phones, g2p_register_lands, g2p_register_crops, g2p_register_farm_inputs,
    g2p_register_livestocks, g2p_register_membership_details, g2p_register_definitions,
    g2p_register_sections, g2p_register_ui_tabs, g2p_register_ui_tab_sections,
    g2p_register_change_requests, g2p_register_change_request_payloads,
    g2p_intake_form_farmers, g2p_intake_form_submissions,
    incoming_raw_data, incoming_classified_data TO pula_reader;
SQL
echo "registry database: pula_reader may read"

umask 077
# The key new farmers are signed with. One that is there already is kept.
kid=$(value MAVUNO_GEN2_SIGNING_KID)
kid=${kid:-pula-gen2-local-1}
pem=$(value MAVUNO_GEN2_SIGNING_PRIVATE_KEY_PEM)
if [ -z "$pem" ]; then
    pem=$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 2>/dev/null | awk 'BEGIN{ORS="\\n"} {print}')
fi
public=$(printf '%b' "$pem" | openssl pkey -pubout)
docker exec -i -e KID="$kid" -e PUBLIC="$public" farmer-upstream-partner-api python - <<'PY'
import os

import httpx

E = os.environ
P = "REGISTRY_PARTNER_API_PARTNER_MGMT_ADMIN_"
partner, kid = "pula-partner", E["KID"]
token = httpx.post(E[P + "TOKEN_URL"], data={
    "grant_type": "client_credentials", "client_id": E[P + "CLIENT_ID"],
    "client_secret": E[P + "CLIENT_SECRET"]}).raise_for_status().json()["access_token"]
pm = httpx.Client(base_url=E[P + "API_URL"], headers={"Authorization": f"Bearer {token}"}, timeout=30)
known = pm.get(f"/partners/{partner}").status_code == 200
keys = pm.get(f"/partners/{partner}/keys").json() if known else []
keys = keys if isinstance(keys, list) else keys.get("keys", [])
if not any(key["kid"] == kid and key["status"] == "active" for key in keys):
    body = {"partner_id": partner, "description": "oan_pula_integration_gen2, local stack",
            "keys": [{"kid": kid, "algorithm": "RS256", "public_key": E["PUBLIC"]}]}
    if not known:
        body.update(name="Pula (Mavuno)", org_name="Pula")
    made = pm.post("/partners/requests/" + ("key-update" if known else "onboarding"), json=body)
    made.raise_for_status()
    pm.post(f"/partners/requests/{made.json()['id']}/approve",
            json={"notes": "local stack"}).raise_for_status()
print(f"partner management: {partner} signs with {kid}")
PY

cat > "$ENV_FILE" <<ENV
MAVUNO_IMPORT_WRITE_TARGET=gen2_intake
MAVUNO_GEN2_PARTNER_API_URL=http://farmer-registry-partner-api:8000
MAVUNO_GEN2_SENDER_ID=pula-partner
MAVUNO_GEN2_SIGNING_KID=$kid
MAVUNO_GEN2_SIGNING_PRIVATE_KEY_PEM=$pem
MAVUNO_GEN2_STAFF_API_URL=http://farmer-upstream-staff-api:8000
MAVUNO_GEN2_TOKEN_URL=http://keycloak:8080/realms/farmer/protocol/openid-connect/token
MAVUNO_GEN2_MASTER_DATA_URL=http://farmer-master-data-api:8000
MAVUNO_GEN2_CLIENT_ID=$client
MAVUNO_GEN2_CLIENT_SECRET=$secret
MAVUNO_GEN2_REGISTRY_DATABASE_URL=postgresql://pula_reader:$password@farmer-upstream-postgres:5432/farmer_registry_db
PULA_READER_PASSWORD=$password
ENV
echo "wrote $ENV_FILE"
