import hashlib
import threading

from wfb_ng.fl.runtime import ServerRuntime


def test_server_runtime_does_not_complete_before_acceptance_timestamp(tmp_path):
    runtime = object.__new__(ServerRuntime)
    runtime._condition = threading.Condition()
    runtime._downlink_completed = True
    runtime._accepted_update_monotonic = {}
    runtime._failure = None
    runtime._fatal_error = None
    runtime._round_id = '550e8400-e29b-41d4-a716-446655440000'
    runtime._state = 'waiting_for_updates'
    runtime._round_dir = str(tmp_path)
    runtime.participant_node_ids = (1,)
    runtime.max_update_size_bytes = 100
    persisted = []

    def write_state(state, **extra):
        persisted.append((state, extra))
        runtime._state = state

    runtime._write_state = write_state
    update_dir = tmp_path / 'updates' / '1'
    update_dir.mkdir(parents=True)
    payload = b'update'
    (update_dir / 'update.bin').write_bytes(payload)
    (update_dir / 'update.manifest.json').write_text(
        '{"schema_version":1,"artifact_type":"update",'
        '"round_id":"550e8400-e29b-41d4-a716-446655440000","node_id":1,"size_bytes":6,'
        '"sha256":"%s"}\n' % hashlib.sha256(payload).hexdigest(),
        encoding='utf-8')

    assert runtime._complete_round_if_ready(
        '550e8400-e29b-41d4-a716-446655440000', str(tmp_path)) is None
    assert persisted == []

    runtime._record_update_acceptance(
        '550e8400-e29b-41d4-a716-446655440000', 1, 12.5)
    result = runtime._complete_round_if_ready(
        '550e8400-e29b-41d4-a716-446655440000', str(tmp_path))
    assert set(result) == {1}
    assert persisted[0][0] == 'succeeded'
