import copy
import fnmatch
import hashlib
import json
from pathlib import Path
import pytest
from lgwd.policy import load_policy
from lgwd.roletable import parse, RoleTableError, load_valid

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(str(ROOT / 'policy/default.json'))
RAW = (ROOT / 'policy/role-rotation.default.json').read_bytes()

def test_appendix_and_sha():
    table = parse(RAW, POLICY)
    # #464：各鏈各加一格 claude-company（rev 與 impl 等於 personal 後面緊接），數量隨之 +1／+2
    assert {k:len(v) for k,v in table.roles.items()} == {'impl':12,'qa':7,'rev':10,'arch':6}
    assert table.table_sha == hashlib.sha256(RAW).hexdigest()[:12]


# ---- #386（2026-12-04 本人裁定）：3.8 Flash／Argon／gpt-oss 退出、Neon low 進 review ----

def test_386_rev鏈含neon_low且排在helium_low之後():
    table = parse(RAW, POLICY)
    models = [s.model for s in table.roles['rev']]
    assert 'gemini-4-neon-low' in models
    assert models.count('gemini-4-neon-low') == 1
    assert models.index('gemini-helium-low') < models.index('gemini-4-neon-low')
    neon = next(s for s in table.roles['rev'] if s.model == 'gemini-4-neon-low')
    assert (neon.agent, neon.subscription, neon.tier, neon.family) == (
        'agy', 'antigravity-gemini', 'normal', 'google')
    assert neon.effort is None   # agy 的 effort 走 id 後綴，欄位必須是 null


def test_386_impl與qa鏈不含已退出的模型():
    table = parse(RAW, POLICY)
    for role in ('impl', 'qa'):
        models = [s.model for s in table.roles[role]]
        assert not [m for m in models if m.startswith('gemini-3.8-flash')], role
        assert not [m for m in models if m.startswith('gemini-4-argon')], role
        assert 'gpt-oss-120b-medium' not in models, role


def test_386每條鏈的模型都被對應訂閱的allow涵蓋():
    # load_valid 已逐格檢查 allow 涵蓋、agent 與 privacy；這裡再直接對照一次，
    # 讓 default.json 的 allow 被改壞時不只依賴 roletable 的內部檢查。
    table = load_valid(ROOT / 'policy/role-rotation.default.json', POLICY)
    assert table is not None
    for role, slots in table.roles.items():
        for slot in slots:
            sub = POLICY.subscriptions[slot.subscription]
            assert any(fnmatch.fnmatchcase(slot.model, pattern)
                       for pattern in sub.models_allow), (role, slot.model)


# ---- #388（2026-12-04）：impl／qa 鏈刪 3 格已退出的免費模型、flint-v1.0 換 v1.1 ----

def test_388_impl與qa鏈不含已退出的免費模型():
    table = parse(RAW, POLICY)
    gone = ('glm-5.3-flash-free', 'tidepool-alpha-free', 'recursive/flint-v1.0:free')
    for role in ('impl', 'qa'):
        models = [s.model for s in table.roles[role]]
        for model in gone:
            assert model not in models, (role, model)


# ---- #469（12-12 本人裁定）：impl 鏈的 flint-40b-free（已下架）原地換成 muse-ember-1.1-free ----

def test_469_所有角色鏈都不含flint_40b_free():
    table = parse(RAW, POLICY)
    for role, slots in table.roles.items():
        assert 'flint-40b-free' not in [s.model for s in slots], role


def test_469_impl鏈第4格是muse_ember且旗標與家族正確():
    table = parse(RAW, POLICY)
    slot = table.roles['impl'][3]
    assert slot.model == 'muse-ember-1.1-free'
    assert (slot.agent, slot.subscription, slot.tier, slot.family) == (
        'opencode', 'opencode-zen', 'free', 'muse')
    assert slot.short_only is True
    assert slot.unscored is True
    assert slot.effort is None


def test_469_整張表parse通過且muse_ember被zen的allow涵蓋():
    table = parse(RAW, POLICY)
    allow = POLICY.subscriptions['opencode-zen'].models_allow
    assert any(fnmatch.fnmatchcase('muse-ember-1.1-free', p) for p in allow)
    assert sum(len(v) for v in table.roles.values()) == 12 + 7 + 10 + 6


# 線上對齊閘門（#428）：repo 預設表是無同步表時的 fallback，內容須與線上 keys 庫的 role-rotation.json 一致。
# 下面釘 roles 的正規化 sha256（含 effort、順序、flags）；改表時必須與線上一起改、並同步更新這個值。
# 與線上 keys 庫同步改；PMO 以本檔 roles 內容更新線上（#464：追加 claude-company 格；#469：impl 第 4 格 flint-40b-free 換 muse-ember-1.1-free；#493：helium 取代 hydrogen；#511：claude-code 的 Sonnet 格 5.5→5.6，線上等 MLP 確認 worker 支援後由 PMO 換；#522：ollama-cloud 的 DeepSeek 4 格改 deepseek-v4.1-flash:1214，arch 格 effort max→high）。
ONLINE_ROLES_SHA256 = '77ab6d8a3ded7e9e6fbf7a1b0f906bb92e1a41cb89bfa13d7b88509574b74239'


def test_428_repo預設表roles與線上對齊快照一致():
    import hashlib
    roles = json.loads(RAW)['roles']
    canon = json.dumps(roles, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    assert hashlib.sha256(canon.encode()).hexdigest() == ONLINE_ROLES_SHA256, (
        'repo 預設輪換表與線上對齊快照不同：改表請連同線上 keys 庫一起改，並更新 ONLINE_ROLES_SHA256')


def test_493_rotation預設表agy_gemini格含helium不含hydrogen():
    """#493：helium 同格同檔位取代 hydrogen；impl/qa/rev 含 helium-low、arch 含 helium-medium，皆不含 hydrogen。"""
    table = parse(RAW, POLICY)
    for role in ('impl', 'qa', 'rev', 'arch'):
        models = [s.model for s in table.roles[role] if s.subscription == 'antigravity-gemini']
        assert 'gemini-4-hydrogen-low' not in models
        assert 'gemini-4-hydrogen-medium' not in models
    for role in ('impl', 'qa', 'rev'):
        models = [s.model for s in table.roles[role] if s.subscription == 'antigravity-gemini']
        assert 'gemini-helium-low' in models
    arch_models = [s.model for s in table.roles['arch'] if s.subscription == 'antigravity-gemini']
    assert 'gemini-helium-medium' in arch_models


def test_425_所有鏈不含openrouter格():
    """#425：openrouter 免費模型（particle-1、flint-v1.1）已移除；Gateway 判斷不了其額度。"""
    table = parse(RAW, POLICY)
    for role, slots in table.roles.items():
        assert all(s.subscription != 'openrouter' for s in slots), role
        models = [s.model for s in slots]
        assert 'particle-ai/particle-1:free' not in models, role
        assert 'recursive/flint-v1.1:free' not in models, role

@pytest.mark.parametrize('change', ['extra_role','family','tier','wildcard','prefix','effort','order','duplicate','flag','schema'])
def test_invalid_table(change):
    obj = json.loads(RAW)
    slot = obj['roles']['impl'][0]
    if change == 'extra_role': obj['roles']['PM'] = [slot]
    if change == 'family': slot['family'] = 'BAD'
    if change == 'tier': slot['tier'] = 'other'
    if change == 'wildcard': slot['model'] = '*'
    if change == 'prefix': slot['model'] = 'opencode/test'
    if change == 'effort': obj['roles']['arch'][1]['effort'] = 'high'  # agy 格的 effort 必須是 null
    if change == 'order': obj['roles']['rev'][0]['subscription'] = 'opencode-go'
    if change == 'duplicate': obj['roles']['impl'].append(copy.deepcopy(slot))
    if change == 'flag': slot['unscored'] = 1
    if change == 'schema': obj['schema'] = True
    with pytest.raises(RoleTableError): parse(json.dumps(obj).encode(), POLICY)

def test_bad_json_and_size(tmp_path):
    p = tmp_path / 'table'
    for raw in (b'{"schema":1,"schema":1}', b'NaN', b'['*2000 + b']'*2000, b'x'*1048577):
        p.write_bytes(raw)
        assert load_valid(p, POLICY) is None


# ---- M-3（#347 審計）：每條拒絕規則各一個轉紅測試 -----------------------------
# parse() 把內部的 RoleTableError 包成 'invalid role table'；原因在 __cause__。
# 斷言原因字串，才知道是哪一條規則擋下；只看 raises 會被別的規則誤擋而騙過去。

import dataclasses


def _reason(raw, policy=POLICY):
    with pytest.raises(RoleTableError) as info:
        parse(raw, policy)
    return str(info.value.__cause__)


def _obj():
    return json.loads(RAW)


def _too_large(raw):
    # 大小檢查在 try 之外，直接拋 RoleTableError('too large')，沒有 __cause__
    with pytest.raises(RoleTableError) as info:
        parse(raw, POLICY)
    return str(info.value)


def test_size_limit_boundary():
    # 1 MiB 整（1048576 bytes）允許；多 1 byte 拒絕（尾端空白仍是合法 JSON，只靠大小擋）
    exact = RAW + b' ' * (1048576 - len(RAW))
    assert len(exact) == 1048576
    assert parse(exact, POLICY).table_sha == hashlib.sha256(exact).hexdigest()[:12]
    assert _too_large(exact + b' ') == 'too large'


def test_size_limit_rejects_valid_json_over_limit():
    raw = RAW + b' ' * (1048577 - len(RAW))
    assert json.loads(raw)  # 合法 JSON：只有大小限制能擋
    assert _too_large(raw) == 'too large'


def test_duplicate_key_top_level_and_slot():
    top = b'{"schema":1,' + RAW.lstrip(b'{')
    assert _reason(top) == 'duplicate key'
    obj = _obj()
    slot_raw = json.dumps(obj).replace('"family": "google"', '"family": "google", "family": "google"', 1).encode()
    assert _reason(slot_raw) == 'duplicate key'


@pytest.mark.parametrize('token', ['NaN', 'Infinity', '-Infinity'])
def test_nonfinite_constant_rejected_by_hook(token):
    # schema 寫成非有限數：不靠 schema 檢查擋，要由 parse_constant 先擋（原因 nonfinite）
    raw = RAW.replace(b'"schema": 1', ('"schema": ' + token).encode(), 1)
    assert raw != RAW
    assert _reason(raw) == 'nonfinite'


def test_missing_role_rejected():
    obj = _obj(); del obj['roles']['qa']
    assert _reason(json.dumps(obj).encode()) == 'roles'


def test_slot_agent_must_be_in_subscription_agents():
    obj = _obj()
    slot = obj['roles']['impl'][0]          # opencode-zen 只允許 opencode
    assert slot['subscription'] == 'opencode-zen'
    slot['agent'] = 'claude-code'
    assert _reason(json.dumps(obj).encode()) == 'policy'


def test_privacy_floor_rejects_public_subscription_below_role_floor():
    rp = POLICY.roles['impl']
    strict = dataclasses.replace(POLICY, roles={**POLICY.roles, 'impl': dataclasses.replace(rp, floor='real')})
    assert _reason(RAW, strict) == 'policy'
    # 對照：預設 floor（public）時同一張表合法
    assert parse(RAW, POLICY).roles['impl']


def test_empty_slot_list_rejected():
    obj = _obj(); obj['roles']['rev'] = []
    assert _reason(json.dumps(obj).encode()) == 'slots'


@pytest.mark.parametrize('length,ok', [(200, True), (201, False)])
def test_model_length_boundary(length, ok):
    obj = _obj()
    slot = obj['roles']['impl'][0]          # opencode-zen 允許 "*-free"
    slot['model'] = 'a' * (length - len('-free')) + '-free'
    assert len(slot['model']) == length
    raw = json.dumps(obj).encode()
    if ok:
        parse(raw, POLICY)
    else:
        assert _reason(raw) == 'model'


@pytest.mark.parametrize('effort', ['ultra', 'HIGH', '', 1])
def test_effort_enum_rejected(effort):
    obj = _obj()
    obj['roles']['impl'][0]['effort'] = effort   # opencode 不是 agy，不走 agy 規則
    assert _reason(json.dumps(obj).encode()) == 'effort'


def test_agy_slot_must_not_carry_effort():
    obj = _obj()
    agy = next(s for s in obj['roles']['arch'] if s['agent'] == 'agy')
    agy['effort'] = 'low'
    assert _reason(json.dumps(obj).encode()) == 'effort'


def test_unknown_slot_key_rejected():
    obj = _obj(); obj['roles']['impl'][0]['extra'] = 1
    assert _reason(json.dumps(obj).encode()) == 'slot keys'


# ---- #464（12-11 緊急插單）：追加第二個 Claude 訂閱 claude-company ----

def test_464_輪換表含company格且parse成功_company在policy_allow內():
    assert 'claude-company' in POLICY.subscriptions
    table = parse(RAW, POLICY)
    company = [s for slots in table.roles.values() for s in slots
               if s.subscription == 'claude-company']
    assert len(company) == 5   # impl 1、qa 1、rev 2（haiku、sonnet）、arch 1（sonnet）
    allow = POLICY.subscriptions['claude-company'].models_allow
    for slot in company:
        assert slot.agent == 'claude-code', slot
        assert any(fnmatch.fnmatchcase(slot.model, p) for p in allow), slot.model


def test_464_每條company格緊接在同鏈的personal格之後且其餘欄位相同():
    table = parse(RAW, POLICY)
    for role, slots in table.roles.items():
        company_idx = [i for i, s in enumerate(slots) if s.subscription == 'claude-company']
        personal_idx = [i for i, s in enumerate(slots) if s.subscription == 'claude-personal']
        assert len(company_idx) == len(personal_idx), role
        for i in company_idx:
            twin, prev = slots[i], slots[i - 1]
            assert prev.subscription == 'claude-personal', (role, i)
            assert (twin.agent, twin.model, twin.effort, twin.tier, twin.family) == (
                prev.agent, prev.model, prev.effort, prev.tier, prev.family), (role, i)


def test_464_company格不改動任何既有格的相對順序():
    # 拿掉 claude-company 格後，表回到 #464 前的內容（逐格相同）
    table = parse(RAW, POLICY)
    before = json.loads(RAW)['roles']
    for role, slots in table.roles.items():
        kept = [(s.agent, s.subscription, s.model) for s in slots
                if s.subscription != 'claude-company']
        old = [(x['agent'], x['subscription'], x['model']) for x in before[role]
               if x['subscription'] != 'claude-company']
        assert kept == old, role



def test_511_claude_code的sonnet格是5_6且effort明寫():
    """#511：Sonnet 5.6 預設 effort 是 medium（5.5 是 high），所以 effort 不能靠預設，要在表裡明寫。"""
    table = parse(RAW, POLICY)
    for role, effort in (('rev', 'medium'), ('arch', 'high')):
        slots = [s for s in table.roles[role] if s.agent == 'claude-code' and 'sonnet' in s.model]
        assert len(slots) == 2, role
        assert all(s.model == 'claude-sonnet-5-6' and s.effort == effort for s in slots), role
