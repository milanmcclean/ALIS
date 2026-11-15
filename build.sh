#!/usr/bin/env bash
# Restore, build, and test both components.
# --qualify: missing Docker for required Redis/Qdrant suites is a FAIL, not a skip.
# --live: owner-gated; never defaults to production Redis or the curated collection.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIVE=0
QUALIFY=0
for arg in "$@"; do
  case "$arg" in
    --live) LIVE=1 ;;
    --qualify) QUALIFY=1 ;;
  esac
done
fail=0
LOG="$(mktemp)"; trap 'rm -f "$LOG"' EXIT
run() { # dir, label, command...
  local d="$1" l="$2"; shift 2
  if (cd "$ROOT/$d" && "$@" >"$LOG" 2>&1); then echo "  ok    $l"
  else echo "  FAIL  $l"; grep -F '[FAIL]' "$LOG" || true; tail -15 "$LOG"; fail=1; fi
}
export ALIS_CONFIG=local PYTHONPATH=.
if [ "$QUALIFY" = 1 ]; then
  export ALIS_REQUIRE_EPHEMERAL=1
  echo "== qualify (ephemeral Redis/Qdrant are required)"
fi

echo "== restore"
(cd "$ROOT/orchestrator" && uv sync --quiet)
(cd "$ROOT/frontend" && uv sync --quiet)
(cd "$ROOT/frontend/app-ui" && npm ci --no-audit --no-fund --loglevel=error)

echo "== build UI"
(cd "$ROOT/frontend/app-ui" && npm run build --silent) || { echo "UI build failed"; exit 1; }

echo "== orchestrator"
for t in test_parser test_resolve_tier test_pluggability test_service_auth test_server test_duplicate_job_api test_workflow_progress test_workflow_trace test_typed_tools test_result_durability test_queue_recovery test_queue_runner test_targeted_dispatch test_targeted_dispatch_recovery test_targeted_heartbeat_race test_execution_lifecycle test_admission_and_probe test_job_failures test_job_cancellation test_job_scheduling test_titleblock_crop test_vision_area test_exclusions test_uploads test_upload_stall test_resumable_upload test_dxf_geometry test_checklist_flow test_not_found test_hardware_gate_g1 test_hardware_gates test_health_services test_token_name test_hybrid_retrieval test_retrieval_corpus test_research_pipeline test_ocr_gate test_rendering test_ops test_models test_system_info test_plan_review test_registry validate_schemas test_qe_safety test_qe_platform test_http_contracts test_progress_contract test_workflow_contracts test_model_serving_contract test_queue_redis_ephemeral test_qdrant_ephemeral test_fault_injection test_retrieval_eval test_document_eval test_perf_bounded test_fullstack_endurance test_plan_set_benchmark test_cross_store_recovery test_extension_architecture test_regression_gates test_distributed_qualification test_recovery_system test_claim_interruption test_atomic_redis_submission test_workflow_e2e test_legacy_redis test_qdrant_overlay test_spark_backup_restore test_submission_gate test_outage_alerts test_runner_enforcement test_model_runtime test_session_integrity test_agent_unavailable test_research_unavailable test_checklist_isolation test_complete_evidence test_evidence_tables test_evidence_contract test_lexical_invalidation test_evidence_identity_direct test_evidence_eval_harness test_evidence_executor_integration test_evidence_flags test_evidence_safeguards test_budget_table_evidence test_answer_path_corrections test_budget_total_column test_contract_pairing test_coverage_scope test_extract_provenance test_health_redis_stall test_ingest_lease_retry test_ingest_no_strand test_ingest_poison_cap test_plan_review_ocr_text test_query_scope_restriction test_result_cache_bounded test_retriever_cfg_flag test_session_reconcile test_absence_coverage test_account_access test_fail_closed_calc test_feedback_and_session_terms test_field_pattern_bounds test_height_callouts test_numeric_integrity test_output_volume_bounds test_plan_review_coverage test_real_model_gate test_real_model_plan_gate test_review_pattern_bounds test_sheet_intelligence test_table_line_parsing; do
  run orchestrator "$t" uv run python "scripts/$t.py"
done
for m in airlock.test_airlock search_airlock.test_search_airlock search_airlock.test_phase2 search_airlock.test_phase3 search_airlock.test_searxng; do
  run orchestrator "$m" uv run python -m "compute.$m"
done

echo "== frontend"
for t in test_frontend test_parser validate_schemas; do
  run frontend "$t" uv run python "scripts/$t.py"
done
run frontend verify_target uv run python app-ui/src-tauri/verify_target.py
run frontend lan_tauri_contract uv run python app-ui/src-tauri/test_lan_tauri_contract.py
run frontend/app-ui/server test_review env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_review.py
run frontend/app-ui/server test_e2e_lifecycle env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_e2e_lifecycle.py
run frontend/app-ui/server test_route_uniqueness env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_route_uniqueness.py
run frontend/app-ui/server test_fullstack_acceptance env PYTHONPATH=.:../..:../../../orchestrator:../../../orchestrator/scripts ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_fullstack_acceptance.py
run frontend/app-ui/server test_security_regression env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_security_regression.py
run frontend/app-ui/server test_security_hardening env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_security_hardening.py
run frontend/app-ui/server test_account_lifecycle env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_account_lifecycle.py
run frontend/app-ui/server test_account_approval env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_account_approval.py
run frontend/app-ui/server test_adversarial_security env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_adversarial_security.py
run frontend/app-ui/server test_store_integrity env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_store_integrity.py
run frontend/app-ui/server test_upload_forward env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_upload_forward.py
run frontend/app-ui/server test_modes_live env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_modes_live.py
run frontend/app-ui/server test_admin_hidden env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_admin_hidden.py
run frontend/app-ui/server test_render_forward env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_render_forward.py
run frontend/app-ui/server test_login env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_login.py
run frontend/app-ui/server test_admin_console env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_admin_console.py
run frontend/app-ui/server test_isolation env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_isolation.py
run frontend/app-ui/server test_model_picker env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_model_picker.py
run frontend/app-ui/server test_plan_review_route env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_plan_review_route.py
run frontend/app-ui/server test_search_scopes env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_search_scopes.py
run frontend/app-ui/server test_session_lifecycle env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_session_lifecycle.py
run frontend/app-ui/server test_model_lifecycle env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_model_lifecycle.py
run frontend/app-ui/server test_mcp_transport env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_mcp_transport.py
run frontend/app-ui/server test_mcp_security env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_mcp_security.py
run frontend/app-ui/server test_ai_providers env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_ai_providers.py
run frontend/app-ui/server test_bff_settings_and_probes env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
  uv run --project "$ROOT/frontend" python test_bff_settings_and_probes.py
for t in test_session_token_hashing test_connector_url_guard test_source_access_denied test_account_request_archive test_admin_ai_providers test_authz_matrix test_capability_association test_report_bounds test_result_redaction test_review_diagnostics test_store_migration_archive test_upload_capability_offered; do
  run frontend/app-ui/server "$t" env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python "$t.py"
done
[ -f "$ROOT/frontend/app-ui/server/test_job_failure.py" ] && \
  run frontend/app-ui/server test_job_failure env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_job_failure.py
[ -f "$ROOT/frontend/app-ui/server/test_account_requests.py" ] && \
  run frontend/app-ui/server test_account_requests env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_account_requests.py
[ -f "$ROOT/frontend/app-ui/server/test_route_uniqueness.py" ] && \
  run frontend/app-ui/server test_route_uniqueness env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_route_uniqueness.py
[ -f "$ROOT/frontend/app-ui/server/test_sqlite_permissions.py" ] && \
  run frontend/app-ui/server test_sqlite_permissions env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_sqlite_permissions.py
[ -f "$ROOT/frontend/app-ui/server/test_submission_gate_relay.py" ] && \
  run frontend/app-ui/server test_submission_gate_relay env PYTHONPATH=.:../.. ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_submission_gate_relay.py
[ -f "$ROOT/frontend/deploy/dell-stage/test_dell_stage.py" ] && \
  run frontend/deploy/dell-stage test_dell_stage env PYTHONPATH="$ROOT/frontend:$ROOT/frontend/app-ui/server" ALIS_ORCH_TOKEN=test-only-token \
    uv run --project "$ROOT/frontend" python test_dell_stage.py
run frontend/deploy/dell-stage test_acceptance_readiness uv run --project "$ROOT/frontend" python test_acceptance_readiness.py
run frontend/deploy/dell-stage test_acceptance_sqlite_probe uv run --project "$ROOT/frontend" python test_acceptance_sqlite_probe.py
run frontend/deploy/dell-stage test_acceptance_branding_aware uv run --project "$ROOT/frontend" python test_acceptance_branding_aware.py
UI_TESTS=(tests/uploads.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/connectors.test.ts" ] && UI_TESTS+=(tests/connectors.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/auth.test.ts" ] && UI_TESTS+=(tests/auth.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/plan-review.test.ts" ] && UI_TESTS+=(tests/plan-review.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/request.test.ts" ] && UI_TESTS+=(tests/request.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/jobs.test.ts" ] && UI_TESTS+=(tests/jobs.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/models.test.ts" ] && UI_TESTS+=(tests/models.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/progress-contract.test.ts" ] && UI_TESTS+=(tests/progress-contract.test.ts)
[ -f "$ROOT/frontend/app-ui/tests/status.test.ts" ] && UI_TESTS+=(tests/status.test.ts)
UI_TESTS+=(tests/workspace.test.ts)
run frontend/app-ui ui_client_wiring node --test "${UI_TESTS[@]}"
# Ordinary users may legitimately see the word "administrator" in role/status copy. The
# separation gate must detect admin implementation markers, not reject harmless UI text.
run frontend/app-ui main_bundle_has_no_console sh -c '! grep -rqiE "api/admin|AdminConsole|adminsvc|/console.js" dist'
[ -f "$ROOT/frontend/app-ui/tests/integration.browser.mjs" ] && \
  run frontend/app-ui integration_browser npm run test:integration
run frontend/app-ui composer_browser npm run test:composer-ui
run frontend/app-ui surfaces_browser npm run test:surfaces-ui
run frontend/app-ui modal_browser npm run test:modal-ui
run frontend/app-ui setup_collapse_render npm run test:setup-collapse
# Design and acceptance suites: real Chromium, the BFF on a disposable database with a stubbed orchestrator.
UI_OUT="$(mktemp -d)"
for s in tests/d-composer.browser.mjs tests/d-dialogs.browser.mjs tests/d-menu.browser.mjs \
         tests/acceptance/acceptance.browser.mjs tests/acceptance/conversation.browser.mjs tests/acceptance/admin-console.browser.mjs; do
  run frontend/app-ui "$(basename "$s" .browser.mjs)_browser" \
    env ALIS_UI_DIR="$ROOT/frontend/app-ui" ALIS_BFF_ROOT="$ROOT" ALIS_OUT="$UI_OUT" node "$s"
done
with_preview() { # serve the built UI on a free port for a suite that reads ALIS_UI_URL
  local port pid rc
  port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  node_modules/.bin/vite preview --host 127.0.0.1 --port "$port" --strictPort >/dev/null 2>&1 & pid=$!
  for _ in $(seq 1 60); do curl -fs -o /dev/null "http://127.0.0.1:$port/" && break; sleep 0.5; done
  ALIS_UI_URL="http://127.0.0.1:$port" "$@"; rc=$?
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
  return $rc
}
run frontend/app-ui admin_requests_browser with_preview node tests/admin-requests.browser.mjs

if [ "$LIVE" = 1 ]; then
  echo "== live (owner-gated; refuses production Redis db heuristics)"
  run orchestrator run_live_suites env VENV=.venv scripts/run_live_suites.sh
fi
exit $fail
