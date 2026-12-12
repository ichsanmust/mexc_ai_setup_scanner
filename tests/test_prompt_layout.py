"""Guards for the prompts/ folder layout (per-strategy folders + ai_automation)."""

import json

from app.config import (
    AI_AUTOMATION_PROMPTS_DIR,
    PROMPTS_DIR,
    STRATEGY_META_FILENAME,
    STRATEGY_PROMPT_FILENAME,
    iter_strategy_prompt_dirs,
)


def test_every_strategy_folder_has_meta_and_prompt():
    folders = iter_strategy_prompt_dirs()
    assert len(folders) >= 7
    for folder in folders:
        meta = json.loads((folder / STRATEGY_META_FILENAME).read_text(encoding="utf-8"))
        assert str(meta["name"]).lower() == folder.name, folder.name
        assert (folder / STRATEGY_PROMPT_FILENAME).read_text(encoding="utf-8").strip(), folder.name


def test_ai_automation_prompts_live_in_their_own_folder():
    assert AI_AUTOMATION_PROMPTS_DIR == PROMPTS_DIR / "ai_automation"
    assert (AI_AUTOMATION_PROMPTS_DIR / "entry_approval.txt").exists()
    assert (AI_AUTOMATION_PROMPTS_DIR / "position_manager.txt").exists()


def test_no_loose_prompt_files_at_root():
    loose = [p.name for p in PROMPTS_DIR.iterdir() if p.is_file() and p.name != "README.md"]
    assert loose == []
