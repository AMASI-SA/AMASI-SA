"""One-time, pinned preparation and full preflight of #267 rubyopt-v1.

The root-built owner embeds the reviewed revision contract at the one literal
assignment below. Empty/unbound templates cannot perform any host operation.
Original programs/records are preserved. Existing locks are opened without
creation. The only dispatched controller stages are prepare and preflight.
"""
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time
import types
import zipfile

REVISION_CONTRACT = {'schema': 'amasi267_rubyopt_revision_build_v1', 'revision': 'rubyopt-v1', 'source_sha': 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc', 'image_id': 'sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96', 'receipt_sha256': '3da2dfdf1783db89791f5e74aa4051dba77ee2c9480831eb68a6fe6353ac5bf4', 'original_package': {'bytes': 130423, 'sha256': 'f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb'}, 'corrected_meta_source': {'bytes': 24340, 'sha256': 'e0a3a64bd78c436781ca4ff4d05c569c30d47a457af7089e6189fb872e1a756d'}, 'parent_prepared_profile': {'path': '/root/amasi-ovh-setup/profile-267-e478f145/inactive-manifest.json', 'sha256': '213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd'}, 'paths': {'stage': '/root/amasi-ovh-setup/stage-267-e478f145-rubyopt-v1', 'program': '/root/amasi-ovh-setup/stage-267-e478f145-rubyopt-v1/program', 'profile': '/root/amasi-ovh-setup/profile-267-e478f145-rubyopt-v1', 'tools': '/usr/local/lib/amasi-chatwoot-v2-267-e478f145-rubyopt-v1', 'meta_tools': '/usr/local/lib/amasi-chatwoot-meta-267-rubyopt-v1', 'meta_service': 'amasi-meta-catalog-267-rubyopt-v1.service', 'meta_timer': 'amasi-meta-catalog-267-rubyopt-v1.timer', 'release_cache': '/root/amasi-ovh-setup/stage-267-e478f145', 'bundle': '/root/amasi-ovh-setup/stage-267-e478f145/accepted', 'release': '/srv/amasi/chatwoot/runtime/accepted-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc', 'switch_journal': '/srv/amasi/chatwoot/unified-267-activation-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc'}, 'program_members': {'activate267_host.py': {'bytes': 84898, 'sha256': '932c30759ac352563fdf3b579cabbdc6e2ef96c1d8225e894788971774648fd4'}, 'catalog_refresh267.py': {'bytes': 10792, 'sha256': '68f40b381ad33edf0a869b135a4749124e0dbafb2f1c443b3615736be84b8cb3'}, 'helper267_build.py': {'bytes': 24573, 'sha256': '7de64028fb6dbf63967ba30a819ba58192eae01291f15f749b7651fdc9ddb262'}, 'host-source/fixed/activate_stack_target.py': {'bytes': 33025, 'sha256': '3574663a3a26757bc7143194efb43e8ad7126c2e62759c9a94b7f446b623bb44'}, 'host-source/fixed/observe_r7.py': {'bytes': 14407, 'sha256': '49db052deb330dcb95253465ffb16474207e04d796945ffd10bb3bf2fbc45270'}, 'host-source/helpers/90-v2-profile.conf': {'bytes': 220, 'sha256': '173d9506bbd4942231aacb58b277bdce4cf810d224907ab1cc11c17ae01dd37d'}, 'host-source/helpers/backup_status_active.py': {'bytes': 5266, 'sha256': '055af8afbb7fee075b685734733803f4591b4895fa18441c1d7a739a75047e26'}, 'host-source/helpers/host_backup_active.py': {'bytes': 21784, 'sha256': '4c0e243015992347575ce242227379904cb337f7ea7555765c4683d3df67ffb8'}, 'host-source/helpers/monitor_active.py': {'bytes': 27312, 'sha256': 'e8617cca15ce7e5d6ebb102401f483d8d041dffdbf322afed69667c938c1a67f'}, 'host-source/helpers/native_launch.py': {'bytes': 14402, 'sha256': '8180c318bdf3de9dedc779e9e8d8d8a22fd897c2e8d610e695edc9834e39893d'}, 'host-source/helpers/routine_backup_active.py': {'bytes': 37030, 'sha256': '3c21be7da64c7182c08a2343a329e5695ef8dc841de28c4fc655bf17bc99f048'}, 'host-source/helpers/verify_active_recovery_target.py': {'bytes': 9339, 'sha256': '8d432914a5c9952ca4cb6f5ebac3068bb3440ca62900f39b409025addcbe69fe'}, 'host-source/manifest-metadata.json': {'bytes': 2401, 'sha256': 'f8d1cc3bafa526d8a91eebd877842845abc9f57db32715c062d483e907ca2e5c'}, 'host-source/windows/export_active_backup.py': {'bytes': 13530, 'sha256': '1f3526407f31c981702ac06b0a856dfee509804ce384a208d92b362c3358290b'}, 'host-source/windows/verify_active_backup_owner.py': {'bytes': 16735, 'sha256': 'a37c0fe5502af5ce1c9949ebf1628903fc6168ee29bad616c69132aa0025b7cb'}, 'host-source/windows/verify_active_recovery_target.py': {'bytes': 9339, 'sha256': '8d432914a5c9952ca4cb6f5ebac3068bb3440ca62900f39b409025addcbe69fe'}, 'ledger267_readonly.py': {'bytes': 16301, 'sha256': '7c0e5a83e8a56cc86b04ffe13b3323c1c523fd0c1b16265f42e11289d3fafab3'}, 'meta267_host.py': {'bytes': 24373, 'sha256': '152889717bb041609cfbe9eae32a3fa6a71ccea2a018708e83ee5d5a6e33f27a'}, 'meta267_plan.py': {'bytes': 14165, 'sha256': '763b829edb951d050e1c93b3ced19f4229173c5bc242940bee2be54a04157e44'}, 'runtime267_plan.py': {'bytes': 7397, 'sha256': '85c201adf79b359dda8dbbc2afc460aab66bc11ad26b7799f460fa6cec88baca'}}, 'changed_members': ['activate267_host.py', 'catalog_refresh267.py', 'helper267_build.py', 'meta267_host.py'], 'package': {'name': 'AMASI-267-Rubyopt-Revision.zip', 'bytes': 390169, 'sha256': 'ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24'}, 'controller_sha256': '932c30759ac352563fdf3b579cabbdc6e2ef96c1d8225e894788971774648fd4', 'activation_performed': False}
SCHEMA = "amasi267_rubyopt_prepare_host_v1"
SOURCE_SHA = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
IMAGE_ID = "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96"
RECEIPT_SHA256 = "3da2dfdf1783db89791f5e74aa4051dba77ee2c9480831eb68a6fe6353ac5bf4"
ORIGINAL_PACKAGE_SHA256 = "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"
SEMANTIC_META_SHA256 = "e0a3a64bd78c436781ca4ff4d05c569c30d47a457af7089e6189fb872e1a756d"
PARENT_PROFILE_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
DEPENDENCIES = {
    "diagnose267_prepare_host.py": (18756, "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"),
    "diagnose267_preflight_host.py": (58155, "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4"),
    "inspect267_environment_host.py": (47894, "d7e21d94b5b368a8c3d9b42e4e312c9f720f1be2fc4c848bdf2f46622191985d"),
}
PATHS = {
    "stage": "/root/amasi-ovh-setup/stage-267-e478f145-rubyopt-v1",
    "program": "/root/amasi-ovh-setup/stage-267-e478f145-rubyopt-v1/program",
    "profile": "/root/amasi-ovh-setup/profile-267-e478f145-rubyopt-v1",
    "tools": "/usr/local/lib/amasi-chatwoot-v2-267-e478f145-rubyopt-v1",
    "meta_tools": "/usr/local/lib/amasi-chatwoot-meta-267-rubyopt-v1",
    "meta_service": "amasi-meta-catalog-267-rubyopt-v1.service",
    "meta_timer": "amasi-meta-catalog-267-rubyopt-v1.timer",
    "release_cache": "/root/amasi-ovh-setup/stage-267-e478f145",
    "bundle": "/root/amasi-ovh-setup/stage-267-e478f145/accepted",
    "release": "/srv/amasi/chatwoot/runtime/accepted-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc",
    "switch_journal": "/srv/amasi/chatwoot/unified-267-activation-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc",
}
CONTRACT_KEYS = frozenset({"schema", "revision", "source_sha", "image_id", "receipt_sha256",
    "original_package", "corrected_meta_source", "parent_prepared_profile", "paths", "program_members",
    "changed_members", "package", "controller_sha256", "activation_performed"})
REPORT_KEYS = frozenset({"schema", "source_sha", "ok", "activation_requested", "activation_performed",
    "provider_called", "retry_permitted", "stage", "reason_code", "prepare_passed", "preflight_passed",
    "old_records_untouched", "safe_to_resume_old_task", "profile_sha256", "host_transition_claimed",
    "partial_preparation_retained"})
STAGES = ("authenticate", "admission", "install", "prepare", "preflight", "verify")
MAX_ZIP_BYTES = 2 * 1024**2
MAX_PROGRAM_BYTES = 2 * 1024**2
MAX_PREPARATION_SECONDS = 1800
MAX_REPORT = 16384
ERROR_CODES = frozenset({
    'FAILURE_RECEIPT_WRITE_REVIEW_REQUIRED',
    'LOCK_RELEASE_REVIEW_REQUIRED',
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
    'ACTIVATION_REJECTED_REVIEW_PRIVATE_STATE',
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
    'ACTIVE_OWNER_RECOVERY_FAILED',
    'ACTIVE_PROXY_REQUIRED',
    'ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY',
    'ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT',
    'ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY',
    'ACTIVE_RECOVERY_CLEANUP_INCOMPLETE',
    'ACTIVE_RECOVERY_DEADLINE',
    'ACTIVE_RECOVERY_FAILED',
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
    'AGE_',
    'AGE_AUTHENTICATED_DECRYPTION_FAILED',
    'AGE_ENCRYPTION_FAILED',
    'AGE_RECIPIENT_INVALID',
    'ALL',
    'AMASI267_ACCEPTED_IMAGE_WORKER_HELPERS_PREPARED',
    'AMASI267_ACTIVATED_WITH_FULL34_META_AND_VERIFIED_OFFHOST_BACKUP',
    'AMASI267_ACTIVE_PROFILE_VERIFIED',
    'AMASI267_ACTIVE_PROFILE_VERIFIED_INGRESS_HELD_FOR_OFFHOST_EXPORT',
    'AMASI267_BACKUP_CAPTURE_FAILED',
    'AMASI267_NEW_BACKUP_CAPTURED',
    'AMASI267_OPEN_TEST_INBOX_ACTIVE_NO_EXPIRY',
    'AMASI267_PARTIAL_SWITCH_REVIEW_REQUIRED_DO_NOT_RETRY',
    'AMASI267_PREFLIGHT_PASS',
    'AMASI267_PRESTART_ROLLBACK_VERIFIED',
    'AMASI267_SWITCH_',
    'AMASI267_SWITCH_AND_BACKUP_PASS',
    'APPLICATION_IDENTITY_INVALID',
    'APPROVED_BANK_CHANGED',
    'APPROVED_BANK_REQUIRED',
    'APPROVED_PARENT_HELPER_DIRECTORY_REQUIRED',
    'APPROVED_PARENT_HELPER_HASH_REQUIRED',
    'APP_BACKUP_CAPTURE_FAILED',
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
    'BACKUP_BUSY_AND_STALE',
    'BACKUP_CIPHERTEXT_NOT_PRIVATE',
    'BACKUP_DEADLINE_EXCEEDED',
    'BACKUP_DIGEST_INVALID',
    'BACKUP_ENTRY_LIMIT',
    'BACKUP_EVENT_PING_DELIVERY_UNCERTAIN',
    'BACKUP_EXPORT_NOT_MATCHED',
    'BACKUP_FILE_INVALID',
    'BACKUP_LINK_ESCAPE',
    'BACKUP_METADATA_COUNT_INVALID',
    'BACKUP_METADATA_INVALID',
    'BACKUP_METADATA_NAME_INVALID',
    'BACKUP_METADATA_NAME_MISMATCH',
    'BACKUP_METADATA_UNAVAILABLE',
    'BACKUP_NODE_IDENTITY_PATH_FORBIDDEN',
    'BACKUP_OBSERVATION_FAILED',
    'BACKUP_OR_EXPORT_SIGNAL_FAILED',
    'BACKUP_RETENTION_CAP_REACHED',
    'BACKUP_SCOPE_CHANGED',
    'BACKUP_SERVICE_BUSY',
    'BACKUP_SERVICE_FAILED',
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
    'BACKUP_SUCCESS_JOURNAL_FAILED',
    'BACKUP_TIMER_NOT_ACTIVE',
    'BACKUP_TIMER_PAUSE_FAILED',
    'BACKUP_TIMER_RESUME_FAILED',
    'BACKUP_TIMER_RESUME_UNVERIFIED',
    'BACKUP_TIMESTAMP_FUTURE',
    'BACKUP_TIMESTAMP_INVALID',
    'BACKUP_TIME_INVALID',
    'BASE_SOURCE',
    'BEGIN',
    'BOT',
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
    'CATALOG_MAINTENANCE_PAUSE_REVIEW_REQUIRED',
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
    'COMMIT',
    'COMPONENT_CAPTURE_FAILED',
    'COMPONENT_SIZE_LIMIT',
    'COMPOSE_',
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
    'CW_ACTIVE_BACKUP_OR_EXPORT_FAILED',
    'CW_ACTIVE_PROFILE_CHANGED',
    'CW_BACKUP_CAPTURE_STUCK',
    'CW_BACKUP_LAST_ATTEMPT_FAILED',
    'CW_BACKUP_LATEST_MISSING',
    'CW_BACKUP_OBSERVATION_FAILED',
    'CW_BACKUP_OBSERVER_SOURCE_INVALID',
    'CW_BACKUP_SERVICE_CONTRACT_CHANGED',
    'CW_BACKUP_SERVICE_FAILED',
    'CW_BACKUP_SNAPSHOT_STALE',
    'CW_BACKUP_TIMER_NOT_ENABLED',
    'CW_OFFHOST_ACK_MISSING',
    'CW_OFFHOST_EXPORT_STALE',
    'CW_PROFILE_NOT_VERIFIED',
    'CW_V2_BACKUP_FIRST_CAPTURE_REQUIRED',
    'CW_V2_OFFHOST_ACK_REQUIRED',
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
    'DEPENDENCY_SOURCE_REJECTED',
    'DIRECTORY_PAYLOAD_INVALID',
    'DOCKER_',
    'DOCKER_ENV_OVERRIDE_FORBIDDEN',
    'DOCKER_OVERRIDE_FORBIDDEN',
    'DOCKER_ROOT_UNAVAILABLE',
    'DUMP_FORMAT_INVALID',
    'DUPLICATE_CREDENTIAL_BINDING',
    'DUPLICATE_JSON_KEY',
    'DUPLICATE_MEDIA_MANIFEST_ENTRY',
    'DUPLICATE_OR_EXCESS_MEMBERS',
    'EARLY_RESUME_FAILED',
    'EDGE_ACTIVATION_OR_SERVICE_FAILED',
    'EDGE_ACTIVE_WITHOUT_APPROVAL',
    'EDGE_DISABLED_STATE_INVALID',
    'EFFECTIVE_CREDENTIAL_SCOPE_CHANGED',
    'EGRESS_OR_NETWORK_GUARD_FAILED',
    'EMPTY_CIPHERTEXT',
    'ENVIRONMENT_INVALID',
    'ENV_FORMAT_INVALID',
    'ENV_RUBYOPT_OVERRIDE_FORBIDDEN',
    'ENV_SCOPE_INVALID',
    'EXCLUSIVE_ACTIVE_OWNERSHIP_INVALID',
    'EXCLUSIVE_TARGET_APPEARED',
    'EXCLUSIVE_TARGET_EXISTS',
    'EXISTING_LOCK_BUSY',
    'EXISTING_LOCK_CHANGED',
    'EXISTING_LOCK_REJECTED',
    'EXISTING_OWNER_METHOD_HASH_CHANGED',
    'EXISTING_SWITCH_INTENT_REVIEW_REQUIRED',
    'EXISTING_TIMER_REJECTED',
    'EXPECTED_BOT',
    'EXPECTED_CIPHERTEXT_MISMATCH',
    'EXPECTED_CIPHER_HASH_INVALID',
    'EXPECTED_DATASET_LIMIT',
    'EXPECTED_ENV',
    'EXPECTED_FLAGS',
    'EXPECTED_INDEX',
    'EXPECTED_SNAPSHOT',
    'EXPIRED_PREDECESSOR_HEALTH_NOT_RESTORED',
    'EXPLICIT_SINGLE_STAGE_REQUIRED',
    'EXPORT_CIPHER_HASH_MISMATCH',
    'EXTRACTION_SCOPE_PROOF_REQUIRED',
    'FENCES_OR_QUEUE_CHANGED_BEFORE_START',
    'FENCE_OR_ATTEMPT_CHANGED',
    'FENCE_OR_ATTEMPT_CHANGED_BEFORE_INGRESS',
    'FENCE_SUMMARY_INVALID',
    'FILESYSTEM_METRICS_UNAVAILABLE',
    'FILE_ATTRIBUTE_REPARSE_POINT',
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
    'FLAGS',
    'FRAME_HEADER_LIMIT',
    'FRAME_PAYLOAD_HASH_MISMATCH',
    'FRAME_TOTAL_LIMIT',
    'FRAME_TRAILING_BYTES',
    'FRAME_TRUNCATED',
    'FRESH_BACKUP_REQUIRED',
    'FRESH_CUTOVER_PROOF_REQUIRED',
    'FRESH_DATABASE_DATA_MOUNT_REQUIRED',
    'FRESH_MEDIA_MOVE_NOT_COMPLETED',
    'FRONTEND_URL',
    'FROZEN_LAB_HELPER_INVALID',
    'FSTYPE',
    'GENERATED_HELPER_DRIFT',
    'GENERATED_MAINTENANCE_DRIFT',
    'GET',
    'GLOBAL_HELPER_EXECSTART_INVALID',
    'GLOBAL_HELPER_EXECSTART_NOT_UNIQUE',
    'HEAD',
    'HEADER_PROFILE_INVALID',
    'HEADER_SIZE_INVALID',
    'HELPER',
    'HELPER_DIGEST_INVALID',
    'HELPER_SET_CHANGED',
    'HELPER_SHA256',
    'HISTORICAL_DELTA_CHANGED',
    'HISTORICAL_WORKER_DELTA_HASH_MISMATCH',
    'HOME',
    'HOST_BACKUP',
    'HOST_BACKUP_ACTIVE_SOURCE_PIN_NOT_MATCHED',
    'HOST_BACKUP_UNIT_NOT_LOADED',
    'HOST_HEALTH_OK',
    'HOST_OBSERVATION_FAILED',
    'HOST_PREPARATION_DEADLINE',
    'HTTPS_PROXY',
    'HTTP_PROXY',
    'IMAGE',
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
    'INGRESS_PAUSE_REVIEW_REQUIRED',
    'INGRESS_RESUMED_TOO_EARLY',
    'INGRESS_RESUME_FAILED',
    'INGRESS_RESUME_UNVERIFIED',
    'INSUFFICIENT_IMAGE_SPACE',
    'INSUFFICIENT_SAFE_IMPORT_SPACE',
    'INVALID_JSON',
    'INVALID_TREE_INPUT',
    'IPAM',
    'ISOLATED_SCHEMA_READ_FAILED',
    'JSON_BYTES_INVALID',
    'KNOWLEDGE_PLAN_CHANGED',
    'LANG',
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
    'LOCAL_COMMAND_FAILED',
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
    'MEZAN_META_CATALOG_READ',
    'MEZAN_META_CATALOG_SEND',
    'MEZAN_NATIVE_CART_CATALOG_ID',
    'MEZAN_NATIVE_CART_INTAKE',
    'MONITOR',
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
    'NATIVE_LAUNCH_SHA',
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
    'NEW_CONTROLLER_BINDING_REJECTED',
    'NEW_NAMESPACE_ALREADY_PRESENT',
    'NEW_NAMESPACE_CHANGED',
    'NEW_NATIVE_START_FAILED',
    'NEW_OFFHOST_EXPORT_NOT_BOUND',
    'NEW_RAILS_START_FAILED',
    'NEW_SIDEKIQ_START_FAILED',
    'NEW_UNIT_WORKDIR_MISMATCH',
    'NODE_ENV',
    'NODE_IDENTITY_IN_APP_ARCHIVE',
    'NONFINITE_JSON',
    'NO_SWITCH_STARTED',
    'OBSERVATION_IDENTITY_CHANGED',
    'OBSERVE_ONLY_REQUIRED',
    'OFFHOST_ACK_BINDING_INVALID',
    'OFFHOST_BACKUP_NOT_BOUND',
    'OFFHOST_BACKUP_TIME_CHANGED',
    'OFFHOST_BUSY_AND_STALE',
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
    'OPEN_V2_PREDECESSOR_OBSERVED',
    'OPEN_WINDOW_INVALID',
    'OPERATION',
    'ORIGINAL_ACCEPTED_CACHE_REQUIRED',
    'ORIGINAL_BINDING_CHANGED',
    'ORIGINAL_CREDENTIAL_DROPIN_CHANGED',
    'ORIGINAL_MAINTENANCE_ACTIVE',
    'ORIGINAL_NATIVE_CREDENTIALS_CHANGED',
    'ORIGINAL_NATIVE_UNIT_CHANGED',
    'ORIGINAL_PREPARED_PATH_CHANGED',
    'ORIGINAL_PREPARED_PROFILE_CHANGED',
    'ORIGINAL_PREPARED_TEMPLATE_CHANGED',
    'OUTPUT_INVENTORY_CHANGED',
    'OUTPUT_LIMIT',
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
    'PARENT_RUNTIME_TEMPLATE_CHANGED',
    'PARENT_WORKER_MANIFEST_CHANGED',
    'PARTIAL_LOCAL_ROUTINE_EXPORT_REQUIRES_REVIEW',
    'PARTIAL_NATIVE_FENCE_FAILED',
    'PARTIAL_SENDER_FENCE_REVIEW_REQUIRED',
    'PARTIAL_SIDEKIQ_FENCE_FAILED',
    'PARTIAL_SIDEKIQ_IDENTITY_CHANGED',
    'PATH',
    'PG_SCHEMA_PROFILE_CHANGED',
    'PG_SNAPSHOT_CLOSE_FAILED',
    'PG_SNAPSHOT_QUERY_FAILED',
    'PG_SNAPSHOT_TOKEN_INVALID',
    'PING_BODY_SCOPE_INVALID',
    'PING_BODY_SIZE_INVALID',
    'PING_HTTP_',
    'PING_NOT_ACCEPTED',
    'PING_PERCENTAGES_INVALID',
    'PING_TRANSPORT_FAILED',
    'PINNED_ROUTINE_COMMAND_FAILED',
    'PLATFORM_SERVICE_FAILED',
    'POST',
    'POSTGRES_DATABASE',
    'POSTGRES_HOST',
    'POSTGRES_PASSWORD',
    'POSTGRES_PORT',
    'POSTGRES_SNAPSHOT_PROOF_MISSING',
    'POSTGRES_USERNAME',
    'PREPARED_HELPER_SET_CHANGED',
    'PREPARED_PROFILE_CHANGED',
    'PREPARED_TEMPLATE_CHANGED',
    'PREPARE_PREFLIGHT_PASS',
    'PRESERVED_CONTAINER_CHANGED',
    'PRESERVED_MEDIA_ALREADY_EXISTS',
    'PRESTART_ROLLBACK_NOT_AUTHORIZED',
    'PRESTART_ROLLBACK_VERIFIED',
    'PREVIOUS_DELTA_SHA',
    'PREVIOUS_SOURCE',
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
    'PRIVATE_ACCESS_OBSERVATION_FAILED',
    'PRIVATE_ACCESS_OR_IDENTITY_GATE_FAILED',
    'PRIVATE_ACCESS_SOURCE_INVALID',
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
    'RAILS_ENV',
    'READER_SHA256',
    'READ_ONLY_COMMAND_FAILED',
    'READ_ONLY_OPERATION_REQUIRED',
    'READ_SIZE_INVALID',
    'REAL_OWNER_CONSOLE_REQUIRED',
    'RECEIPT_HASH_CHANGED',
    'RECEIPT_HASH_MISMATCH',
    'RECEIPT_IDENTITY_CHANGED',
    'RECEIPT_SHA',
    'RECOVERY_DATABASE_SET_MISSING',
    'RECOVERY_RUN_NOT_TMPFS',
    'REDIS_PASSWORD',
    'REDIS_URL',
    'REGULAR_LINK_FORBIDDEN',
    'RELEASE',
    'REMOTE_HELPER_PIN_INVALID',
    'RESUME_NOT_VERIFIED',
    'RETAINED_DATABASE_MEMORY_LIMIT',
    'RETAINED_ROUTINE_EXPORT_MISMATCH',
    'RETIRED_CONTAINER_NOT_FENCED',
    'REVISION_CONTRACT_REJECTED',
    'REVISION_CONTRACT_UNBOUND',
    'REVISION_PACKAGE_REJECTED',
    'REVISION_PARENT_BINDING_CHANGED',
    'REVISION_PROGRAM_REJECTED',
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
    'ROUTINE_OWNER_EXPORT_FAILED',
    'ROUTINE_REMOTE_ACK_INVALID',
    'ROUTINE_REMOTE_SNAPSHOT_STALE',
    'ROUTINE_SCOPE_CHANGED',
    'RUBYOPT',
    'RUBYOPT_EVIDENCE_CHANGED',
    'RUBYOPT_PREPARATION_REVIEW_REQUIRED',
    'RUBY_ADAPTER_PIN_MISMATCH',
    'RUNTIME_AUTHORITY_CHANGED',
    'RUNTIME_CAPS_CHANGED',
    'RUNTIME_CHANGED_DURING_SWITCH',
    'RUNTIME_PATH_INVALID',
    'RUNTIME_PILOT_CHANGED',
    'RUNTIME_SCOPE_CHANGED',
    'RW',
    'SAFE_OBSERVATION_FAILED',
    'SAFE_OBSERVATION_FAILURE',
    'SCOPE',
    'SECRET_KEY_BASE',
    'SHARED_WRITE_START_BARRIER_MISSING',
    'SIDEKIQ_DRAIN_FAILED',
    'SIDEKIQ_HEALTH_NOT_READY',
    'SIDEKIQ_QUIET_FAILED',
    'SNAPSHOT_ID_INVALID',
    'SNAPSHOT_METADATA_INVALID',
    'SOURCE',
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
    'SPOOL',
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
    'STAGE_REJECTED_REVIEW_PRIVATE_STATE',
    'STATE_LEDGER_NOT_PROTECTED',
    'STATE_TRANSFER_ID_INVALID',
    'STOREFRONT_HTTPS_HOST_NOT_APPROVED',
    'STOREFRONT_TRANSPORT_SCOPE_CHANGED',
    'STREAM_READ_REQUEST_INVALID',
    'SUCCESSOR_RUN',
    'SUCCESSOR_SHA',
    'SYMLINK_ROOT_ESCAPE',
    'SYMLINK_TARGET_INVALID',
    'SYMLINK_TOPOLOGY_INVALID',
    'SYNTHETIC_RECOVERY_OK',
    'SYSTEMD_RELOAD_FAILED',
    'TEMPLATE_DIGEST_INVALID',
    'TRANSITION_RECEIPT_REJECTED',
    'TREE_SPECIAL_FILE',
    'TREE_SYMLINK',
    'TSTP',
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


class PreparationRejected(Exception):
    pass


class PreparationDeadline(BaseException):
    pass


def need(ok, code):
    if not ok:
        raise PreparationRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def reason(exc):
    code = str(exc)
    return code if code in ERROR_CODES and code != "PREPARE_PREFLIGHT_PASS" else "RUBYOPT_PREPARATION_REVIEW_REQUIRED"


def contract():
    value = REVISION_CONTRACT
    need(type(value) is dict and bool(value), "REVISION_CONTRACT_UNBOUND")
    need(set(value) == CONTRACT_KEYS and value["schema"] == "amasi267_rubyopt_revision_build_v1"
         and value["revision"] == "rubyopt-v1" and value["source_sha"] == SOURCE_SHA
         and value["image_id"] == IMAGE_ID and value["receipt_sha256"] == RECEIPT_SHA256
         and value["activation_performed"] is False and value["paths"] == PATHS,
         "REVISION_CONTRACT_REJECTED")
    need(value["original_package"] == {"bytes": 130423, "sha256": ORIGINAL_PACKAGE_SHA256}
         and value["corrected_meta_source"] == {"bytes": 24340, "sha256": SEMANTIC_META_SHA256}
         and value["parent_prepared_profile"] == {"path": "/root/amasi-ovh-setup/profile-267-e478f145/inactive-manifest.json",
                                                "sha256": PARENT_PROFILE_SHA256}, "REVISION_CONTRACT_REJECTED")
    members = value["program_members"]
    need(type(members) is dict and len(members) == 20 and type(value["changed_members"]) is list
         and len(value["changed_members"]) == len(set(value["changed_members"])) == 4
         and set(value["changed_members"]) <= set(members), "REVISION_CONTRACT_REJECTED")
    for name, entry in members.items():
        need(type(name) is str and re.fullmatch(r"[A-Za-z0-9_./-]{1,180}", name)
             and all(part not in ("", ".", "..") for part in name.split("/"))
             and type(entry) is dict and set(entry) == {"bytes", "sha256"}
             and type(entry["bytes"]) is int and 0 < entry["bytes"] <= MAX_PROGRAM_BYTES
             and type(entry["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]),
             "REVISION_CONTRACT_REJECTED")
    package = value["package"]
    need(type(package) is dict and set(package) == {"name", "bytes", "sha256"}
         and type(package["name"]) is str and re.fullmatch(r"[A-Za-z0-9_-]+\.zip", package["name"])
         and type(package["bytes"]) is int and 0 < package["bytes"] <= MAX_ZIP_BYTES
         and type(package["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", package["sha256"])
         and value["controller_sha256"] == members.get("activate267_host.py", {}).get("sha256")
         and sum(entry["bytes"] for entry in members.values()) <= MAX_PROGRAM_BYTES,
         "REVISION_CONTRACT_REJECTED")
    return value


def authenticate_package(raw, value, original_members):
    need(type(raw) is bytes and len(raw) == value["package"]["bytes"]
         and sha(raw) == value["package"]["sha256"]
         and set(value["program_members"]) == set(original_members), "REVISION_PACKAGE_REJECTED")
    need(set(value["changed_members"]) == {name for name, entry in value["program_members"].items()
         if entry["sha256"] != original_members[name]}, "REVISION_PROGRAM_REJECTED")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        need(len(entries) == 20 and len({entry.filename for entry in entries}) == 20
             and {entry.filename for entry in entries} == set(value["program_members"]), "REVISION_PACKAGE_REJECTED")
        result = {}
        for entry in entries:
            expected = value["program_members"][entry.filename]
            need(not entry.is_dir() and not entry.flag_bits & 1 and not stat.S_ISLNK(entry.external_attr >> 16)
                 and entry.file_size == expected["bytes"], "REVISION_PACKAGE_REJECTED")
            member = archive.read(entry)
            need(len(member) == expected["bytes"] and sha(member) == expected["sha256"], "REVISION_PROGRAM_REJECTED")
            result[entry.filename] = member
    return result


def dependencies(sources):
    need(type(sources) is dict and set(sources) == set(DEPENDENCIES), "DEPENDENCY_SOURCE_REJECTED")
    for name, (size, pin) in DEPENDENCIES.items():
        raw = sources[name]
        need(type(raw) is bytes and len(raw) == size and sha(raw) == pin, "DEPENDENCY_SOURCE_REJECTED")
    module = types.ModuleType("verified267_rubyopt_environment")
    module.__file__ = "inspect267_environment_host.py"
    exec(compile(sources[module.__file__], module.__file__, "exec"), module.__dict__)
    preflight = module.load_preflight(sources["diagnose267_preflight_host.py"])
    frames = preflight.Frames()
    diagnostic = preflight.dependency(sources["diagnose267_prepare_host.py"], frames)
    return module, preflight, diagnostic, frames


def existing_exclusive_lock(path, diagnostic):
    # Established order: stage -> Meta -> existing continuation -> capture.
    # No acquire()/main()/perform_stage() call may recreate or reacquire them.
    for parent in (path.parent, *path.parent.parents):
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode) and info.st_uid == 0,
             "EXISTING_LOCK_REJECTED")
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and before.st_nlink == 1
         and stat.S_IMODE(before.st_mode) == 0o600, "EXISTING_LOCK_REJECTED")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        need(diagnostic.identity(before) == diagnostic.identity(os.fstat(fd)), "EXISTING_LOCK_CHANGED")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PreparationRejected("EXISTING_LOCK_BUSY") from None
        need(diagnostic.identity(before) == diagnostic.identity(os.fstat(fd)) == diagnostic.identity(path.lstat()),
             "EXISTING_LOCK_CHANGED")
        return fd
    except BaseException:
        os.close(fd)
        raise


def new_paths(value):
    paths = value["paths"]
    return [Path(paths[key]) for key in ("stage", "profile", "tools", "meta_tools")] + [
        Path("/etc/systemd/system") / paths[key] for key in ("meta_service", "meta_timer")]


def require_absent(paths, diagnostic):
    for path in paths:
        diagnostic.safe_dir(path.parent)
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise PreparationRejected("NEW_NAMESPACE_ALREADY_PRESENT")


def exact_environment(controller, stack, environment, diagnostic):
    path = stack.OLD_CONFIG / "chatwoot-active.env"
    env_raw = diagnostic.read_protected(path, limit=131072)
    stack.environment_guard()
    active = stack.parse_env(path)
    need(diagnostic.read_protected(path, limit=131072) == env_raw, "RUBYOPT_EVIDENCE_CHANGED")
    file_shape = environment.classify([key + "=" + val for key, val in active.items()])
    need(file_shape["original_parser_accepts"] and file_shape["entry_count"] == file_shape["distinct_key_count"] == 53,
         "RUBYOPT_EVIDENCE_CHANGED")
    images = {"old": environment.image_observation(controller, controller.OLD_IMAGE),
              "new": environment.image_observation(controller, controller.IMAGE)}
    for row in images.values():
        shape = environment.classify(row["Config"].get("Env"))
        need(shape["original_parser_accepts"] and shape["entry_count"] == shape["distinct_key_count"] == 19,
             "RUBYOPT_EVIDENCE_CHANGED")
    profiles = {}
    for role in controller.ROLES:
        key, name, owner, address, front, side = role
        row = controller.inspect(name)
        profiles[key] = environment.container_binding(row, name, controller.OLD_IMAGE)
        stack.validate_active_app(stack.inspect(name), name, owner, address, front, side, True)
        values = row["Config"].get("Env")
        shape = environment.classify(values)
        need(shape["entry_count"] == shape["scanned_entry_count"] == 54 and shape["distinct_key_count"] == 53
             and shape["duplicate_groups"] == shape["duplicate_identical_groups"] == shape["duplicate_extra_entries"] == 1
             and shape["duplicate_conflicting_groups"] == shape["invalid_key_entries"] == shape["non_string_entries"]
                 == shape["missing_separator_entries"] == shape["nul_entries"] == 0
             and shape["first_rejection_category"] == "duplicate_identical" and shape["first_rejection_index"] == 53,
             "RUBYOPT_EVIDENCE_CHANGED")
        rows = environment.provenance(values, images["old"]["Config"].get("Env"),
                                      images["new"]["Config"].get("Env"), active)
        ruby = rows[0]
        need(ruby["label"] == "RUBYOPT" and ruby["problem_groups"] == ruby["duplicate_identical_groups"] == 1
             and ruby["problem_entries"] == 2 and ruby["active_file_all_values_match_groups"] == 1
             and all(ruby[key] is True for key in environment.PROVENANCE_BOOL_FIELDS)
             and all(row["problem_groups"] == 0 for row in rows[1:]), "RUBYOPT_EVIDENCE_CHANGED")
    need(set(profiles) == {"rails", "sidekiq"}, "RUBYOPT_EVIDENCE_CHANGED")
    return {"profiles": profiles, "images": images, "environment_path": path, "environment_raw": env_raw}


def unchanged(controller, stack, environment, preflight, diagnostic, state):
    need(preflight.frontier(controller, diagnostic) == state["frontier"], "ORIGINAL_BINDING_CHANGED")
    controller.verify_prepared()
    need(controller.read(controller.RUNTIME, controller.OLD_CONFIG_PIN) == state["runtime"]
         and controller.read(controller.ACTIVATION) == state["activation"], "ORIGINAL_BINDING_CHANGED")
    observed = exact_environment(controller, stack, environment, diagnostic)
    need(observed == state["environment"], "ORIGINAL_BINDING_CHANGED")
    controller.host_guard()


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_exclusive(path, raw, diagnostic):
    diagnostic.safe_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    need(diagnostic.read_protected(path, sha(raw), max(len(raw), 1)) == raw, "TRANSITION_RECEIPT_REJECTED")
    sync_dir(path.parent)


def install_program(value, members, diagnostic):
    program = Path(value["paths"]["program"])
    os.mkdir(program, 0o700)
    diagnostic.safe_dir(program)
    created = {program}
    for name, raw in sorted(members.items()):
        current = program
        for part in Path(name).parts[:-1]:
            current = current / part
            if current not in created:
                os.mkdir(current, 0o700)
                diagnostic.safe_dir(current)
                created.add(current)
        write_exclusive(program / name, raw, diagnostic)
    for path in sorted(created, key=lambda path: len(path.parts), reverse=True):
        sync_dir(path)
    sync_dir(program.parent)


def new_controller(value, diagnostic):
    program = Path(value["paths"]["program"])
    found, directories = set(), set()
    expected_directories = {str(parent) for name in value["program_members"]
                            for parent in Path(name).parents if str(parent) != "."}
    diagnostic.safe_dir(program)
    for count, path in enumerate(program.rglob("*"), 1):
        need(count <= 40, "REVISION_PROGRAM_REJECTED")
        info = path.lstat()
        need(not stat.S_ISLNK(info.st_mode), "REVISION_PROGRAM_REJECTED")
        relative = path.relative_to(program).as_posix()
        if stat.S_ISDIR(info.st_mode):
            diagnostic.safe_dir(path)
            directories.add(relative)
        else:
            need(stat.S_ISREG(info.st_mode), "REVISION_PROGRAM_REJECTED")
            found.add(relative)
    need(found == set(value["program_members"]) and directories == expected_directories,
         "REVISION_PROGRAM_REJECTED")
    for name, info in value["program_members"].items():
        diagnostic.read_protected(program / name, info["sha256"], info["bytes"])
    raw = diagnostic.read_protected(program / "activate267_host.py", value["controller_sha256"])
    controller = diagnostic.module_from_bytes(raw, program / "activate267_host.py", "verified267_rubyopt_controller")
    expected = {name: info["sha256"] for name, info in value["program_members"].items() if name != "activate267_host.py"}
    need(controller.MODULE_PINS == expected and controller.SOURCE == SOURCE_SHA and controller.IMAGE == IMAGE_ID,
         "NEW_CONTROLLER_BINDING_REJECTED")
    for attribute, key in (("STAGE", "stage"), ("PROGRAM", "program"), ("PROFILE", "profile"), ("TOOLS", "tools"),
                           ("META_TOOLS", "meta_tools"), ("BUNDLE", "bundle"), ("RELEASE", "release"),
                           ("JOURNAL", "switch_journal"), ("META_SERVICE", "meta_service"), ("META_TIMER", "meta_timer"),
                           ("RELEASE_CACHE", "release_cache")):
        need(str(getattr(controller, attribute)) == value["paths"][key], "NEW_CONTROLLER_BINDING_REJECTED")
    need(controller.OPERATIONS_REVISION == "rubyopt-v1"
         and controller.ORIGINAL_PREPARED_SHA256 == PARENT_PROFILE_SHA256
         and controller.ORIGINAL_CONTROLLER_SHA256 == diagnostic.CONTROLLER_SHA256,
         "NEW_CONTROLLER_BINDING_REJECTED")
    controller.host_guard()
    return controller


@contextlib.contextmanager
def preparation_deadline():
    need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "EXISTING_TIMER_REJECTED")
    old_handler = signal.getsignal(signal.SIGALRM)
    def expired(_number, _frame):
        raise PreparationDeadline("HOST_PREPARATION_DEADLINE")
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, MAX_PREPARATION_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)


def base_result():
    return dict(schema=SCHEMA, source_sha=SOURCE_SHA, ok=False, activation_requested=False,
        activation_performed=False, provider_called=False, retry_permitted=False, stage="authenticate",
        reason_code="RUBYOPT_PREPARATION_REVIEW_REQUIRED", prepare_passed=False, preflight_passed=False,
        old_records_untouched=False, safe_to_resume_old_task=False, profile_sha256=None,
        host_transition_claimed=False, partial_preparation_retained=False)


def prepare_once(program_members, dependency_sources, reviewed_program_zip):
    report = base_result()
    fds = []
    controller = diagnostic = runner = state = stack = environment = preflight = None
    stage_path = None
    prior_umask = os.umask(0o077)
    prior_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        value = contract()
        members = authenticate_package(reviewed_program_zip, value, program_members)
        environment, preflight, diagnostic, frames = dependencies(dependency_sources)
        runner = preflight.ReadOnlyCommands()
        with contextlib.redirect_stdout(diagnostic.Quiet()), contextlib.redirect_stderr(diagnostic.Quiet()):
            with runner.guard():
                controller = diagnostic.authenticate(program_members)
                preflight.bind_readonly(controller, diagnostic, runner, frames)
                controller.host_guard()
                report["stage"] = "admission"
                for path in (controller.LOCK, preflight.META_LOCK, preflight.PAIR / "lock", controller.BACKUP_LOCK):
                    fds.append(existing_exclusive_lock(path, diagnostic))
                frontier = preflight.frontier(controller, diagnostic)
                manifest = controller.verify_prepared()
                _, old, _, _, _, prior_raw, activation = controller.old_profile()
                need(sha(activation) == manifest["previous_activation_sha256"], "ORIGINAL_BINDING_CHANGED")
                stack = controller.load(controller.STACK, controller.STACK_PIN, "verified267_parent_stack")
                stack.APP = controller.OLD_IMAGE
                stack.host_guard()
                need(controller.safe_prior_task(), "ORIGINAL_BINDING_CHANGED")
                need(not controller.running(controller.BACKUP_UNIT)
                     and not controller.running("amasi-host-backup.service"), "MAINTENANCE_SERVICES_NOT_READY")
                for unit in (controller.META_SERVICE, controller.META_TIMER):
                    need(not controller.running(unit), "ORIGINAL_BINDING_CHANGED")
                observed = exact_environment(controller, stack, environment, diagnostic)
                state = {"frontier": frontier, "runtime": prior_raw, "activation": activation, "environment": observed}
                # No implicit capture/export: an expired/missing prior backup is
                # a safe stop before any transition namespace is created.
                snapshot = controller.latest_backup(old, source=controller.OLD_SOURCE, image=controller.OLD_IMAGE)
                old.capacity(*old.spool_usage(), extra=snapshot["cipher_bytes"] + 16 * 1024**2)
                require_absent(new_paths(value), diagnostic)
                unchanged(controller, stack, environment, preflight, diagnostic, state)
                report["old_records_untouched"] = True
            with preparation_deadline():
                report["stage"] = "install"
                stage_path = Path(value["paths"]["stage"])
                os.mkdir(stage_path, 0o700)
                report["host_transition_claimed"] = report["partial_preparation_retained"] = True
                diagnostic.safe_dir(stage_path)
                sync_dir(stage_path.parent)
                claim = dict(schema="amasi267_rubyopt_transition_v1", revision_contract_sha256=sha(canonical(value)),
                    source_sha=SOURCE_SHA, parent_profile_sha256=PARENT_PROFILE_SHA256,
                    original_frontier_sha256=sha(canonical(state["frontier"])),
                    previous_runtime_sha256=sha(prior_raw), previous_activation_sha256=sha(activation),
                    package_sha256=value["package"]["sha256"], controller_sha256=value["controller_sha256"],
                    created_at_unix=int(time.time()), activation_requested=False, retry_permitted=False)
                write_exclusive(stage_path / "transition.json", canonical(claim), diagnostic)
                install_program(value, members, diagnostic)
                new = new_controller(value, diagnostic)
                write_exclusive(stage_path / "installed.json", canonical({"program_verified": True,
                    "controller_sha256": value["controller_sha256"]}), diagnostic)
                report["stage"] = "prepare"
                require_absent(new_paths(value)[1:], diagnostic)
                write_exclusive(stage_path / "prepare-started.json", canonical({"started_at_unix": int(time.time())}), diagnostic)
                prepared = new.prepare()
                new.verify_prepared(prepared)
                profile_pin = sha(diagnostic.read_protected(new.PROFILE / "inactive-manifest.json"))
                write_exclusive(stage_path / "prepare-complete.json", canonical({"profile_sha256": profile_pin}), diagnostic)
                report.update(prepare_passed=True, profile_sha256=profile_pin)
                report["stage"] = "preflight"
                write_exclusive(stage_path / "preflight-started.json", canonical({"started_at_unix": int(time.time())}), diagnostic)
                context = new.preflight()
                need(type(context) is dict and type(context.get("proof")) is dict
                     and context["proof"].get("activation_performed") is False
                     and context["proof"].get("source_sha") == SOURCE_SHA, "TRANSITION_RECEIPT_REJECTED")
                write_exclusive(stage_path / "preflight-complete.json", canonical({"profile_sha256": profile_pin,
                    "private_proof_sha256": sha(canonical(context["proof"]))}), diagnostic)
                report["preflight_passed"] = True
            report["stage"] = "verify"
            with runner.guard():
                unchanged(controller, stack, environment, preflight, diagnostic, state)
                need(controller.safe_prior_task(), "ORIGINAL_BINDING_CHANGED")
                need(sha(diagnostic.read_protected(new.PROFILE / "inactive-manifest.json")) == profile_pin,
                     "NEW_NAMESPACE_CHANGED")
            report.update(old_records_untouched=True, safe_to_resume_old_task=True)
            write_exclusive(stage_path / "complete.json", canonical({"schema": SCHEMA, "source_sha": SOURCE_SHA,
                "profile_sha256": profile_pin, "prepare_passed": True, "preflight_passed": True,
                "activation_requested": False, "activation_performed": False, "retry_permitted": False}), diagnostic)
            report.update(ok=True, reason_code="PREPARE_PREFLIGHT_PASS", partial_preparation_retained=False)
    except BaseException as exc:
        report.update(ok=False, reason_code=reason(exc), partial_preparation_retained=report["host_transition_claimed"])
    finally:
        # A failing new-stage guard never substitutes for original safe-state
        # verification. No stopped owner record or original journal is written.
        if controller is not None and state is not None and runner is not None:
            try:
                with runner.guard(), contextlib.redirect_stdout(diagnostic.Quiet()), contextlib.redirect_stderr(diagnostic.Quiet()):
                    unchanged(controller, stack, environment, preflight, diagnostic, state)
                    report["old_records_untouched"] = True
                    report["safe_to_resume_old_task"] = controller.safe_prior_task() is True
                    need(report["safe_to_resume_old_task"], "ORIGINAL_BINDING_CHANGED")
            except BaseException:
                report.update(ok=False, old_records_untouched=False, safe_to_resume_old_task=False,
                    partial_preparation_retained=report["host_transition_claimed"])
                if report["reason_code"] == "PREPARE_PREFLIGHT_PASS":
                    report["reason_code"] = "ORIGINAL_BINDING_CHANGED"
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                report.update(ok=False, reason_code="LOCK_RELEASE_REVIEW_REQUIRED",
                    partial_preparation_retained=report["host_transition_claimed"])
        if report["host_transition_claimed"] and not report["ok"] and stage_path is not None:
            try:
                write_exclusive(stage_path / "failure.json", canonical(report), diagnostic)
            except BaseException:
                report["reason_code"] = "FAILURE_RECEIPT_WRITE_REVIEW_REQUIRED"
        sys.dont_write_bytecode = prior_bytecode
        os.umask(prior_umask)
    return report


def main(program_members, dependency_sources, reviewed_program_zip):
    try:
        report = prepare_once(program_members, dependency_sources, reviewed_program_zip)
        need(type(report) is dict and set(report) == REPORT_KEYS, "OUTPUT_LIMIT")
        raw = json.dumps(report, sort_keys=True, ensure_ascii=True, allow_nan=False)
        need(len(raw.encode("ascii")) <= MAX_REPORT, "OUTPUT_LIMIT")
    except BaseException:
        # An unexpected escaping failure may occur after writes. Do not turn
        # it into an invented "no claim" report; the owner must retain unknown.
        print("AMASI267_RUBYOPT_PREPARATION_OUTCOME_UNKNOWN")
        return 2
    print(raw)
    return 0 if report["ok"] else 1
