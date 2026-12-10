"""Current-state, read-only localization of the stopped #267 preflight.

The owner streams this module and the pinned prepare diagnostic as bytes.  No
preflight, retry, rehearsal, backup, service change, HTTP request, database
query, or output file is performed.  Passing the implemented checks is not a
preflight approval: OMITTED_CHECKS is always included in the JSON report.
"""
import ast
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time
import types


SCHEMA = "amasi267_preflight_diagnostic_v1"
SOURCE_SHA = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
PREPARE_SHA256 = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
PREPARE_BYTES = 18756
PREPARED_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
PAIR = Path("/root/amasi-ovh-setup/continuation-267-e478f145-v1")
BASE_FILES = frozenset({"lock", "begin.json", "begin-complete.json"})
META_LOCK = Path("/run/lock/amasi-meta-catalog-267.lock")
MAX_SECONDS = 240
MAX_COMMAND_SECONDS = 15
MAX_COMMANDS = 600
MAX_STDOUT = 2 * 1024**2
MAX_STDERR = 65536
MAX_TOTAL_OUTPUT = 24 * 1024**2
MAX_REPORT = 65536
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")
CONTAINERS = ("amasi-cw-migration-rails", "amasi-cw-active-sidekiq",
              "amasi-cw-migration-postgres", "amasi-cw-migration-redis")
IMAGES = ("sha256:76a79237a45f065d7e0cb6c686526b478fb7fe851310d9a404667534bd0d2fe5",
          "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96")
NETWORKS = ("amasi-cw-migration-isolated", "amasi-chatwoot-frontend")
UNIT = "mezan-csa-agentbot.service"
UNITS = (UNIT, "amasi-meta-ingress.service", "amasi-chatwoot-active-backup.timer",
         "amasi-chatwoot-active-backup.service", "amasi-host-backup.service",
         "amasi-meta-catalog-267.service", "amasi-meta-catalog-267.timer")
GLOBAL_UNITS = ("amasi-monitoring.service", "amasi-host-backup.service")
META_UNITS = ("amasi-meta-catalog-267.service", "amasi-meta-catalog-267.timer")
OLD_PROPERTIES = ("LoadState", "ActiveState", "SubState", "MainPID", "User",
                  "DynamicUser", "Slice", "WorkingDirectory")
OLD_TEMPLATE = (
    '{"name":{{json .Name}},"image":{{json .Image}},'
    '"owner":{{json (index .Config.Labels "amasi.owner")}},'
    '"id":{{json .Id}},"pid":{{json .State.Pid}},"running":{{json .State.Running}},'
    '"network":{{json .HostConfig.NetworkMode}},"networks":{{json .NetworkSettings.Networks}},'
    '"restart":{{json .HostConfig.RestartPolicy.Name}}}'
)
STACK_TEMPLATE = ('{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},'
    '"Running":{{json .State.Running}},"Labels":{{json .Config.Labels}},'
    '"User":{{json .Config.User}},"Host":{{json .HostConfig}},'
    '"Networks":{{json .NetworkSettings.Networks}},"Mounts":{{json .Mounts}}}')
PROBE_TEMPLATE = ('{"id":{{json .Id}},"cmd":{{json .Config.Cmd}},'
    '"entrypoint":{{json .Config.Entrypoint}},"hostname":{{json .Config.Hostname}}}')
CHILD_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C",
             "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"}
STAGES = (
    "diagnostic_dependency", "program_authentication", "host_guard",
    "existing_shared_locks", "unchanged_frontier_before", "prepared_profile_pin",
    "prepared_profile_validation", "prior_profile", "prior_activation_binding",
    "probe_import", "stack_import", "successor_backup_import", "stack_host_guard",
    "network_guards", "environment_guard", "database_mount_proof", "ownership",
    "maintenance_services", "catalog_services", "successor_native_release",
    "spool_capacity", "accepted_runtime_import", "planner_import", "candidate_plan",
    "successor_runtime_validation", "candidate_config", "updater_import",
    "credential_metadata", "credential_validation", "acknowledged_latest_backup",
    "prospective_backup_capacity", "ledger_file_metadata", "database_container_identity",
    "cgroup_version", "prior_image_identity", "successor_image_identity",
    "meta_import", "rails_container_profile", "rails_environment",
    "sidekiq_container_profile", "sidekiq_environment", "desired_native_override",
    "loaded_prior_runtime", "global_helper_sources", "desired_activation_validation",
    "prior_profile_after", "stable_current_state", "unchanged_frontier_after",
)
OMITTED_CHECKS = (
    "isolated_image_schema_scan_creates_and_removes_containers",
    "meta_rehearsal_creates_and_removes_containers",
    "live_sqlite_ledger_queries_can_write_wal_shared_memory",
    "native_health_http_request",
    "redis_queue_exec_probe",
    "rails_owner_watermark_runner",
    "rails_bot_configuration_snapshot_runner",
    "inbox_and_attempt_stability_requires_omitted_live_queries",
    "preflight_proof_directory_and_file_creation",
)
FRAME_MODULES = frozenset({
    "diagnose267_preflight_host.py", "diagnose267_prepare_host.py",
    "activate267_host.py", "activate_stack_target.py", "observe_r7.py",
    "routine_backup_active.py", "native_launch.py", "helper267_build.py",
    "runtime267_plan.py", "meta267_plan.py", "meta267_host.py",
    "ledger267_readonly.py", "agentbot_update.py", "agentbot_runtime.py",
})
EXCEPTION_CLASSES = frozenset({
    "DiagnosticBlocked", "DiagnosticRejected", "DiagnosticDeadline", "PlanRejected",
    "Blocked", "Rejected", "HostRejected", "Stop", "ValueError", "TypeError",
    "KeyError", "AttributeError", "NameError", "IndexError", "UnicodeDecodeError",
    "UnicodeEncodeError", "JSONDecodeError", "ModuleNotFoundError", "ImportError",
    "SyntaxError", "FileNotFoundError", "PermissionError", "TimeoutError",
    "BlockingIOError", "OSError", "AssertionError", "RecursionError", "MemoryError",
    "Exception",
})
# Fixed public tokens only.  No arbitrary exception message is ever reported.
ERROR_CODES = frozenset({
    'ACCEPTED_IDENTITY_CHANGED',
    'ACCEPTED_IMAGE_IMPORT_FAILED',
    'ACCEPTED_IMAGE_OVERLAY_CHECK_FAILED',
    'ACCEPTED_RECEIPT_CHANGED',
    'ACCEPTED_RECEIPT_DUPLICATE_KEY',
    'ACCEPTED_RECEIPT_HASH_MISMATCH',
    'ACCEPTED_RECEIPT_IDENTITY_MISMATCH',
    'ACCEPTED_RECEIPT_NONFINITE',
    'ACCEPTED_RUNTIME_FILE_HASH_CHANGED',
    'ACCEPTED_RUNTIME_FILE_SET_CHANGED',
    'ACCEPTED_RUNTIME_OR_PURPOSE_KEYS_REJECTED',
    'ACCEPTED_RUNTIME_SCOPE_CHANGED',
    'ACCEPTED_SOURCE_CHANGED_DURING_READ',
    'ACCEPTED_SOURCE_DIRECTORY_NOT_PROTECTED',
    'ACCEPTED_SOURCE_FILE_HASH_MISMATCH',
    'ACCEPTED_SOURCE_FILE_NOT_PROTECTED',
    'ACCEPTED_SOURCE_FILE_SCOPE_INVALID',
    'ACCEPTED_SOURCE_FILE_SET_MISMATCH',
    'ACCEPTED_SOURCE_LINK_FORBIDDEN',
    'ACCEPTED_SOURCE_OPEN_RACE',
    'ACCEPTED_SOURCE_PATH_OR_HASH_INVALID',
    'ACCEPTED_SOURCE_SIZE_LIMIT',
    'ACCEPTED_SOURCE_SPECIAL_FILE_FORBIDDEN',
    'ACCEPTED_SOURCE_TREE_LIMIT',
    'ACCEPTED_TOOL_RECEIPT_MISMATCH',
    'ACCEPTED_UPDATER_CHANGED',
    'ACCEPTED_WORKER_COUNT_CHANGED',
    'ACCEPTED_WORKER_NAME_INVALID',
    'ACK_CIPHER_HASH_MISMATCH',
    'ACTIVATED_MEDIA_HASH_MISMATCH',
    'ACTIVATION_ALREADY_COMPLETED',
    'ACTIVATION_COMMAND_FAILED',
    'ACTIVATION_MANIFEST_CHANGED',
    'ACTIVATION_RECORD_CHANGED',
    'ACTIVE_APPLICATION_HARDENING_MISMATCH',
    'ACTIVE_APPLICATION_MOUNT_MISMATCH',
    'ACTIVE_CACHE_CHANGED',
    'ACTIVE_CACHE_SIZE_LIMIT',
    'ACTIVE_CONTAINER_MISSING',
    'ACTIVE_CONTAINER_NETWORK_CHANGED',
    'ACTIVE_CONTAINER_PROFILE_CHANGED',
    'ACTIVE_CONTAINER_PROFILE_DRIFT',
    'ACTIVE_DATABASE_ENV_MISMATCH',
    'ACTIVE_IMAGE_CHANGED',
    'ACTIVE_MEDIA_CHANGED_BEFORE_RESUME',
    'ACTIVE_NATIVE_ADAPTER_CHANGED',
    'ACTIVE_NATIVE_CLEANUP_INCOMPLETE',
    'ACTIVE_NATIVE_LAUNCH_COMMAND_CHANGED',
    'ACTIVE_NATIVE_PID_INVALID',
    'ACTIVE_NATIVE_PROCESS_MISSING',
    'ACTIVE_NATIVE_PROOF_INCOMPLETE',
    'ACTIVE_NATIVE_SOURCE_CHANGED',
    'ACTIVE_NATIVE_TRANSPORT_FAILED',
    'ACTIVE_NATIVE_UID_CHANGED',
    'ACTIVE_NATIVE_UNIT_CONTRACT_CHANGED',
    'ACTIVE_NETWORK_CHANGED',
    'ACTIVE_OWNER_PROOF_ALREADY_EXISTS',
    'ACTIVE_PROXY_REQUIRED',
    'ACTIVE_RECOVERY_DEADLINE',
    'ACTIVE_REDIS_URL_MISMATCH',
    'ACTIVE_SERVICES_CHANGED',
    'ACTIVE_SIDEKIQ_CONTRACT_CHANGED',
    'ACTIVE_SQLITE_COUNTS_INVALID',
    'ACTIVE_SQLITE_CRITICAL_LEDGER_MISSING',
    'ACTIVE_SQLITE_METADATA_INVALID',
    'ACTIVE_SQLITE_PATH_INVALID',
    'ACTIVE_SQLITE_SIZE_LIMIT',
    'ACTIVE_SQLITE_SNAPSHOT_CORRUPT',
    'ACTIVE_SQLITE_TABLE_NAME_INVALID',
    'ACTIVE_STACK_NOT_RUNNING',
    'ACTIVE_STATE_CHANGED',
    'ACTIVE_STATE_DIRECTORY_INVALID',
    'ACTIVE_STATE_FILE_INVALID',
    'ACTIVE_STATE_METADATA_INVALID',
    'ACTIVE_STATE_PROFILE_CHANGED',
    'ADDITIONAL_NATIVE_SENDER',
    'ADDITIONAL_SIDEKIQ_SENDER',
    'AGE_AUTHENTICATED_DECRYPTION_FAILED',
    'AGE_ENCRYPTION_FAILED',
    'AGE_RECIPIENT_INVALID',
    'AMASI267_BACKUP_CAPTURE_FAILED',
    'APPLICATION_IDENTITY_INVALID',
    'APPROVED_BANK_CHANGED',
    'APPROVED_BANK_REQUIRED',
    'APPROVED_PARENT_HELPER_DIRECTORY_REQUIRED',
    'APPROVED_PARENT_HELPER_HASH_REQUIRED',
    'ARCHIVE_CHANGED',
    'ARCHIVE_GREW',
    'ARCHIVE_HASH_CHANGED',
    'ARCHIVE_MEMBER_HASH_SET_MISMATCH',
    'ARCHIVE_SIZE_CHANGED',
    'ARGUMENTS_INVALID',
    'ATOMIC_TARGET_DRIFT',
    'AWARE_TIMESTAMP_REQUIRED',
    'BACKUP_ARCHIVE_FORMAT_INVALID',
    'BACKUP_ARCHIVE_HASH_INVALID',
    'BACKUP_ARCHIVE_SIZE_INVALID',
    'BACKUP_CIPHERTEXT_NOT_PRIVATE',
    'BACKUP_DEADLINE_EXCEEDED',
    'BACKUP_DIGEST_INVALID',
    'BACKUP_ENTRY_LIMIT',
    'BACKUP_EXPORT_NOT_MATCHED',
    'BACKUP_FILE_INVALID',
    'BACKUP_LINK_ESCAPE',
    'BACKUP_METADATA_COUNT_INVALID',
    'BACKUP_METADATA_INVALID',
    'BACKUP_METADATA_NAME_INVALID',
    'BACKUP_METADATA_NAME_MISMATCH',
    'BACKUP_NODE_IDENTITY_PATH_FORBIDDEN',
    'BACKUP_RETENTION_CAP_REACHED',
    'BACKUP_SCOPE_CHANGED',
    'BACKUP_SERVICE_BUSY',
    'BACKUP_SERVICE_NOT_IDLE',
    'BACKUP_SNAPSHOT_INVALID',
    'BACKUP_SNAPSHOT_NAME_INVALID',
    'BACKUP_SOURCE_CHANGED',
    'BACKUP_SOURCE_DIRECTORY_INVALID',
    'BACKUP_SOURCE_RACE',
    'BACKUP_SPECIAL_FILE_FORBIDDEN',
    'BACKUP_SPOOL_NOT_STATIC',
    'BACKUP_SPOOL_OUTSIDE_REVIEWED_ROOT',
    'BACKUP_SPOOL_PRIVATE_DIRECTORY_INVALID',
    'BACKUP_TIMER_NOT_ACTIVE',
    'BACKUP_TIMER_PAUSE_FAILED',
    'BACKUP_TIMER_RESUME_FAILED',
    'BACKUP_TIMER_RESUME_UNVERIFIED',
    'BACKUP_TIMESTAMP_FUTURE',
    'BACKUP_TIMESTAMP_INVALID',
    'BACKUP_TIME_INVALID',
    'BOT_ID_INVALID',
    'BUDGET_CAP_INVALID',
    'BUNDLE_FILE_SET_CHANGED',
    'BUNDLE_SPECIAL_FILE',
    'BUNDLE_SYMLINK',
    'CANDIDATE_CREATE_ARGS_CHANGED',
    'CANDIDATE_CREATE_FAILED',
    'CANDIDATE_FRONT_NETWORK_FAILED',
    'CANDIDATE_FULL_PROFILE_CHANGED',
    'CANDIDATE_FULL_PROFILE_DIFF',
    'CANDIDATE_IDENTITY_CHANGED',
    'CANDIDATE_ID_INVALID',
    'CANDIDATE_PREVIOUSLY_STARTED',
    'CANDIDATE_PROFILE_DRIFT',
    'CANDIDATE_RESTART_POLICY_CHANGED',
    'CANDIDATE_STARTED_OR_CHANGED',
    'CAPTURE_ALREADY_RUNNING',
    'CATALOG_MAINTENANCE_ALREADY_ACTIVE',
    'CATALOG_MEDIA_CHANGED',
    'CATALOG_TIMER_START_FAILED',
    'CGROUP_V2_REQUIRED',
    'CHECK_ONLY_OVERRIDE_CHANGED',
    'CIPHERTEXT_CHANGED_DURING_VERIFICATION',
    'CIPHERTEXT_FILE_CHANGED',
    'COMBINED_MANIFEST_HASH_MISMATCH',
    'COMBINED_NONFINITE',
    'COMBINED_PROVENANCE_CHANGED_DURING_CHECK',
    'COMBINED_PROVENANCE_MISMATCH',
    'COMBINED_SCRATCH_LIMIT',
    'COMPONENT_CAPTURE_FAILED',
    'COMPONENT_SIZE_LIMIT',
    'CONFIG_PLAN_CHANGED',
    'CONTAINER_IDENTITY_CHANGED',
    'CONTAINER_IDENTITY_INVALID',
    'CONTAINER_ID_INVALID',
    'CONTAINER_INSPECT_FAILED',
    'CONTAINER_NAME_ALREADY_EXISTS',
    'CONTAINER_OBSERVATION_LIMIT',
    'CONTAINER_RUNNING_STATE_INVALID',
    'CONTROLLER_PATH_CHANGED',
    'COPIED_NATIVE_STATE_HASH_MISMATCH',
    'COPIED_STATE_CHANGED_BEFORE_NATIVE_RESUME',
    'COUNTS_INVALID',
    'CREATED_CONTAINER_ID_INVALID',
    'CREDENTIAL_NAME_INVALID',
    'CUTOVER_TIMESTAMP_INVALID',
    'CW_PROFILE_NOT_VERIFIED',
    'DATABASE_HEADER_INVALID',
    'DATABASE_IDENTITY_CHANGED_DURING_SWITCH',
    'DATABASE_MAGIC_INVALID',
    'DATABASE_MEMORY_LIMIT',
    'DATABASE_OR_QUEUE_SCHEMA_DIFF',
    'DATASET_LENGTH_OR_HASH_MISMATCH',
    'DATASET_SIZE_LIMIT',
    'DATASET_STREAM_LIMIT',
    'DATA_TREE_LIMIT',
    'DEDICATED_ACTIVE_ARCHIVE_REQUIRED',
    'DIRECTORY_PAYLOAD_INVALID',
    'DOCKER_ENV_OVERRIDE_FORBIDDEN',
    'DOCKER_OVERRIDE_FORBIDDEN',
    'DOCKER_ROOT_UNAVAILABLE',
    'DUMP_FORMAT_INVALID',
    'DUPLICATE_CREDENTIAL_BINDING',
    'DUPLICATE_JSON_KEY',
    'DUPLICATE_MEDIA_MANIFEST_ENTRY',
    'DUPLICATE_OR_EXCESS_MEMBERS',
    'EARLY_RESUME_FAILED',
    'EFFECTIVE_CREDENTIAL_SCOPE_CHANGED',
    'EMPTY_CIPHERTEXT',
    'ENVIRONMENT_INVALID',
    'ENV_FORMAT_INVALID',
    'ENV_RUBYOPT_OVERRIDE_FORBIDDEN',
    'ENV_SCOPE_INVALID',
    'EXCLUSIVE_ACTIVE_OWNERSHIP_INVALID',
    'EXCLUSIVE_TARGET_APPEARED',
    'EXCLUSIVE_TARGET_EXISTS',
    'EXISTING_OWNER_METHOD_HASH_CHANGED',
    'EXISTING_SWITCH_INTENT_REVIEW_REQUIRED',
    'EXPECTED_CIPHERTEXT_MISMATCH',
    'EXPECTED_CIPHER_HASH_INVALID',
    'EXPECTED_DATASET_LIMIT',
    'EXPIRED_PREDECESSOR_HEALTH_NOT_RESTORED',
    'EXPLICIT_SINGLE_STAGE_REQUIRED',
    'EXPORT_CIPHER_HASH_MISMATCH',
    'EXTRACTION_SCOPE_PROOF_REQUIRED',
    'FENCES_OR_QUEUE_CHANGED_BEFORE_START',
    'FENCE_OR_ATTEMPT_CHANGED',
    'FENCE_OR_ATTEMPT_CHANGED_BEFORE_INGRESS',
    'FENCE_SUMMARY_INVALID',
    'FILESYSTEM_METRICS_UNAVAILABLE',
    'FILE_CHANGED',
    'FILE_PIN_CHANGED',
    'FINALIZE_CONTAINER_CHANGED',
    'FINALIZE_FULL_PROFILE_CHANGED',
    'FINALIZE_LEDGER_REPLACED',
    'FINALIZE_STATE_CHANGED',
    'FINAL_DATABASE_PROOF_REQUIRED',
    'FINAL_DESCRIPTOR_AMBIGUOUS',
    'FINAL_DESCRIPTOR_NOT_ACCEPTED',
    'FINAL_DESCRIPTOR_PROVENANCE_MISMATCH',
    'FINAL_NATIVE_STATE_HASH_MISMATCH',
    'FINAL_OWNERSHIP_REQUIRED',
    'FINAL_STATE_DESCRIPTOR_AMBIGUOUS',
    'FINAL_STATE_DESCRIPTOR_MISMATCH',
    'FINAL_STATE_FILE_SCOPE_INVALID',
    'FIVE_STATE_FILES_REQUIRED',
    'FRAME_HEADER_LIMIT',
    'FRAME_PAYLOAD_HASH_MISMATCH',
    'FRAME_TOTAL_LIMIT',
    'FRAME_TRAILING_BYTES',
    'FRAME_TRUNCATED',
    'FRESH_BACKUP_REQUIRED',
    'FRESH_CUTOVER_PROOF_REQUIRED',
    'FRESH_DATABASE_DATA_MOUNT_REQUIRED',
    'FRESH_MEDIA_MOVE_NOT_COMPLETED',
    'FROZEN_LAB_HELPER_INVALID',
    'GENERATED_HELPER_DRIFT',
    'GLOBAL_HELPER_EXECSTART_INVALID',
    'GLOBAL_HELPER_EXECSTART_NOT_UNIQUE',
    'HEADER_PROFILE_INVALID',
    'HEADER_SIZE_INVALID',
    'HELPER_DIGEST_INVALID',
    'HELPER_SET_CHANGED',
    'HISTORICAL_DELTA_CHANGED',
    'HISTORICAL_WORKER_DELTA_HASH_MISMATCH',
    'HOST_BACKUP_ACTIVE_SOURCE_PIN_NOT_MATCHED',
    'HOST_BACKUP_UNIT_NOT_LOADED',
    'IMAGE_ARCHIVE_NAME',
    'IMAGE_IDENTITY_CHANGED',
    'IMAGE_INSPECT_FAILED',
    'IMAGE_OVERLAY_BYTES_CHANGED',
    'INBOX_METADATA_INVALID',
    'INBOX_METADATA_MISSING',
    'INBOX_NATIVE_READ_FAILED',
    'INCOMPATIBLE_FLAG_ENABLED',
    'INERT_ALIAS_CHANGED',
    'INERT_CLEANUP_FAILED',
    'INERT_CLEANUP_REVIEW_REQUIRED',
    'INERT_CREATE_ARGUMENTS_CHANGED',
    'INERT_CREATE_FAILED',
    'INERT_ID_INVALID',
    'INERT_PROFILE_INVALID',
    'INGRESS_OR_BACKUP_NOT_PAUSED',
    'INGRESS_PAUSE_FAILED',
    'INGRESS_RESUMED_TOO_EARLY',
    'INGRESS_RESUME_FAILED',
    'INGRESS_RESUME_UNVERIFIED',
    'INSUFFICIENT_IMAGE_SPACE',
    'INSUFFICIENT_SAFE_IMPORT_SPACE',
    'INVALID_JSON',
    'INVALID_TREE_INPUT',
    'ISOLATED_SCHEMA_READ_FAILED',
    'JSON_BYTES_INVALID',
    'KNOWLEDGE_PLAN_CHANGED',
    'LATEST_BACKUP_PROFILE_CHANGED',
    'LATEST_METADATA_ALIAS_MISMATCH',
    'LATEST_R7_BACKUP_NOT_EXPORTED',
    'LIVE_LEDGER_REPLACED',
    'LOADED_CREDENTIAL_DIRECTORY_CHANGED',
    'LOADED_FULL34_BANK_MISSING',
    'LOADED_PROCESS_CHANGED_DURING_READBACK',
    'LOADED_PROCESS_IDENTITY_CHANGED',
    'LOADED_PURPOSE_CREDENTIAL_CHANGED',
    'LOADED_RUNTIME_NOT_MATCHED',
    'LOADED_UNIT_IDENTITY_CHANGED',
    'LOCAL_APPLICATION_READINESS_FAILED',
    'LOCAL_EXECUTION_UNAVAILABLE',
    'LOCAL_OPERATION_TIMEOUT',
    'LOCAL_OUTPUT_LIMIT',
    'LOCAL_ROUTINE_ENTRY_INVALID',
    'LOCAL_ROUTINE_RETENTION_CAP_REACHED',
    'LOCK_FILE_INVALID',
    'LOCK_INVALID',
    'MACHINE_IDENTITY_MISMATCH',
    'MAINTENANCE_ALREADY_STARTED',
    'MAINTENANCE_RELOAD_FAILED',
    'MAINTENANCE_REQUIRES_IDLE_SENDER_AND_QUEUES',
    'MAINTENANCE_SERVICES_NOT_READY',
    'MAINTENANCE_UNIT_SCOPE',
    'MANIFEST_FILE_DUPLICATE',
    'MANIFEST_FILE_HASH_INVALID',
    'MANIFEST_FILE_INVALID',
    'MANIFEST_FILE_SET_INVALID',
    'MANIFEST_IDENTITY_CHANGED',
    'MANIFEST_MEMORY_LIMIT',
    'MANIFEST_METADATA_MISMATCH',
    'MANIFEST_PROFILE_INVALID',
    'MASTER_SOURCE_FILE_INVALID',
    'MATCHING_PENDING_NATIVE_INTENT_REQUIRED',
    'MEDIA_CHANGED_DURING_PERMISSIONS',
    'MEDIA_MANIFEST_INVALID',
    'MEDIA_MOVE_MUST_BE_SAME_FILESYSTEM',
    'MEMBER_PATH_INVALID',
    'MEMBER_SIZE_INVALID',
    'MEMBER_STREAM_MISSING',
    'MEMBER_TRUNCATED',
    'MEMORY_METRICS_UNAVAILABLE',
    'METADATA_TIMESTAMP_INVALID',
    'META_ACCEPTANCE_REQUIRED',
    'META_IMAGE_CLOSURE_CHANGED',
    'META_OVERLAY_SET_INCOMPLETE',
    'MONITOR_ACTIVE_SOURCE_PIN_NOT_MATCHED',
    'MONITOR_STATE_DIRECTORY_INVALID',
    'MONITOR_STATE_INVALID',
    'MONITOR_UNIT_NOT_LOADED',
    'MOUNTED_CREDENTIAL_CHANGED',
    'MOUNTED_CREDENTIAL_INVALID',
    'MOUNTED_RUBY_ADAPTER_STILL_OLD',
    'NATIVE_ACTIVATION_PROOF_REQUIRED',
    'NATIVE_ALREADY_ACTIVATED',
    'NATIVE_DROPIN_SCOPE_CHANGED',
    'NATIVE_HEALTH_NOT_READY',
    'NATIVE_HEALTH_PROFILE_CHANGED',
    'NATIVE_HEALTH_UNAVAILABLE',
    'NATIVE_HTTPS_HOST_NOT_APPROVED',
    'NATIVE_HTTPS_PORT_NOT_APPROVED',
    'NATIVE_HTTPS_ROUTE_CHANGED',
    'NATIVE_HTTPS_SOURCE_BIND_FORBIDDEN',
    'NATIVE_LAUNCH_ARGUMENTS_INVALID',
    'NATIVE_LAUNCH_PIN_CHANGED',
    'NATIVE_LAUNCH_SHAPE_CHANGED',
    'NATIVE_MUST_BE_INACTIVE',
    'NATIVE_NESTED_OR_RETARGETED_TUNNEL_FORBIDDEN',
    'NATIVE_OVERRIDE_ANCHOR_CHANGED',
    'NATIVE_OVERRIDE_DIRECTIVE_AMBIGUOUS',
    'NATIVE_PID_CHANGED',
    'NATIVE_PID_INVALID',
    'NATIVE_PROC_STAT_INVALID',
    'NATIVE_PROXY_ENVIRONMENT_FORBIDDEN',
    'NATIVE_SCOPE_CHANGED',
    'NATIVE_STATE_MUST_BE_EMPTY',
    'NATIVE_STDLIB_TUNNEL_HEADERS_UNEXPECTED',
    'NATIVE_TRANSPORT_ALREADY_PATCHED',
    'NATIVE_UID_CHANGED',
    'NATIVE_UNIT_CHANGED',
    'NATIVE_UNIT_NOT_RUNNING',
    'NATIVE_VERIFIED_TLS_REQUIRED',
    'NEW_BACKUP_IDENTITY_MISMATCH',
    'NEW_NATIVE_START_FAILED',
    'NEW_OFFHOST_EXPORT_NOT_BOUND',
    'NEW_RAILS_START_FAILED',
    'NEW_SIDEKIQ_START_FAILED',
    'NEW_UNIT_WORKDIR_MISMATCH',
    'NODE_IDENTITY_IN_APP_ARCHIVE',
    'NONFINITE_JSON',
    'OBSERVATION_IDENTITY_CHANGED',
    'OBSERVE_ONLY_REQUIRED',
    'OFFHOST_ACK_BINDING_INVALID',
    'OFFHOST_BACKUP_NOT_BOUND',
    'OFFHOST_BACKUP_TIME_CHANGED',
    'OLD_ACTIVATION_RECORD_CHANGED',
    'OLD_APPLICATION_STOP_FAILED',
    'OLD_CONTAINER_IDENTITY_CHANGED',
    'OLD_CONTAINER_NOT_STOPPED',
    'OLD_LAUNCH_REFERENCE_REMAINS',
    'OLD_NATIVE_NOT_STOPPED',
    'OLD_NATIVE_STOP_FAILED',
    'OLD_PRESERVED_IDENTITY_CHANGED',
    'OLD_SERVICES_NOT_READY',
    'ONE_OR_MORE_PINGS_FAILED',
    'ONLINE_SQLITE_SNAPSHOT_PROOF_MISSING',
    'OPEN_CUTOVER_WINDOW_CHANGED',
    'OPEN_RUNTIME_SCOPE_CHANGED',
    'OPEN_RUNTIME_TEMPLATE_CHANGED',
    'OPEN_TEST_SCOPE_CHANGED',
    'OPEN_WINDOW_INVALID',
    'ORIGINAL_CREDENTIAL_DROPIN_CHANGED',
    'ORIGINAL_NATIVE_CREDENTIALS_CHANGED',
    'ORIGINAL_NATIVE_UNIT_CHANGED',
    'OUTPUT_INVENTORY_CHANGED',
    'OVERLAY_PATH_OR_DIGEST_INVALID',
    'OVH_NATIVE_OVERRIDE_CHANGED',
    'OWNED_CONTAINER_REQUIRED',
    'OWNED_NETWORK_REQUIRED',
    'OWNED_PLAINTEXT_CLEANUP_FAILED',
    'OWNED_SCRATCH_EXTRA_FILE',
    'OWNED_SCRATCH_PATH_INVALID',
    'OWNED_SQLITE_SCRATCH_EXTRA_FILE',
    'OWNERSHIP_CHANGED',
    'OWNERSHIP_CHANGED_DURING_SWITCH',
    'OWNER_CHANGED_BEFORE_CUTOVER',
    'OWNER_CHANGED_BEFORE_SWITCH',
    'OWNER_CHANGED_DURING_FINAL_META_REFRESH',
    'OWNER_CHANGED_DURING_META_REFRESH',
    'OWNER_CHANGED_ON_NEW_RAILS',
    'OWNER_OR_ATTEMPT_CHANGED_DURING_PREFLIGHT',
    'PARTIAL_LOCAL_ROUTINE_EXPORT_REQUIRES_REVIEW',
    'PARTIAL_NATIVE_FENCE_FAILED',
    'PARTIAL_SIDEKIQ_FENCE_FAILED',
    'PARTIAL_SIDEKIQ_IDENTITY_CHANGED',
    'PG_SCHEMA_PROFILE_CHANGED',
    'PG_SNAPSHOT_CLOSE_FAILED',
    'PG_SNAPSHOT_QUERY_FAILED',
    'PG_SNAPSHOT_TOKEN_INVALID',
    'PING_BODY_SCOPE_INVALID',
    'PING_BODY_SIZE_INVALID',
    'PING_NOT_ACCEPTED',
    'PING_PERCENTAGES_INVALID',
    'PING_TRANSPORT_FAILED',
    'PINNED_ROUTINE_COMMAND_FAILED',
    'POSTGRES_SNAPSHOT_PROOF_MISSING',
    'PREPARED_HELPER_SET_CHANGED',
    'PREPARED_PROFILE_CHANGED',
    'PREPARED_TEMPLATE_CHANGED',
    'PRESERVED_CONTAINER_CHANGED',
    'PRESERVED_MEDIA_ALREADY_EXISTS',
    'PRESTART_ROLLBACK_NOT_AUTHORIZED',
    'PRIOR_ACTIVATION_CHANGED',
    'PRIOR_BACKUP_CAPTURE_FAILED',
    'PRIOR_CHANGED_DURING_PREPARATION',
    'PRIOR_CONTAINER_CHANGED',
    'PRIOR_CONTAINER_DRIFT',
    'PRIOR_CREDENTIAL_SCOPE_CHANGED',
    'PRIOR_HELPER_CHANGED',
    'PRIOR_PILOT_CHANGED',
    'PRIOR_PROFILE_CHANGED',
    'PRIOR_RUNTIME_DRIFT',
    'PRIOR_RUNTIME_TEMPLATE_CHANGED',
    'PRIOR_SCOPE_CHANGED',
    'PRIOR_TESTER_CHANGED',
    'PRIOR_WINDOW_INVALID',
    'PRIVATE_FILE_INVALID',
    'PRIVATE_JSON_INVALID',
    'PROCESS_OBSERVATION_LIMIT',
    'PROC_FILE_INVALID',
    'PROC_OUTPUT_LIMIT',
    'PROFILE_CHANGED_DURING_PREFLIGHT',
    'PROFILE_IDENTITY_CHANGED',
    'PROTECTED_ARCHIVE_REQUIRED',
    'PROTECTED_DIRECTORY_INVALID',
    'PROTECTED_DIRECTORY_REQUIRED',
    'PROTECTED_FILE_HASH_CHANGED',
    'PROTECTED_FILE_INVALID',
    'PROTECTED_FILE_REQUIRED',
    'PUBLIC_CALLBACK_AND_SOURCE_RELAY_APPROVAL_REQUIRED',
    'PUBLISHED_MANIFEST_CHANGED',
    'PURPOSE_KEYS_NOT_VERIFIED',
    'QUARANTINE_REQUIRED',
    'QUEUE_OR_BUDGET_NOT_IDLE',
    'QUEUE_STATUS_INVALID',
    'R7_BACKUP_FRESHNESS_FAILED',
    'R7_BACKUP_NOT_FRESH',
    'R7_NATIVE_OVERRIDE_CHANGED',
    'R7_NATIVE_UNIT_CHANGED',
    'R7_PROFILE_CHANGED_DURING_REVIEW',
    'R7_PROFILE_IDENTITY_CHANGED',
    'READ_ONLY_COMMAND_FAILED',
    'READ_ONLY_OPERATION_REQUIRED',
    'READ_SIZE_INVALID',
    'REAL_OWNER_CONSOLE_REQUIRED',
    'RECEIPT_HASH_CHANGED',
    'RECEIPT_HASH_MISMATCH',
    'RECEIPT_IDENTITY_CHANGED',
    'RECOVERY_DATABASE_SET_MISSING',
    'RECOVERY_RUN_NOT_TMPFS',
    'REGULAR_LINK_FORBIDDEN',
    'REMOTE_HELPER_PIN_INVALID',
    'RESUME_NOT_VERIFIED',
    'RETAINED_DATABASE_MEMORY_LIMIT',
    'RETAINED_ROUTINE_EXPORT_MISMATCH',
    'RETIRED_CONTAINER_NOT_FENCED',
    'ROLLBACK_CONTAINER_PROFILE_MISMATCH',
    'ROLLBACK_FILE_DRIFT',
    'ROLLBACK_INERT_REMOVE_FAILED',
    'ROLLBACK_NATIVE_NOT_STOPPED',
    'ROLLBACK_RESUME_UNVERIFIED',
    'ROOT_REQUIRED',
    'ROUTINE_CIPHER_STAT_INVALID',
    'ROUTINE_COMPONENT_METADATA_INVALID',
    'ROUTINE_COUNTS_METADATA_INVALID',
    'ROUTINE_EXPORT_HASH_OR_TRANSPORT_FAILED',
    'ROUTINE_EXPORT_SIZE_EXCEEDED',
    'ROUTINE_FILE_COUNT_INVALID',
    'ROUTINE_FINAL_HASH_OR_COLLISION',
    'ROUTINE_METADATA_HASH_OR_SIZE_INVALID',
    'ROUTINE_METADATA_PROFILE_INVALID',
    'ROUTINE_REMOTE_ACK_INVALID',
    'ROUTINE_REMOTE_SNAPSHOT_STALE',
    'ROUTINE_SCOPE_CHANGED',
    'RUBY_ADAPTER_PIN_MISMATCH',
    'RUNTIME_AUTHORITY_CHANGED',
    'RUNTIME_CAPS_CHANGED',
    'RUNTIME_CHANGED_DURING_SWITCH',
    'RUNTIME_PATH_INVALID',
    'RUNTIME_PILOT_CHANGED',
    'RUNTIME_SCOPE_CHANGED',
    'SHARED_WRITE_START_BARRIER_MISSING',
    'SIDEKIQ_DRAIN_FAILED',
    'SIDEKIQ_HEALTH_NOT_READY',
    'SIDEKIQ_QUIET_FAILED',
    'SNAPSHOT_ID_INVALID',
    'SNAPSHOT_METADATA_INVALID',
    'SOURCE_AST_ANCHOR_CHANGED',
    'SOURCE_CRYPTO_CHANGED',
    'SOURCE_DESCRIPTOR_SCOPE_INVALID',
    'SOURCE_HASH_MISMATCH',
    'SOURCE_INVENTORY_CHANGED',
    'SOURCE_LITERAL_CHANGED',
    'SOURCE_MARKER_CAPTURE_HASH_MISMATCH',
    'SOURCE_NUL_FORBIDDEN',
    'SOURCE_ONLY_RETIREMENT_MARKER_INVALID',
    'SOURCE_RETIREMENT_MARKER_ON_TARGET',
    'SOURCE_TEXT_ANCHOR_CHANGED',
    'SPOOL_ENTRY_INVALID',
    'SQLITE_CRITICAL_LEDGER_MISSING',
    'SQLITE_HEADER_INVALID',
    'SQLITE_MANIFEST_HASH_MISMATCH',
    'SQLITE_MANIFEST_SET_INVALID',
    'SQLITE_NATIVE_PROOF_INCOMPLETE',
    'SQLITE_NATIVE_PROOF_MISSING',
    'SQLITE_RESTORED_FILE_HASH_MISMATCH',
    'SQLITE_RESTORE_COUNTS_MISMATCH',
    'SQLITE_RESTORE_INTEGRITY_FAILED',
    'SQLITE_RESTORE_LEDGER_COUNTS_MISMATCH',
    'SQLITE_RESTORE_SCHEMA_MISMATCH',
    'SQLITE_RESTORE_TABLE_INVALID',
    'SQLITE_SET_INVALID',
    'SQLITE_STATUS_COUNTS_INVALID',
    'STAGED_FILE_CHANGED',
    'STAGED_FILE_SET_CHANGED',
    'STAGED_PATH_COLLISION',
    'STATE_LEDGER_NOT_PROTECTED',
    'STATE_TRANSFER_ID_INVALID',
    'STOREFRONT_HTTPS_HOST_NOT_APPROVED',
    'STOREFRONT_TRANSPORT_SCOPE_CHANGED',
    'STREAM_READ_REQUEST_INVALID',
    'SYMLINK_ROOT_ESCAPE',
    'SYMLINK_TARGET_INVALID',
    'SYMLINK_TOPOLOGY_INVALID',
    'SYSTEMD_RELOAD_FAILED',
    'TEMPLATE_DIGEST_INVALID',
    'TREE_SPECIAL_FILE',
    'TREE_SYMLINK',
    'UNBOUND_MODULE',
    'UNBOUND_PROGRAM_PACKAGE',
    'UNEXPECTED_DEFINITION_SET_CHANGE',
    'UNEXPECTED_HELPER_LOGIC_CHANGE',
    'UNEXPECTED_INGRESS_STATE',
    'UNEXPECTED_REHEARSAL_NETWORK',
    'UNIT_QUERY_FAILED',
    'UNSAFE_DIRECTORY',
    'UNSAFE_FILE',
    'UNSAFE_OOM_POLICY',
    'UNSUPPORTED_ARCHIVE_MEMBER',
    'V2_ACTIVATION_EVIDENCE_REQUIRED',
    'V2_PRIVATE_OR_DEDUPE_LEDGER_MISSING',
    'WINDOWS_HELPER_DIGEST_INVALID',
    'WORKER_CLOSURE_CHANGED',
    'WORKER_FILE_SET_CHANGED',
    'WORKER_MANIFEST_DIGEST_INVALID',
    'WORKER_PATH_INVALID',
    'WORKER_PATH_OR_DIGEST_INVALID',
    'WORKER_PROVENANCE_MISSING_FROM_ARCHIVE',
    'WORKER_SPECIAL_FILE',
    'WORKER_SYMLINK',
    'WRONG_ACCEPTED_CHECKS',
    'WRONG_ACCEPTED_RECEIPT',
    'WRONG_ACCEPTED_SOURCE',
    'WRONG_ACTIVATION_HOST',
    'WRONG_BACKUP_HOST',
    'WRONG_HOST',
    'WRONG_RECOVERY_HOST',
    'WRONG_WORKER_INVENTORY',
    'ZIP_DUPLICATE_OR_COUNT',
    'ZIP_EXTRA_DIRECTORY',
    'ZIP_FILE_INVALID',
    'ZIP_FILE_SET_CHANGED',
    'ZIP_PATH_INVALID',
    'ZIP_RECEIPT_MISSING',
    'ZIP_RECEIPT_SIZE',
    'ZIP_SOURCE_TOO_LARGE',
    'accepted_rails_container_required',
    'accepted_release_mismatch',
    'accepted_runtime_parser_rejected',
    'activation_mismatch',
    'age_encryption_failed_or_incompatible_recipient',
    'age_not_executable',
    'application_backup_not_implemented',
    'approved_bank_count_mismatch',
    'approved_bank_digest_mismatch',
    'approved_bank_file_hash_mismatch',
    'approved_bank_validator_rejected',
    'authenticated_frame_source_invalid',
    'authenticated_module_changed',
    'bank_amount_only_requires_private_receipts',
    'bank_receipt_requires_assisted_order',
    'bot_operation_failed',
    'bot_output_invalid',
    'bot_request_invalid',
    'bot_scope_invalid',
    'bot_snapshot_invalid',
    'candidate_encoding_rejected',
    'candidate_start_intent_required',
    'coaching_requires_owner_test_dialogue',
    'command_output_limit',
    'command_scope_invalid',
    'command_timeout',
    'composition_requires_isolated_read_test',
    'composition_requires_single_owner_read_rehearsal',
    'config_capture_limit',
    'config_changed_during_capture',
    'config_topology_changed_during_capture',
    'configure_verified_machine_id',
    'container_identity_invalid',
    'container_observation_failed',
    'container_observation_invalid',
    'container_profile_invalid',
    'control_file_too_large',
    'create_args_invalid',
    'credential_changed',
    'credential_inventory_changed',
    'credential_metadata_rejected',
    'current_state_changed',
    'database_connection_forbidden',
    'diagnostic_dependency_changed',
    'diagnostic_time_limit',
    'disabled_config_must_not_authorize',
    'duplicate_json_key',
    'encrypted_archive_size_limit',
    'environment_duplicate_or_invalid',
    'environment_invalid',
    'existing_archive_hash_mismatch',
    'existing_catalog_knowledge_changed',
    'existing_export_receipt_mismatch',
    'existing_history_and_handoff_required',
    'existing_lock_invalid',
    'existing_open_composition_required',
    'existing_timer_forbidden',
    'expected_running_rails_required',
    'export_archive_hash_mismatch',
    'export_receipt_hash_mismatch',
    'file_changed',
    'file_not_found',
    'file_pin_changed',
    'import_rejected',
    'index_output_invalid',
    'index_request_invalid',
    'inert_network_required',
    'insufficient_disk_headroom',
    'invalid_age_binary',
    'invalid_bot_config',
    'invalid_bot_scope',
    'invalid_coaching_bank',
    'invalid_coaching_digest',
    'invalid_config',
    'invalid_config_json',
    'invalid_config_type',
    'invalid_container_observation',
    'invalid_environment',
    'invalid_export_receipt',
    'invalid_facts',
    'invalid_index_proof',
    'invalid_input_bytes',
    'invalid_json',
    'invalid_json_constant',
    'invalid_json_object',
    'invalid_managed_bot_flag',
    'invalid_owner_test_window',
    'invalid_profile_proof',
    'invalid_program_members',
    'invalid_rehearsal_window',
    'invalid_request_id',
    'invalid_retention_receipt',
    'invalid_retention_timestamp',
    'invalid_reviewed_guidance',
    'invalid_runner_output',
    'invalid_runner_scope',
    'invalid_runtime_scope',
    'invalid_snapshot_id',
    'invalid_v2_pilot_configuration',
    'invalid_v2_pilot_scope_or_budget',
    'invalid_v2_pilot_testers',
    'invalid_v2_source_credentials',
    'json_invalid',
    'lock_busy',
    'lock_invalid',
    'managed_environment_conflict',
    'metadata_archive_mismatch',
    'metadata_identity_mismatch',
    'mezan_catalog_requires_product_reads',
    'module_not_found',
    'module_pin_invalid',
    'module_pin_mismatch',
    'native_credentials_invalid',
    'native_identity_invalid',
    'native_meta_requires_reviewed_v2_scope',
    'native_pid_invalid',
    'native_runtime_readback_mismatch',
    'network_forbidden',
    'no_host_config_found',
    'not_age_ciphertext',
    'observed_caps_changed',
    'observed_predecessor_changed',
    'one_native_age_public_recipient_required',
    'operation_timed_out',
    'output_limit',
    'pair_frontier_changed',
    'permission_denied',
    'pinned_module_unavailable',
    'prepared_profile_pin_changed',
    'prior_runtime_hash_mismatch',
    'private_authority_changed',
    'private_file_mode',
    'process_forbidden',
    'program_inventory_changed',
    'prospective_cutover_required',
    'protected_file_changed',
    'protected_file_invalid',
    'protected_path_invalid',
    'rails_environment_mismatch',
    'rails_execution_unavailable',
    'rails_identity_changed_after_operation',
    'rails_identity_changed_before_operation',
    'rails_observation_unavailable',
    'rails_output_invalid',
    'read_command_count_limit',
    'read_command_failed',
    'read_command_forbidden',
    'read_only_violation',
    'read_output_limit',
    'refresh_template_invalid',
    'retention_archive_hash_mismatch',
    'reviewed_environment_args_changed',
    'root_required',
    'ruby_syntax_check_failed',
    'ruby_syntax_check_unavailable',
    'runtime_changed_during_refresh',
    'runtime_import_already_loaded',
    'runtime_import_outside_accepted_worker',
    'runtime_override_forbidden',
    'spool_count_cap_export_or_review_required',
    'spool_size_cap_export_or_review_required',
    'switch_journal_present',
    'symlink_spool_denied',
    'symlinked_file',
    'syntax_rejected',
    'too_many_config_files',
    'unapproved_runtime_change',
    'unclassified_exception',
    'unexpected_environment_override',
    'unexpected_recipient_path',
    'unsafe_archive_name',
    'unsafe_control_file',
    'unsafe_control_permissions',
    'unsafe_directory',
    'unsafe_file',
    'unsafe_lock',
    'unsafe_oom_policy',
    'unsafe_spool_directory',
    'unsupported_config_entry_type',
    'v2_credential_source_invalid',
    'v2_pilot_budget_exceeds_daily',
    'v2_pilot_requires_isolated_rehearsal',
    'v2_source_credentials_must_be_distinct',
    'v2_sources_require_pilot',
    'visual_index_owner_test_required',
    'visual_index_private_checkout_conflict',
    'wrong_host',
    'wrong_server_identity',
})


class DiagnosticRejected(Exception):
    pass


class DiagnosticDeadline(BaseException):
    """Escape pinned helper catches on total observation deadline."""


def need(condition, code):
    if not condition:
        raise DiagnosticRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_error(exc):
    name = type(exc).__name__
    name = name if name in EXCEPTION_CLASSES else "Exception"
    code = str(exc)
    if code not in ERROR_CODES:
        code = {"FileNotFoundError": "file_not_found", "PermissionError": "permission_denied",
                "ModuleNotFoundError": "module_not_found", "ImportError": "import_rejected",
                "SyntaxError": "syntax_rejected", "BlockingIOError": "lock_busy",
                "TimeoutError": "operation_timed_out"}.get(name, "unclassified_exception")
    return code, name


class Frames:
    """Only source-authenticated filenames/functions/line bounds may be emitted."""
    def __init__(self):
        self.sources = {}

    def add(self, filename, raw):
        basename = Path(filename).name
        if basename not in FRAME_MODULES:
            return
        tree = ast.parse(raw, filename=filename)
        functions = {node.name for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        functions |= {"<module>", "<lambda>", "<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>"}
        self.sources[filename] = (basename, functions, len(raw.splitlines()))

    def project(self, exc):
        rows = []
        tb = exc.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            trusted = self.sources.get(code.co_filename)
            if trusted is not None:
                basename, functions, count = trusted
                if code.co_name in functions and 1 <= tb.tb_lineno <= count:
                    rows.append({"module": basename, "function": code.co_name, "line": tb.tb_lineno})
            tb = tb.tb_next
        return rows[-8:]


class ReadOnlyCommands:
    def __init__(self):
        self.count = self.total = 0
        self.identifiers = set()
        self.pending = self.child_pid = None

    def allowed(self, argv):
        if type(argv) not in (list, tuple) or not all(type(x) is str for x in argv):
            return False
        args = tuple(argv)
        if args[:3] == DOCKER:
            tail = args[3:]
            return (tail == ("ps", "-q")
                or tail == ("info", "--format", "{{.CgroupVersion}}")
                or (len(tail) == 3 and tail[:2] == ("network", "inspect") and tail[2] in NETWORKS)
                or (len(tail) == 3 and tail[:2] == ("image", "inspect") and tail[2] in IMAGES)
                or (len(tail) == 2 and tail[0] == "inspect" and tail[1] in CONTAINERS)
                or (len(tail) == 4 and tail[:2] == ("inspect", "--format")
                    and ((tail[2] == OLD_TEMPLATE and tail[3] in self.identifiers)
                         or (tail[2] in (STACK_TEMPLATE, PROBE_TEMPLATE) and tail[3] in CONTAINERS)))
                or tail in (("ps", "-aq", "--filter", "name=^/amasi-cw-247-preserved-267-rails$"),
                            ("ps", "-aq", "--filter", "name=^/amasi-cw-247-preserved-267-sidekiq$")))
        old = ("/usr/bin/systemctl", "show", UNIT,
               *(part for prop in OLD_PROPERTIES for part in ("-p", prop)))
        if args == old or args == ("/usr/bin/systemctl", "is-active", "amasi-chatwoot-quarantine.service"):
            return True
        if len(args) >= 5 and args[:2] == ("/usr/bin/systemctl", "show"):
            return ((args[2] in UNITS and args[3:] == ("--no-pager", "-pActiveState"))
                or (args[2] == UNIT and args[3:] == ("--no-pager", "-pActiveState", "-pMainPID", "-pWorkingDirectory"))
                or (args[2] in GLOBAL_UNITS and args[3:] == ("--no-pager", "--property=LoadState", "--property=ExecStart")))
        return False

    def command(self, argv, timeout=MAX_COMMAND_SECONDS, *, data=None, limit=MAX_STDOUT, code=None):
        need(data is None and self.allowed(argv), "read_command_forbidden")
        self.count += 1
        need(self.count <= MAX_COMMANDS, "read_command_count_limit")
        need(type(limit) is int and 0 < limit <= 4 * 1024**2, "read_output_limit")
        limit = min(limit, MAX_STDOUT)
        deadline = time.monotonic() + min(timeout, MAX_COMMAND_SECONDS)
        self.pending = tuple(argv)
        process = null_fd = None
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        try:
            null_fd = os.open("/dev/null", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(null_fd)
            need(stat.S_ISCHR(info.st_mode) and (os.major(info.st_rdev), os.minor(info.st_rdev)) == (1, 3),
                 "read_command_forbidden")
            process = subprocess.Popen(argv, stdin=null_fd, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, shell=False, cwd="/", env=dict(CHILD_ENV), close_fds=True)
            self.pending = None
            self.child_pid = process.pid
            with selectors.DefaultSelector() as selector:
                for name in buffers:
                    stream = getattr(process, name)
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    need(time.monotonic() < deadline, "diagnostic_time_limit")
                    for key, _ in selector.select(min(0.1, max(0, deadline - time.monotonic()))):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        self.total += len(chunk)
                        buffers[key.data].extend(chunk)
                        need(len(buffers[key.data]) <= (limit if key.data == "stdout" else MAX_STDERR)
                             and self.total <= MAX_TOTAL_OUTPUT, "read_output_limit")
            status = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            raw = bytes(buffers["stdout"])
            need(status == 0, code if code in ERROR_CODES else "read_command_failed")
            if tuple(argv) == DOCKER + ("ps", "-q"):
                identifiers = raw.decode("ascii").splitlines()
                need(len(identifiers) <= 256 and len(identifiers) == len(set(identifiers))
                     and all(re.fullmatch(r"[0-9a-f]{12,64}", x) for x in identifiers),
                     "container_observation_invalid")
                self.identifiers = set(identifiers)
            return raw
        finally:
            self.pending = None
            if process is not None:
                self.child_pid = process.pid
                if process.poll() is None:
                    process.kill()
                process.wait()
                for name in ("stdin", "stdout", "stderr"):
                    stream = getattr(process, name)
                    if stream is not None and not stream.closed:
                        stream.close()
            self.child_pid = None
            if null_fd is not None:
                os.close(null_fd)

    @contextlib.contextmanager
    def guard(self):
        active = [True]
        need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "existing_timer_forbidden")
        old_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        old_handler = signal.getsignal(signal.SIGALRM)

        def expired(_number, _frame):
            raise DiagnosticDeadline("diagnostic_time_limit")

        def audit(event, args):
            if not active[0]:
                return
            if event.startswith("socket."):
                raise DiagnosticRejected("network_forbidden")
            if event == "sqlite3.connect":
                raise DiagnosticRejected("database_connection_forbidden")
            if event == "subprocess.Popen":
                need(self.pending is not None and tuple(args[1]) == self.pending
                     and args[0] == self.pending[0] and args[2] == "/"
                     and args[3] == CHILD_ENV and self.allowed(args[1]), "process_forbidden")
            if event in {"os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "pty.spawn"}:
                raise DiagnosticRejected("process_forbidden")
            if event == "os.kill":
                need(args == (self.child_pid, signal.SIGKILL), "process_forbidden")
            if event == "open":
                mode, flags = args[1], args[2]
                need(not ((isinstance(mode, str) and any(x in mode for x in "wax+"))
                    or (isinstance(flags, int) and flags & (
                        os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))),
                    "read_only_violation")
            if event in {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown",
                         "os.truncate", "os.link", "os.symlink", "os.utime", "os.setxattr", "os.removexattr"}:
                raise DiagnosticRejected("read_only_violation")

        sys.addaudithook(audit)
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, MAX_SECONDS)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_handler)
            active[0] = False
            sys.dont_write_bytecode = old_bytecode


def dependency(raw, frames):
    need(type(raw) is bytes and len(raw) == PREPARE_BYTES and sha(raw) == PREPARE_SHA256,
         "diagnostic_dependency_changed")
    filename = "diagnose267_prepare_host.py"
    frames.add(filename, raw)
    module = types.ModuleType("verified267_prepare_diagnostic")
    module.__file__ = filename
    exec(compile(raw, filename, "exec"), module.__dict__)
    return module


def bind_readonly(controller, diagnostic, runner, frames):
    def load(path, pin, name):
        raw = diagnostic.read_protected(Path(path), pin)
        frames.add(str(path), raw)
        module = diagnostic.module_from_bytes(raw, Path(path), name)
        if hasattr(module, "command"):
            module.command = runner.command
        if Path(path).name == "routine_backup_active.py":
            # The pinned helper executes this exact launcher in-process.
            # Register its reviewed source before verification so nested
            # failures have a location without a traceback or private path.
            native_raw = diagnostic.read_protected(module.NATIVE_LAUNCH, module.NATIVE_LAUNCH_SHA)
            frames.add(str(module.NATIVE_LAUNCH), native_raw)
        return module

    controller.load = load
    controller.command = runner.command


def frontier(controller, diagnostic):
    diagnostic.journal_absent(controller)
    diagnostic.safe_dir(PAIR)
    entries = list(PAIR.iterdir())
    need(len(entries) == 3 and {path.name for path in entries} == BASE_FILES,
         "pair_frontier_changed")
    result = {}
    for path in entries:
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600, "pair_frontier_changed")
        result[path.name] = sha(diagnostic.read_protected(path))
    need(sha(diagnostic.read_protected(controller.PROFILE / "inactive-manifest.json")) == PREPARED_SHA256,
         "prepared_profile_pin_changed")
    return result


def base_result():
    return {"schema": SCHEMA, "source_sha": SOURCE_SHA, "ok": False, "read_only": True,
            "activation_performed": False, "provider_called": False, "record_untouched": True,
            "checks": [], "omitted_checks": list(OMITTED_CHECKS)}


class CheckFailed(Exception):
    pass


def diagnose(program_members, prepare_source):
    result = base_result()
    fds = []
    frames = Frames()
    runner = ReadOnlyCommands()
    stage = "diagnostic_guard"

    def check(name, operation):
        nonlocal stage
        stage = name
        try:
            value = operation()
        except Exception as exc:
            code, cls = safe_error(exc)
            result["checks"].append({"stage": name, "ok": False, "error_code": code,
                                     "exception_class": cls, "frames": frames.project(exc)})
            raise CheckFailed() from None
        result["checks"].append({"stage": name, "ok": True, "error_code": None,
                                 "exception_class": None, "frames": []})
        return value

    try:
        with runner.guard():
            diagnostic = check("diagnostic_dependency", lambda: dependency(prepare_source, frames))
            with contextlib.redirect_stdout(diagnostic.Quiet()), contextlib.redirect_stderr(diagnostic.Quiet()):
                controller = check("program_authentication", lambda: diagnostic.authenticate(program_members))
                frames.add(str(controller.PROGRAM / "activate267_host.py"), diagnostic.read_protected(
                    controller.PROGRAM / "activate267_host.py", diagnostic.CONTROLLER_SHA256))
                bind_readonly(controller, diagnostic, runner, frames)
                check("host_guard", controller.host_guard)

                def locks():
                    for path in (controller.LOCK, META_LOCK, PAIR / "lock", controller.BACKUP_LOCK):
                        fds.append(diagnostic.existing_shared_lock(path))
                check("existing_shared_locks", locks)
                before_frontier = check("unchanged_frontier_before", lambda: frontier(controller, diagnostic))
                check("prepared_profile_pin", lambda: diagnostic.read_protected(
                    controller.PROFILE / "inactive-manifest.json", PREPARED_SHA256))
                manifest = check("prepared_profile_validation", controller.verify_prepared)
                old_values = check("prior_profile", controller.old_profile)
                old_manifest, old, _, _, _, prior_raw, prior_activation = old_values
                controller._PRIOR_RAW = prior_raw
                check("prior_activation_binding", lambda: controller.need(
                    sha(prior_activation) == manifest["previous_activation_sha256"], "PRIOR_ACTIVATION_CHANGED"))
                probe = check("probe_import", lambda: controller.load(controller.OLD_STAGE / "tools/observe_r7.py",
                    controller.PROBE_PIN, "diagnostic267_probe"))
                stack = check("stack_import", lambda: controller.load(controller.STACK,
                    controller.STACK_PIN, "diagnostic267_stack"))
                stack.APP = controller.OLD_IMAGE
                new = check("successor_backup_import", lambda: controller.load(
                    controller.TOOLS / "routine_backup_active.py", manifest["helper_pins"]["routine_backup_active.py"],
                    "diagnostic267_successor_backup"))
                check("stack_host_guard", stack.host_guard)
                check("network_guards", stack.network_guards)
                check("environment_guard", stack.environment_guard)
                check("database_mount_proof", stack.fresh_databases)
                check("ownership", lambda: stack.ownership(True))
                check("maintenance_services", lambda: controller.need(
                    controller.running(controller.INGRESS) and controller.running(controller.TIMER)
                    and not controller.running(controller.BACKUP_UNIT)
                    and not controller.running("amasi-host-backup.service"), "MAINTENANCE_SERVICES_NOT_READY"))
                check("catalog_services", lambda: controller.need(
                    not controller.running(controller.META_TIMER) and not controller.running(controller.META_SERVICE),
                    "CATALOG_MAINTENANCE_ALREADY_ACTIVE"))
                check("successor_native_release", new.verify_native_release)
                check("spool_capacity", lambda: new.capacity(*new.spool_usage()))

                def accepted_runtime():
                    receipt = controller.parse(controller.read(controller.RELEASE / "release-receipt.json",
                                                               controller.RECEIPT_PIN))
                    runtime = diagnostic.accepted_runtime(controller, receipt)
                    path = Path(runtime.__file__)
                    relative = path.relative_to(controller.RELEASE).as_posix()
                    frames.add(str(path), diagnostic.read_protected(path, receipt["runtime_files"][relative]))
                    return runtime
                runtime = check("accepted_runtime_import", accepted_runtime)
                planner = check("planner_import", lambda: controller.program_module("runtime267_plan.py"))

                def plan():
                    template = controller.parse(controller.read(controller.PROFILE / "runtime-template.json", limit=65536))
                    cfg = controller.config_plan(controller.parse(prior_raw), template, int(time.time()))
                    bank_raw = controller.read(controller.BANK, controller.BANK_PIN, 65536)
                    candidate, _ = planner.plan(prior_raw, bank_raw, cutover_epoch=cfg["active_since"])
                    controller.need(controller.parse(candidate) == cfg, "CONFIG_PLAN_CHANGED")
                    return cfg, candidate
                cfg, candidate_raw = check("candidate_plan", plan)
                check("successor_runtime_validation", lambda: new.validate_v2_runtime(cfg))
                parsed_cfg = check("candidate_config", lambda: runtime.Config.parse(candidate_raw))
                updater = check("updater_import", lambda: controller.load(controller.BUNDLE / "agentbot_update.py",
                    controller.UPDATER_PIN, "diagnostic267_updater"))

                def metadata():
                    rows = diagnostic.inspect_credentials(controller, updater)
                    diagnostic.need(len(rows) == 10 and all(all(v is True for k, v in row.items() if k != "name")
                                                            for row in rows), "credential_metadata_rejected")
                check("credential_metadata", metadata)

                def credentials():
                    values = updater.v2_credential_sources(parsed_cfg, runtime.v2_purpose_credentials)
                    diagnostic.need(set(values) == set(diagnostic.NAMES), "credential_inventory_changed")
                check("credential_validation", credentials)
                snapshot = check("acknowledged_latest_backup", lambda: controller.latest_backup(old,
                    source=controller.OLD_SOURCE, image=controller.OLD_IMAGE))
                check("prospective_backup_capacity", lambda: new.capacity(*new.spool_usage(),
                    extra=snapshot["cipher_bytes"] + 16 * 1024**2))

                def ledger_metadata():
                    # Deliberately no SQLite connect: mode=ro is not sufficient
                    # to exclude WAL shared-memory writes by SQLite's C layer.
                    return {name: controller.state_inode(path) for name, path in
                            (("events", controller.EVENTS), ("budget", controller.BUDGET))}
                ledger_before = check("ledger_file_metadata", ledger_metadata)
                db_before = check("database_container_identity", lambda: {
                    name: probe.meta(name)["id"] for name in CONTAINERS[2:]})
                check("cgroup_version", lambda: controller.need(runner.command(
                    DOCKER + ("info", "--format", "{{.CgroupVersion}}" )).strip() == b"2", "CGROUP_V2_REQUIRED"))
                check("prior_image_identity", lambda: controller.image_identity(controller.OLD_IMAGE))
                check("successor_image_identity", lambda: controller.image_identity(controller.IMAGE))
                meta = check("meta_import", controller.meta_module)
                old_rows = {}

                def app(role):
                    key, name, owner, address, front, side = role
                    stack.absent(controller.preserved_name(role))
                    row = controller.inspect(name)
                    stack.validate_active_app(stack.inspect(name), name, owner, address, front, side, True)
                    controller.need(row["Image"] == controller.OLD_IMAGE and row["State"]["Running"] is True,
                                    "PRIOR_CONTAINER_CHANGED")
                    old_rows[key] = row
                    return row
                for role in controller.ROLES:
                    key = role[0]
                    row = check(key + "_container_profile", lambda role=role: app(role))
                    check(key + "_environment", lambda row=row: meta.environment_map(row["Config"]["Env"]))
                check("desired_native_override", lambda: controller.new_native_override(controller.read(probe.NATIVE_DROP)))
                check("loaded_prior_runtime", lambda: controller.loaded_runtime(
                    prior_raw, controller.OLD_RELEASE, controller.OLD_TOOLS / "native_launch.py"))

                def global_helpers():
                    paths = {
                        "runtime": controller.RUNTIME, "activation": controller.ACTIVATION,
                        "native": probe.NATIVE_DROP, "backup": probe.BACKUP_DROP,
                        "monitor": probe.find_active_source("amasi-monitoring.service",
                            {Path("/usr/local/lib/amasi-monitoring/monitor.py")},
                            old_manifest["helper_pins"]["monitor_active.py"], "MONITOR"),
                        "host_backup": probe.find_active_source("amasi-host-backup.service",
                            {Path("/usr/local/sbin/amasi-ovh-backup"), Path("/usr/local/lib/amasi-phase2/backup/host_backup.py"),
                             Path("/usr/local/lib/amasi-phase2/backup/host_backup_active.py")},
                            old_manifest["helper_pins"]["host_backup_active.py"], "HOST_BACKUP"),
                    }
                    controller.read(paths["backup"], old_manifest["helper_pins"]["90-v2-profile.conf"])
                    return {path: sha(controller.read(path)) for path in paths.values()}
                before_files = check("global_helper_sources", global_helpers)

                def desired_activation():
                    ownership = controller.read(probe.OWNERSHIP)
                    raw = controller.runtime_encoded(cfg)
                    record = controller.activation_config(controller.parse(prior_activation), old_manifest,
                        prior_raw, raw, ownership, manifest)
                    new.validate_activation(record, sha(ownership), sha(raw))
                check("desired_activation_validation", desired_activation)
                check("prior_profile_after", old.profile_guard)

                def stable():
                    controller.need(controller.read(controller.RUNTIME, controller.OLD_CONFIG_PIN) == prior_raw
                        and controller.read(controller.ACTIVATION) == prior_activation,
                        "PROFILE_CHANGED_DURING_PREFLIGHT")
                    need(all(sha(controller.read(path)) == pin for path, pin in before_files.items()),
                         "current_state_changed")
                    controller.need(ledger_metadata() == ledger_before
                        and all(probe.meta(name)["id"] == value for name, value in db_before.items()), "ACTIVE_STATE_CHANGED")
                    for key, original in old_rows.items():
                        row = controller.inspect(next(role[1] for role in controller.ROLES if role[0] == key))
                        controller.need(row["Id"] == original["Id"] and controller.profile(row) == controller.profile(original),
                                        "ACTIVE_CONTAINER_PROFILE_DRIFT")
                check("stable_current_state", stable)
                check("unchanged_frontier_after", lambda: need(frontier(controller, diagnostic) == before_frontier,
                                                               "pair_frontier_changed"))
                result["ok"] = (tuple(row["stage"] for row in result["checks"]) == STAGES
                                and all(row["ok"] for row in result["checks"]))
    except CheckFailed:
        pass
    except BaseException as exc:
        result["ok"] = False
        code, cls = safe_error(exc)
        name = stage if stage in STAGES and (not result["checks"] or result["checks"][-1]["stage"] != stage) else "diagnostic_guard"
        result["checks"].append({"stage": name, "ok": False, "error_code": code,
                                 "exception_class": cls, "frames": frames.project(exc)})
    finally:
        for fd in reversed(fds):
            os.close(fd)
    return result


def main(program_members, prepare_source):
    try:
        result = diagnose(program_members, prepare_source)
    except BaseException as exc:
        result = base_result()
        code, cls = safe_error(exc)
        result["checks"] = [{"stage": "diagnostic_guard", "ok": False, "error_code": code,
                              "exception_class": cls, "frames": []}]
    raw = json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(raw.encode("ascii")) > MAX_REPORT:
        result = base_result()
        result["checks"] = [{"stage": "diagnostic_guard", "ok": False, "error_code": "output_limit",
                              "exception_class": "DiagnosticRejected", "frames": []}]
        raw = json.dumps(result, sort_keys=True, ensure_ascii=True)
    print(raw)
    return 0 if result["ok"] else 1
