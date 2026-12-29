"""#522：Ollama Cloud 的 DeepSeek 預設改為 deepseek-v4.1-flash:1214（effort 全 high）。

只讀 repo 內的預設檔，不用假資料。Zen 的 deepseek-v4.1-flash-free 不在此範圍。
"""
import fnmatch
import json
from pathlib import Path

from lgwd.policy import load_policy
from lgwd.roletable import parse

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(str(ROOT / 'policy/default.json'))
RAW = (ROOT / 'policy/role-rotation.default.json').read_bytes()
DEEPSEEK_1214 = 'deepseek-v4.1-flash:1214'


def test_522_預設輪換表ollama_cloud的deepseek格全是1214且effort為high():
    table = parse(RAW, POLICY)
    cells = [(role, slot) for role, slots in table.roles.items() for slot in slots
             if slot.subscription == 'ollama-cloud' and slot.model.startswith('deepseek-v4.1-flash')]
    assert sorted(role for role, _ in cells) == ['arch', 'impl', 'qa', 'rev'], cells
    for role, slot in cells:
        assert slot.model == DEEPSEEK_1214, (role, slot.model)
        assert slot.effort == 'high', (role, slot.effort)


def test_522_預設輪換表的無日期deepseek不在鏈上():
    roles = json.loads(RAW)['roles']
    for role, slots in roles.items():
        for slot in slots:
            if slot['subscription'] == 'ollama-cloud':
                assert slot['model'] != 'deepseek-v4.1-flash', (role, slot)
                assert slot['model'] != 'deepseek-v4.1-flash:1017', (role, slot)


def test_522_出廠政策ollama_cloud預設為1214且allow涵蓋它():
    sub = POLICY.subscriptions['ollama-cloud']
    assert sub.models_default == DEEPSEEK_1214
    assert any(fnmatch.fnmatchcase(DEEPSEEK_1214, pat) for pat in sub.models_allow), sub.models_allow
