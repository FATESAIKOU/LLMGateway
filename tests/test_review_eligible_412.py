from pathlib import Path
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
    'ollama-cloud/deepseek-v4.1-flash',
    'ollama-cloud/deepseek-v4.1-flash-high',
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
    'ollama-cloud/deepseek-v4.1-flash',
    'ollama-cloud/deepseek-v4.1-flash-high',
    'openai/gpt-6.1-sol',
    'openai/gpt-6.1-terra',
})

ROOT =Path(__file__).resolve().parents[1]
POLICY = load_policy(str(ROOT / 'policy/default.json'))
RAW = (ROOT / 'policy/role-rotation.default.json').read_bytes()
PROVIDERS = {
    'antigravity-gemini': 'google',
    'antigravity-claude-oss': 'google',
    'claude-personal': 'anthropic',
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
    expected = {
        ('opencode-zen', 'deepseek-v4.1-flash-free', None),
        ('antigravity-gemini', 'gemini-4-neon-low', None),
    }
    assert ineligible == expected, (
        'PMO 要裁：加進 merge_rules 或從 rev 鏈移除；改了其中一邊請同步另一邊\n'
        f'實際不合格集合：{sorted(ineligible, key=str)}\n'
        f'預期例外集合：{sorted(expected, key=str)}\n'
        f'多出（實際有、預期沒有）：{sorted(ineligible - expected, key=str)}\n'
        f'缺少（預期有、實際沒有）：{sorted(expected - ineligible, key=str)}')


def test_review_eligible_models_are_unique_and_well_formed():
    assert len(REVIEW_ELIGIBLE_MODELS) == len(set(REVIEW_ELIGIBLE_MODELS))
    assert all(re.fullmatch(r'[^/\s]+/[^/\s]+', model)
               for model in REVIEW_ELIGIBLE_MODELS)


def test_review_eligible_models_match_snapshot():
    assert (frozenset(REVIEW_ELIGIBLE_MODELS) == EXPECTED_ELIGIBLE_SNAPSHOT
            and len(REVIEW_ELIGIBLE_MODELS) == 24), (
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
