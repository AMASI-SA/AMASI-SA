"""Read-only shape/provenance inspection after the #267 Rails Env rejection.

All values and unknown variable names remain private in memory.  The original
Meta parser is exercised unchanged.  ok means collection and stability passed,
not that the environments are acceptable or that activation may proceed.
"""
import ast
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import types

SCHEMA = "amasi267_environment_shape_v1"
SOURCE_SHA = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
PREFLIGHT_SHA256 = "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4"
PREFLIGHT_BYTES = 58155
PREPARE_SHA256 = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
PREPARE_BYTES = 18756
MAX_ENTRIES = 2048
MAX_REPORT = 65536
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
REVIEWED_RUBYOPT = "-r/amasi-infra/ruby_proxy_route.rb"
SUBJECTS = ("rails", "sidekiq", "old_image", "new_image", "active_env_file")
ROLE_SUBJECTS = ("rails", "sidekiq")
SHAPE_COUNT_FIELDS = (
    "entry_count", "scanned_entry_count", "distinct_key_count", "non_string_entries",
    "missing_separator_entries", "nul_entries", "invalid_key_entries", "empty_key_entries",
    "invalid_initial_entries", "invalid_continuation_entries", "non_ascii_key_entries",
    "duplicate_groups", "duplicate_identical_groups", "duplicate_conflicting_groups", "duplicate_extra_entries",
)
SHAPE_FIELDS = (
    "entry_count", "scanned_entry_count", "distinct_key_count", "non_string_entries",
    "missing_separator_entries", "nul_entries", "invalid_key_entries", "empty_key_entries",
    "invalid_initial_entries", "invalid_continuation_entries", "non_ascii_key_entries",
    "duplicate_groups", "duplicate_identical_groups", "duplicate_conflicting_groups", "duplicate_extra_entries",
    "is_list", "entry_count_truncated", "original_parser_accepts",
    "first_rejection_index", "first_rejection_category",
)
FIRST_REJECTION_CATEGORIES = (
    "none", "not_list", "empty_list", "too_many_entries", "non_string_entry",
    "missing_separator", "nul_entry", "empty_key", "invalid_key_initial",
    "invalid_key_continuation", "duplicate_identical", "duplicate_conflicting",
)
PROVENANCE_LABELS = (
    "RUBYOPT", "MEZAN_META_CATALOG_READ", "MEZAN_META_CATALOG_SEND",
    "MEZAN_NATIVE_CART_INTAKE", "MEZAN_NATIVE_CART_CATALOG_ID", "other_redacted",
)
PROVENANCE_COUNT_FIELDS = (
    "problem_groups", "problem_entries", "invalid_key_groups", "duplicate_identical_groups",
    "duplicate_conflicting_groups", "old_image_same_sequence_groups", "old_image_same_values_groups",
    "new_image_same_sequence_groups", "new_image_same_values_groups", "active_file_present_groups",
    "active_file_all_values_match_groups",
)
PROVENANCE_BOOL_FIELDS = (
    "reviewed_override_present", "all_values_explained_by_reviewed_inputs",
    "matches_reviewed_file_then_override_sequence",
)
STAGES = (
    "preflight_dependency", "prepare_dependency", "program_authentication", "host_guard",
    "existing_shared_locks", "frontier_before", "prepared_profile", "prior_profile",
    "prior_activation_binding", "stack_import", "stack_host_guard", "environment_file",
    "meta_import", "container_observations", "image_observations", "classify_rails",
    "classify_sidekiq", "classify_old_image", "classify_new_image", "classify_active_env_file",
    "provenance_rails", "provenance_sidekiq", "stable_observation", "frontier_after",
)
EXCEPTION_CLASSES = frozenset({
    "EnvironmentRejected", "DiagnosticBlocked", "DiagnosticRejected", "DiagnosticDeadline", "PlanRejected",
    "Blocked", "Rejected", "HostRejected", "Stop", "ValueError", "TypeError", "KeyError", "AttributeError",
    "NameError", "IndexError", "UnicodeDecodeError", "UnicodeEncodeError", "JSONDecodeError",
    "ModuleNotFoundError", "ImportError", "SyntaxError", "FileNotFoundError", "PermissionError",
    "TimeoutError", "BlockingIOError", "OSError", "AssertionError", "RecursionError", "MemoryError", "Exception",
})
FRAME_MODULES = frozenset({
    "diagnose267_preflight_host.py", "diagnose267_prepare_host.py", "activate267_host.py",
    "activate_stack_target.py", "observe_r7.py", "routine_backup_active.py", "native_launch.py",
    "helper267_build.py", "runtime267_plan.py", "meta267_plan.py", "meta267_host.py",
    "ledger267_readonly.py", "agentbot_update.py", "agentbot_runtime.py",
})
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
    'environment_dependency_changed',
    'environment_duplicate_or_invalid',
    'environment_file_changed',
    'environment_frontier_changed',
    'environment_invalid',
    'environment_observation_invalid',
    'environment_parser_differential',
    'environment_profile_changed',
    'environment_scope_changed',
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


class EnvironmentRejected(Exception):
    pass


class CheckFailed(Exception):
    pass


def need(ok, code):
    if not ok:
        raise EnvironmentRejected(code)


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


def load_preflight(raw):
    need(type(raw) is bytes and len(raw) == PREFLIGHT_BYTES and sha(raw) == PREFLIGHT_SHA256,
         "environment_dependency_changed")
    module = types.ModuleType("verified267_environment_preflight")
    module.__file__ = "diagnose267_preflight_host.py"
    exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return module


def groups(values):
    """Private parsed groups only; malformed entries are counted separately."""
    result = {}
    if type(values) is not list or not 0 < len(values) <= MAX_ENTRIES:
        return result
    for item in values:
        if type(item) is str and "=" in item and "\0" not in item:
            key, value = item.split("=", 1)
            result.setdefault(key, []).append(value)
    return result


def classify(values):
    out = {key: 0 for key in SHAPE_COUNT_FIELDS}
    out.update(is_list=type(values) is list, entry_count_truncated=False, original_parser_accepts=False,
               first_rejection_index=None, first_rejection_category="none")

    def reject(index, category):
        if out["first_rejection_category"] == "none":
            out["first_rejection_index"] = index
            out["first_rejection_category"] = category

    if type(values) is not list:
        reject(None, "not_list")
        return out
    out["entry_count"] = min(len(values), MAX_ENTRIES)
    out["entry_count_truncated"] = len(values) > MAX_ENTRIES
    if not values or len(values) > MAX_ENTRIES:
        reject(None, "too_many_entries" if values else "empty_list")
        return out
    out["scanned_entry_count"] = len(values)
    seen = {}
    for index, item in enumerate(values):
        if type(item) is not str:
            out["non_string_entries"] += 1
            reject(index, "non_string_entry")
            continue
        missing, nul = "=" not in item, "\0" in item
        out["missing_separator_entries"] += int(missing)
        out["nul_entries"] += int(nul)
        if missing or nul:
            reject(index, "missing_separator" if missing else "nul_entry")
            continue
        key, value = item.split("=", 1)
        valid = KEY.fullmatch(key) is not None
        empty = not key
        initial = bool(key) and re.fullmatch(r"[A-Za-z_]", key[0]) is None
        continuation = bool(key) and re.fullmatch(r"[A-Za-z0-9_]*", key[1:]) is None
        out["invalid_key_entries"] += int(not valid)
        out["empty_key_entries"] += int(empty)
        out["invalid_initial_entries"] += int(initial)
        out["invalid_continuation_entries"] += int(continuation)
        out["non_ascii_key_entries"] += int(any(ord(char) > 127 for char in key))
        if not valid:
            reject(index, "empty_key" if empty else "invalid_key_initial" if initial else "invalid_key_continuation")
        elif key in seen:
            reject(index, "duplicate_identical" if value == seen[key] else "duplicate_conflicting")
        if valid and key not in seen:
            seen[key] = value
    parsed = groups(values)
    out["distinct_key_count"] = len(parsed)
    for values_for_key in parsed.values():
        if len(values_for_key) > 1:
            same = len(set(values_for_key)) == 1
            out["duplicate_groups"] += 1
            out["duplicate_identical_groups"] += int(same)
            out["duplicate_conflicting_groups"] += int(not same)
            out["duplicate_extra_entries"] += len(values_for_key) - 1
    out["original_parser_accepts"] = out["first_rejection_category"] == "none"
    return out


def checked_classification(values, meta):
    shape = classify(values)
    try:
        meta.environment_map(values)
    except meta.HostRejected as exc:
        category = shape["first_rejection_category"]
        expected = ("environment_invalid" if category in FIRST_REJECTION_CATEGORIES[1:7]
                    else "environment_duplicate_or_invalid")
        need(not shape["original_parser_accepts"] and str(exc) == expected,
             "environment_parser_differential")
    else:
        need(shape["original_parser_accepts"], "environment_parser_differential")
    return shape


def provenance(values, old_values, new_values, active_file):
    current, old, new = groups(values), groups(old_values), groups(new_values)
    rows = {label: dict(label=label, **{key: 0 for key in PROVENANCE_COUNT_FIELDS},
                        **{key: False for key in PROVENANCE_BOOL_FIELDS}) for label in PROVENANCE_LABELS}
    for key, items in current.items():
        invalid = KEY.fullmatch(key) is None
        duplicate = len(items) > 1
        if not invalid and not duplicate:
            continue
        label = key if key in PROVENANCE_LABELS[:-1] else "other_redacted"
        row = rows[label]
        row["problem_groups"] += 1
        row["problem_entries"] += len(items)
        row["invalid_key_groups"] += int(invalid)
        row["duplicate_identical_groups"] += int(duplicate and len(set(items)) == 1)
        row["duplicate_conflicting_groups"] += int(duplicate and len(set(items)) > 1)
        for prefix, source in (("old", old), ("new", new)):
            row[prefix + "_image_same_sequence_groups"] += int(key in source and source[key] == items)
            row[prefix + "_image_same_values_groups"] += int(key in source and set(source[key]) == set(items))
        row["active_file_present_groups"] += int(key in active_file)
        row["active_file_all_values_match_groups"] += int(key in active_file and all(x == active_file[key] for x in items))
    observed = current.get("RUBYOPT", [])
    declared = "RUBYOPT" in active_file
    explained = {REVIEWED_RUBYOPT}
    expected_sequence = [REVIEWED_RUBYOPT]
    if declared:
        explained.add(active_file["RUBYOPT"])
        expected_sequence.insert(0, active_file["RUBYOPT"])
    rows["RUBYOPT"].update(
        reviewed_override_present=REVIEWED_RUBYOPT in observed,
        all_values_explained_by_reviewed_inputs=bool(observed) and all(x in explained for x in observed),
        matches_reviewed_file_then_override_sequence=observed == expected_sequence)
    return [rows[label] for label in PROVENANCE_LABELS]


def container_binding(row, name, old_image):
    need(type(row) is dict and row.get("Name") == "/" + name and row.get("Image") == old_image
         and type(row.get("Id")) is str and re.fullmatch(r"[0-9a-f]{64}", row["Id"])
         and type(row.get("State")) is dict and type(row.get("Config")) is dict
         and type(row.get("HostConfig")) is dict and type(row.get("NetworkSettings")) is dict
         and type(row.get("Mounts")) is list, "environment_observation_invalid")
    state = row["State"]
    need(state.get("Running") is True and type(state.get("Pid")) is int and state["Pid"] > 0
         and type(state.get("StartedAt")) is str and re.fullmatch(r"[0-9T:.Z+-]{20,64}", state["StartedAt"])
         and type(row.get("RestartCount")) is int and row["RestartCount"] >= 0,
         "environment_observation_invalid")
    return copy.deepcopy({"Id": row["Id"], "Image": row["Image"], "Name": row["Name"],
        "Pid": state["Pid"], "StartedAt": state["StartedAt"], "RestartCount": row["RestartCount"],
        "Config": row["Config"], "HostConfig": row["HostConfig"],
        "NetworkSettings": row["NetworkSettings"], "Mounts": row["Mounts"]})


def image_observation(controller, image):
    rows = controller.parse(controller.command(controller.DOCKER + ["image", "inspect", image]))
    need(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
         "environment_observation_invalid")
    row = rows[0]
    need(row.get("Id") == image and row.get("Os") == "linux" and row.get("Architecture") == "amd64"
         and type(row.get("Config")) is dict, "environment_observation_invalid")
    return row


def base_result():
    return dict(schema=SCHEMA, source_sha=SOURCE_SHA, ok=False, read_only=True,
        activation_performed=False, provider_called=False, record_untouched=True,
        checks=[], observations=[], provenance=[])


def observe(program_members, preflight_source, prepare_source):
    result = base_result()
    frames = None
    fds = []
    stage = "diagnostic_guard"

    def check(name, operation):
        nonlocal stage
        stage = name
        try:
            value = operation()
        except Exception as exc:
            code, cls = safe_error(exc)
            result["checks"].append(dict(stage=name, ok=False, error_code=code, exception_class=cls,
                frames=[] if frames is None else frames.project(exc)))
            raise CheckFailed() from None
        result["checks"].append(dict(stage=name, ok=True, error_code=None, exception_class=None, frames=[]))
        return value

    try:
        preflight = check("preflight_dependency", lambda: load_preflight(preflight_source))
        frames = preflight.Frames()
        frames.add("diagnose267_preflight_host.py", preflight_source)
        runner = preflight.ReadOnlyCommands()
        with runner.guard():
            diagnostic = check("prepare_dependency", lambda: preflight.dependency(prepare_source, frames))
            with contextlib.redirect_stdout(diagnostic.Quiet()), contextlib.redirect_stderr(diagnostic.Quiet()):
                controller = check("program_authentication", lambda: diagnostic.authenticate(program_members))
                frames.add(str(controller.PROGRAM / "activate267_host.py"), diagnostic.read_protected(
                    controller.PROGRAM / "activate267_host.py", diagnostic.CONTROLLER_SHA256))
                preflight.bind_readonly(controller, diagnostic, runner, frames)
                check("host_guard", controller.host_guard)
                def locks():
                    for path in (controller.LOCK, preflight.META_LOCK, preflight.PAIR / "lock", controller.BACKUP_LOCK):
                        fds.append(diagnostic.existing_shared_lock(path))
                check("existing_shared_locks", locks)
                before_frontier = check("frontier_before", lambda: preflight.frontier(controller, diagnostic))
                manifest = check("prepared_profile", controller.verify_prepared)
                old_values = check("prior_profile", controller.old_profile)
                _, old, _, _, _, prior_raw, prior_activation = old_values
                check("prior_activation_binding", lambda: controller.need(
                    sha(prior_activation) == manifest["previous_activation_sha256"], "PRIOR_ACTIVATION_CHANGED"))
                stack = check("stack_import", lambda: controller.load(controller.STACK,
                    controller.STACK_PIN, "environment267_stack"))
                stack.APP = controller.OLD_IMAGE
                check("stack_host_guard", stack.host_guard)
                env_path = stack.OLD_CONFIG / "chatwoot-active.env"
                def environment_file():
                    before = diagnostic.read_protected(env_path, limit=131072)
                    stack.environment_guard()
                    parsed = stack.parse_env(env_path)
                    need(diagnostic.read_protected(env_path, limit=131072) == before,
                         "environment_file_changed")
                    return before, parsed
                env_raw, active_file = check("environment_file", environment_file)
                meta = check("meta_import", controller.meta_module)
                role_rows, role_bindings = {}, {}
                def containers():
                    need(tuple(role[0] for role in controller.ROLES) == ROLE_SUBJECTS, "environment_scope_changed")
                    for role in controller.ROLES:
                        key, name, owner, address, front, side = role
                        row = controller.inspect(name)
                        role_bindings[key] = container_binding(row, name, controller.OLD_IMAGE)
                        stack.validate_active_app(stack.inspect(name), name, owner, address, front, side, True)
                        role_rows[key] = row
                check("container_observations", containers)
                image_rows = check("image_observations", lambda: {
                    "old_image": image_observation(controller, controller.OLD_IMAGE),
                    "new_image": image_observation(controller, controller.IMAGE)})
                values = {subject: row["Config"].get("Env") for subject, row in {**role_rows, **image_rows}.items()}
                values["active_env_file"] = [key + "=" + value for key, value in active_file.items()]
                for subject in SUBJECTS:
                    shape = check("classify_" + subject, lambda subject=subject: checked_classification(values[subject], meta))
                    result["observations"].append(dict(subject=subject, shape=shape))
                for subject in ROLE_SUBJECTS:
                    rows = check("provenance_" + subject, lambda subject=subject: provenance(
                        values[subject], values["old_image"], values["new_image"], active_file))
                    result["provenance"].append(dict(subject=subject, groups=rows))
                def stable():
                    for role in controller.ROLES:
                        key, name, owner, address, front, side = role
                        row = controller.inspect(name)
                        need(container_binding(row, name, controller.OLD_IMAGE) == role_bindings[key],
                             "environment_profile_changed")
                        stack.validate_active_app(stack.inspect(name), name, owner, address, front, side, True)
                    for subject, image in (("old_image", controller.OLD_IMAGE), ("new_image", controller.IMAGE)):
                        need(image_observation(controller, image) == image_rows[subject], "environment_profile_changed")
                    need(diagnostic.read_protected(env_path, limit=131072) == env_raw,
                         "environment_file_changed")
                    need(controller.read(controller.RUNTIME, controller.OLD_CONFIG_PIN) == prior_raw
                         and controller.read(controller.ACTIVATION) == prior_activation,
                         "environment_profile_changed")
                    old.profile_guard()
                    controller.host_guard()
                check("stable_observation", stable)
                check("frontier_after", lambda: need(preflight.frontier(controller, diagnostic) == before_frontier,
                                                     "environment_frontier_changed"))
                result["ok"] = tuple(row["stage"] for row in result["checks"]) == STAGES and all(
                    row["ok"] for row in result["checks"])
    except CheckFailed:
        pass
    except BaseException as exc:
        result["ok"] = False
        code, cls = safe_error(exc)
        name = stage if stage in STAGES and (not result["checks"] or result["checks"][-1]["stage"] != stage) else "diagnostic_guard"
        result["checks"].append(dict(stage=name, ok=False, error_code=code, exception_class=cls,
                                    frames=[] if frames is None else frames.project(exc)))
    finally:
        for fd in reversed(fds):
            os.close(fd)
    return result


def main(program_members, preflight_source, prepare_source):
    try:
        result = observe(program_members, preflight_source, prepare_source)
    except BaseException as exc:
        result = base_result()
        code, cls = safe_error(exc)
        result["checks"] = [dict(stage="diagnostic_guard", ok=False, error_code=code, exception_class=cls, frames=[])]
    raw = json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(raw.encode("ascii")) > MAX_REPORT:
        result = base_result()
        result["checks"] = [dict(stage="diagnostic_guard", ok=False, error_code="output_limit",
                                exception_class="EnvironmentRejected", frames=[])]
        raw = json.dumps(result, sort_keys=True, ensure_ascii=True)
    print(raw)
    return 0 if result["ok"] else 1
