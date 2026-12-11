#!/bin/sh
# Set up the Gen 2 route on the local registry stack (farmer-upstream-*). Safe to run again.
#
#  * Keycloak: a service account, pula-writer, that may fill in intake forms ("Intake Officer")
#    and make change requests ("Data Editor"). It cannot approve anything. Its name is what the
#    registry shows as the creator, and a submission without one is refused.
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
    for role in "Intake Officer" "Data Editor"; do
        $kc add-roles -r farmer --config /tmp/kc.cfg --uusername "service-account-$CLIENT" \
            --cclientid farmer-registry-staff-portal --rolename "$role"
    done
    echo "keycloak: $CLIENT may fill in intake forms and make change requests"'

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
    g2p_intake_form_farmers, g2p_intake_form_submissions TO pula_reader;
SQL
echo "registry database: pula_reader may read"

umask 077
cat > "$ENV_FILE" <<ENV
MAVUNO_IMPORT_WRITE_TARGET=gen2_intake
MAVUNO_GEN2_STAFF_API_URL=http://farmer-upstream-staff-api:8000
MAVUNO_GEN2_TOKEN_URL=http://keycloak:8080/realms/farmer/protocol/openid-connect/token
MAVUNO_GEN2_MASTER_DATA_URL=http://farmer-master-data-api:8000
MAVUNO_GEN2_CLIENT_ID=$client
MAVUNO_GEN2_CLIENT_SECRET=$secret
MAVUNO_GEN2_REGISTRY_DATABASE_URL=postgresql://pula_reader:$password@farmer-upstream-postgres:5432/farmer_registry_db
PULA_READER_PASSWORD=$password
ENV
echo "wrote $ENV_FILE"
