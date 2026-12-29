from pathlib import Path
import json
import re

from lgwd.policy import load_policy
from lgwd.roletable import RoleSlot, parse

# 來源：MyPMO merge_rules.json review_eligible_models，PMO 12-05。
# 以 MyPMO 為準，兩邊同步改時開單給 PMO。
# 注意（待 PMO 確認，本檔不改行為）：目前規則允許「基底 id 合格即任何 effort 皆可」，
# 例如 ollama `max` 靠 `ollama-cloud/deepseek-v4.1-flash` 放行；若 PMO 要求 effort 嚴格比對，需另案。
REVIEW_ELIGIBLE_MODELS = (
    'agy/claude-sonnet-5-5',
    'agy/claude-sonnet-5-5-high',
    'agy/claude-sonnet-5-5-low',
    'agy/claude-sonnet-5-5-medium',
    'agy/gemini-4-hydrogen-low',
    'agy/gemini-4-hydrogen-medium',
    'agy/gemini-4-neon-low',
    # MyPMO 白名單已含 helium 各檔（MyPMO PR #813，2026-12-20 合併）；hydrogen-low／medium 過渡期仍合格
    'agy/gemini-helium-low',
    'agy/gemini-helium-medium',
    'anthropic/claude-haiku-5-5',
    'anthropic/claude-haiku-5-5-high',
    'anthropic/claude-haiku-5-5-medium',
    'anthropic/claude-sonnet-5-5',
    'anthropic/claude-sonnet-5-5-high',
    'anthropic/claude-sonnet-5-5-low',
    'anthropic/claude-sonnet-5-5-medium',
    'claude/haiku',
    'claude/sonnet',
    'codex/gpt-6.1-sol',
    'codex/gpt-6.1-terra',
    'google/gemini-4-hydrogen',
    'google/gemini-4-hydrogen-low',
    'google/gemini-4-hydrogen-medium',
    # MyPMO 白名單已含 helium 各檔（MyPMO PR #813，2026-12-20 合併）；hydrogen-low／medium 過渡期仍合格
    'google/gemini-helium',
    'google/gemini-helium-low',
    'google/gemini-helium-medium',
    # #522：1214 格（rev 鏈 Ollama 格）加入；舊的無日期 1017 行保留、舊審查行仍可驗。
    # MyPMO pmo/merge_rules.json 的 review_eligible_models 已同步加這兩個 :1214 id（MyPMO#920）。
    'ollama-cloud/deepseek-v4.1-flash',
    'ollama-cloud/deepseek-v4.1-flash-high',
    'ollama-cloud/deepseek-v4.1-flash:1214',
    'ollama-cloud/deepseek-v4.1-flash:1214-high',
    'openai/gpt-6.1-sol',
    'openai/gpt-6.1-terra',
)
# 名單快照：改名單時必須同步改這裡（與 MyPMO merge_rules.json 同步）。
EXPECTED_ELIGIBLE_SNAPSHOT = frozenset({
    'agy/claude-sonnet-5-5',
    'agy/claude-sonnet-5-5-high',
    'agy/claude-sonnet-5-5-low',
    'agy/claude-sonnet-5-5-medium',
    'agy/gemini-4-hydrogen-low',
    'agy/gemini-4-hydrogen-medium',
    'agy/gemini-4-neon-low',
    # MyPMO 白名單已含 helium 各檔（MyPMO PR #813，2026-12-20 合併）；hydrogen-low／medium 過渡期仍合格
    'agy/gemini-helium-low',
    'agy/gemini-helium-medium',
    'anthropic/claude-haiku-5-5',
    'anthropic/claude-haiku-5-5-high',
    'anthropic/claude-haiku-5-5-medium',
    'anthropic/claude-sonnet-5-5',
    'anthropic/claude-sonnet-5-5-high',
    'anthropic/claude-sonnet-5-5-low',
    'anthropic/claude-sonnet-5-5-medium',
    'claude/haiku',
    'claude/sonnet',
    'codex/gpt-6.1-sol',
    'codex/gpt-6.1-terra',
    'google/gemini-4-hydrogen',
    'google/gemini-4-hydrogen-low',
    'google/gemini-4-hydrogen-medium',
    # MyPMO 白名單已含 helium 各檔（MyPMO PR #813，2026-12-20 合併）；hydrogen-low／medium 過渡期仍合格
    'google/gemini-helium',
    'google/gemini-helium-low',
    'google/gemini-helium-medium',
    # #522：1214 格（rev 鏈 Ollama 格）加入；舊的無日期 1017 行保留、舊審查行仍可驗。
    # MyPMO pmo/merge_rules.json 的 review_eligible_models 已同步加這兩個 :1214 id（MyPMO#920）。
    'ollama-cloud/deepseek-v4.1-flash',
    'ollama-cloud/deepseek-v4.1-flash-high',
    'ollama-cloud/deepseek-v4.1-flash:1214',
    'ollama-cloud/deepseek-v4.1-flash:1214-high',
    'openai/gpt-6.1-sol',
    'openai/gpt-6.1-terra',
})

# 已知例外分兩類（PMO 12-05 裁定，#414）。兩類合起來才是 rev 鏈裡「不在名單內」的全部格。
# 永久例外：merge_check 對私有 repo 拒絕免費模型審查，這是規矩；PMO 裁定不加進 merge_rules。
# 除非該規矩改變，否則不要把它加進 REVIEW_ELIGIBLE_MODELS 或快照。
PERMANENT_EXCEPTIONS = frozenset({
    ('opencode-zen', 'deepseek-v4.1-flash-free', 'high'),
})
# 暫時例外：#511 把 claude-code 的 Sonnet 格換成 5.6，等 MyPMO#832 把 5.6 加進 merge_rules 的名單。
# 補進後連同名單常數與快照一起拿掉；有「待 MyPMO 補進名單」的格再放這裡。
TEMPORARY_EXCEPTIONS = frozenset({
    ('claude-personal', 'claude-sonnet-5-6', 'medium'),
    ('claude-company', 'claude-sonnet-5-6', 'medium'),
})

ROOT =Path(__file__).resolve().parents[1]
POLICY = load_policy(str(ROOT / 'policy/default.json'))
RAW = (ROOT / 'policy/role-rotation.default.json').read_bytes()
PROVIDERS = {
    'antigravity-gemini': 'google',
    'antigravity-claude-oss': 'google',
    'claude-personal': 'anthropic',
    'claude-company': 'anthropic',  # #464：同 provider、同模型名，合格與否跟 personal 一樣
    'chatgpt-personal': 'openai',
    'ollama-cloud': 'ollama-cloud',
    'opencode-zen': 'opencode',
    'opencode-go': 'opencode',
    'openrouter': 'openrouter',
}


def candidate_ids(slot):
    prefixes = (slot.agent, PROVIDERS[slot.subscription])
    suffixes = ('',) if slot.effort is None else ('', '-' + slot.effort)
    return {f'{prefix}/{slot.model}{suffix}'
            for prefix in prefixes for suffix in suffixes}


def eligible(slot):
    return bool(candidate_ids(slot) & set(REVIEW_ELIGIBLE_MODELS))


def test_rev_ineligible_slots_are_known_exceptions():
    slots = parse(RAW, POLICY).roles['rev']
    ineligible = {(slot.subscription, slot.model, slot.effort)
                  for slot in slots if not eligible(slot)}
    expected = PERMANENT_EXCEPTIONS | TEMPORARY_EXCEPTIONS
    assert ineligible == expected, (
        'rev 鏈的不合格集合與已知例外不同（兩類處理方式不同，請對照下列）：\n'
        '  永久例外（PERMANENT_EXCEPTIONS）：merge_check 對私有 repo 拒絕免費模型審查，'
        'PMO 裁定不加進 merge_rules；不要加進名單，除非該規矩改變。\n'
        '  暫時例外（TEMPORARY_EXCEPTIONS）：等 MyPMO 補進 merge_rules 名單（目前是 #832）後，'
        '從這裡與名單常數、快照一起拿掉（PMO 會通知）。\n'
        f'實際不合格集合：{sorted(ineligible, key=str)}\n'
        f'預期例外集合：{sorted(expected, key=str)}\n'
        f'多出（實際有、預期沒有）：{sorted(ineligible - expected, key=str)}\n'
        f'缺少（預期有、實際沒有）：{sorted(expected - ineligible, key=str)}')


def test_known_exception_sets_are_disjoint_and_well_formed():
    assert not (PERMANENT_EXCEPTIONS & TEMPORARY_EXCEPTIONS), (
        '永久與暫時例外不可重疊；同一格只能屬於其中一類')
    for subscription, model, effort in PERMANENT_EXCEPTIONS | TEMPORARY_EXCEPTIONS:
        assert subscription in PROVIDERS, f'未知訂閱：{subscription}'
        assert model and '/' not in model and not model.isspace(), f'模型名格式錯：{model}'
        assert effort is None or effort in {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}, (
            f'推理強度格式錯：{effort}')
    # 永久例外的模型不能在名單內（名單是「合格」清單，放進去就等於改了規矩）。
    for subscription, model, effort in PERMANENT_EXCEPTIONS:
        assert not any(m.endswith('/' + model) for m in REVIEW_ELIGIBLE_MODELS), (
            f'永久例外 {subscription}/{model} 不應出現在 REVIEW_ELIGIBLE_MODELS；'
            '除非 merge_rules 的規矩改變，否則請移除')


def test_review_eligible_models_are_unique_and_well_formed():
    assert len(REVIEW_ELIGIBLE_MODELS) == len(set(REVIEW_ELIGIBLE_MODELS))
    assert all(re.fullmatch(r'[^/\s]+/[^/\s]+', model)
               for model in REVIEW_ELIGIBLE_MODELS)


def test_review_eligible_models_match_snapshot():
    assert (frozenset(REVIEW_ELIGIBLE_MODELS) == EXPECTED_ELIGIBLE_SNAPSHOT
            and len(REVIEW_ELIGIBLE_MODELS) == 32), (
        '名單與 MyPMO merge_rules.json 的 review_eligible_models 不同步？'
        '請對照 PMO 的現值並同步兩邊（改了名單也要改快照；開單給 PMO）')


def test_unknown_model_is_ineligible():
    slot = RoleSlot(agent='codex', subscription='chatgpt-personal',
                    model='not-a-review-model', effort='high', tier='low',
                    family='openai')
    assert candidate_ids(slot) == {
        'codex/not-a-review-model', 'openai/not-a-review-model',
        'codex/not-a-review-model-high', 'openai/not-a-review-model-high',
    }
    assert not eligible(slot)


def test_claude_slots_family_is_model_line_423():
    """#423：family 是模型線（對齊 MyPMO）；claude 格的 family 由 model 名稱決定，不再是 anthropic。"""
    expected = {'haiku': 'claude-haiku', 'sonnet': 'claude-sonnet', 'opus': 'claude-opus'}
    seen = set()
    for role, slots in json.loads(RAW).get('roles', {}).items():
        for slot in slots:
            line = next((v for k, v in expected.items() if k in slot['model']), None)
            if 'claude' in slot['model']:
                assert line is not None, (role, slot['model'])
                assert slot['family'] == line, (role, slot['model'], slot['family'])
                seen.add(line)
            else:
                assert not slot['family'].startswith('claude-'), (role, slot['model'], slot['family'])
    assert seen == {'claude-haiku', 'claude-sonnet'}  # 目前表只用 haiku／sonnet 兩條線（opus 格已不在表內）


def test_rev_has_a_claude_candidate_after_excluding_author_line_423():
    """#423：rev 鏈有 claude-sonnet（agy）與 claude-haiku（claude-code）兩條 Claude 線，
    作者是其中一條時，排除該線後仍有另一條 Claude 候選（對只准 Claude 的專案有意義）。"""
    slots = parse(RAW, POLICY).roles['rev']
    for author_line, other in (('claude-haiku', 'claude-sonnet'), ('claude-sonnet', 'claude-haiku')):
        left = [s for s in slots if s.family != author_line and s.family.startswith('claude-')]
        assert left and all(s.family == other for s in left), author_line
