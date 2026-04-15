# sf-validate
Validates a JSONL event stream against RFC-0001 SPANFORGE schema. Verifies every HMAC signature. Checks chain gaps (missing prev_id links). Integrates into CI as a compliance gate.
