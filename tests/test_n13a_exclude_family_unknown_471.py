"""#471：exclude_family 含未知 family 名（不在輪換表任何格）→ 400 bad_request，附 known_families。

修前：未知名（例如 provider 名 anthropic）無聲忽略，照開被排除的家族以外的格。
已知名、空值、未帶 的行為與修前一字不變。
"""
import json
import threading
from pathlib import Path

import pytest
from lgwd.errors import ApiError
from lgwd.http import _resolve_query, make_api_server
from lgwd.registry import KNOWN_MODEL_FAMILIES_EXTRA
from tests.test_http_framing import req, exchange, parse_response
from tests.test_n13a_pr3a import _impl_slots, service  # noqa: F401  (service 是 pytest fixture)

ROOT = Path(__file__).resolve().parent.parent


def _table_families(service):
    return sorted({s.family for rs in service._roles_provider().roles.values() for s in rs})


def _known_families(service):
    return sorted(set(_table_families(service)) | KNOWN_MODEL_FAMILIES_EXTRA)


def _rotation_families(service):
    return sorted({slot['family'] for slots in service.rotation()['roles'].values() for slot in slots})


def test_471_unknown_provider_name_is_rejected_with_known_families(service):
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query('role=impl&task_length=short&data=public&exclude_family=anthropic'))
    assert (exc.value.status, exc.value.code) == (400, 'bad_request')
    assert exc.value.extra['known_families'] == _known_families(service)


def test_471_known_families_equal_rotation_families(service):
    assert _table_families(service) == _rotation_families(service)


@pytest.mark.parametrize('family', ['claude-opus', 'claude-fable'])
def test_471_claude_family_not_in_table_is_accepted_as_noop(service, family):
    base = service.resolve_role(_resolve_query('role=impl&task_length=short&data=public'))
    result = service.resolve_role(_resolve_query(f'role=impl&task_length=short&data=public&exclude_family={family}'))
    assert result['meta'] == base['meta']


def test_471_provider_name_still_rejected_with_extras(service):
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query('role=impl&task_length=short&data=public&exclude_family=anthropic'))
    assert exc.value.code == 'bad_request'
    assert set(exc.value.extra['known_families']) == set(_known_families(service))


def test_471_unknown_name_is_not_echoed(service):
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query('role=impl&task_length=short&data=public&exclude_family=zzz,anthropic'))
    body = json.dumps(exc.value.body(), ensure_ascii=False)
    assert 'zzz' not in body and 'anthropic' not in body


@pytest.mark.parametrize('exclude_family', ['deepseek,anthropic', 'anthropic,deepseek', 'deepseek,zzz,google'])
def test_471_mixed_known_and_unknown_is_400(service, exclude_family):
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query(f'role=impl&task_length=short&data=public&exclude_family={exclude_family}'))
    assert (exc.value.status, exc.value.code) == (400, 'bad_request')


def test_471_unknown_name_precedes_no_candidate(service):
    subs = ','.join(sorted({s.subscription for s in _impl_slots(service)}))
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query(f'role=impl&task_length=short&data=public&exclude={subs}&exclude_family=zzz'))
    assert exc.value.code == 'bad_request'


def test_471_unknown_name_precedes_role_not_found(service):
    with pytest.raises(ApiError) as exc:
        service.resolve_role(_resolve_query('role=unknown&task_length=short&exclude_family=anthropic'))
    assert (exc.value.status, exc.value.code) == (400, 'bad_request')


def test_471_known_family_exclusion_unchanged(service):
    result = service.resolve_role(_resolve_query('role=impl&task_length=short&data=public&exclude_family=deepseek'))
    assert result['meta']['skipped'][0]['reason'] == 'excluded_family'
    assert result['meta']['family'] != 'deepseek'
    assert result['meta']['slot'] == 2


@pytest.mark.parametrize('query', [
    'role=impl&task_length=short&data=public',
    'role=impl&task_length=short&data=public&exclude_family=',
])
def test_471_absent_or_empty_exclude_family_unchanged(service, query):
    result = service.resolve_role(_resolve_query(query))
    assert result['meta']['slot'] == 1
    assert result['meta']['family'] == 'deepseek'
    assert result['meta']['skipped'] == []


def test_471_http_400_body_lists_known_families(service):
    server = make_api_server(service, '127.0.0.1', 0, clock=service._clock)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
    thread.start()
    try:
        status, body, _headers = parse_response(exchange(server.server_address[1], req(
            'GET', '/v1/resolve?role=impl&task_length=short&data=public&exclude_family=anthropic')))
        payload = json.loads(body)
        assert status == 400
        assert payload == {'error': 'bad_request', 'known_families': _known_families(service)}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_471_doc_states_family_is_not_provider():
    text = (ROOT / 'docs/model-rotation.md').read_text(encoding='utf-8')
    assert '不是 provider 名' in text
    assert '未知名回 400' in text
