#!/bin/sh
# Turn on the Pula approver on the local registry stack (farmer-upstream-*). Safe to run again.
#
#  * Keycloak: a service account, pula-approver. One that is there already keeps its secret.
#  * AWE: lists it on both stages of Pula's new farmers, and of every farmer and household
#    change request: a change request does not tell AWE it came from Pula. The officers stay
#    listed, and the service acts only on what it sent.
#  * Registry: passes a new farmer's import_source to AWE, which is how the rule can see it.
#
# The settings, with the secret, go into .env, which git ignores. Everything here is for a
# local stack; a deployment's administrators do the same.
set -eu
cd "$(dirname "$0")/.."
client=pula-approver
account=service-account-$client

secret=$(docker exec -e CLIENT="$client" farmer-upstream-keycloak sh -c '
    set -e
    kc="/opt/keycloak/bin/kcadm.sh"
    $kc config credentials --server http://localhost:8080 --realm master --config /tmp/kc.cfg \
        --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1
    find_id() { $kc get clients -r farmer -q clientId="$CLIENT" --fields id --format csv --noquotes --config /tmp/kc.cfg; }
    if [ -z "$(find_id)" ]; then
        $kc create clients -r farmer --config /tmp/kc.cfg -s clientId="$CLIENT" -s enabled=true \
            -s publicClient=false -s serviceAccountsEnabled=true -s standardFlowEnabled=false \
            -s directAccessGrantsEnabled=false >/dev/null 2>&1
    fi
    # A name, so AWE records "Pula Approver" as the actor rather than a raw id.
    user=$($kc get users -r farmer -q username="service-account-$CLIENT" --fields id --format csv --noquotes --config /tmp/kc.cfg)
    $kc update "users/$user" -r farmer --config /tmp/kc.cfg -s firstName=Pula -s lastName=Approver >/dev/null
    $kc get "clients/$(find_id)/client-secret" -r farmer --fields value --format csv --noquotes --config /tmp/kc.cfg')
[ -n "$secret" ] || { echo "keycloak gave no secret for $client" >&2; exit 1; }
echo "keycloak: $client is ready"

docker exec -i farmer-upstream-postgres psql -U postgres -d farmer_awe -q -v ON_ERROR_STOP=1 -1 <<SQL
INSERT INTO approver_rule (id, stage_id, rule_type, rule_value, kind, required, created_at, updated_at)
SELECT md5('pula-approver:' || s.id::text)::uuid::text, s.id, 'expression',
       '{"logic": {"if": [{"==": [{"var": "import_source"}, "PULA"]}, ["$account"], []]}}'::json,
       'approver', FALSE, NOW(), NOW()
FROM approval_stage s JOIN approval_policy p ON p.id = s.policy_id
WHERE p.policy_key = 'registry.intake_form.farmer.default' AND p.status = 'active'
ON CONFLICT (id) DO NOTHING;
INSERT INTO approver_rule (id, stage_id, rule_type, rule_value, kind, required, created_at, updated_at)
SELECT md5('pula-approver-updates:' || s.id::text)::uuid::text, s.id, 'user',
       '{"user_id": "$account"}'::json, 'approver', FALSE, NOW(), NOW()
FROM approval_stage s JOIN approval_policy p ON p.id = s.policy_id
WHERE p.policy_key IN ('registry.change_request.farmer.default', 'registry.change_request.household.default')
  AND p.status = 'active'
ON CONFLICT (id) DO NOTHING;
SQL
echo "awe: $account is on new Pula farmers and on change requests"

docker exec farmer-upstream-postgres psql -U postgres -d farmer_registry_db -q -v ON_ERROR_STOP=1 -c \
    "UPDATE g2p_registry_awe_policy_configurations SET context_field_names = '[\"import_source\"]'::json
     WHERE policy_key = 'registry.intake_form.farmer.default'"
echo "registry: import_source is passed to AWE"

umask 077
tmp=$(mktemp)
touch .env
{ grep -v -E '^MAVUNO_GEN2_(APPROVER_|AWE_URL)' .env || true; cat <<ENV
MAVUNO_GEN2_APPROVER_ENABLED=true
MAVUNO_GEN2_AWE_URL=http://awe:8000
MAVUNO_GEN2_APPROVER_TOKEN_URL=http://keycloak:8080/realms/farmer/protocol/openid-connect/token
MAVUNO_GEN2_APPROVER_CLIENT_ID=$client
MAVUNO_GEN2_APPROVER_CLIENT_SECRET=$secret
ENV
} > "$tmp"
cat "$tmp" > .env
rm "$tmp"
echo "wrote the approver's settings to .env"
