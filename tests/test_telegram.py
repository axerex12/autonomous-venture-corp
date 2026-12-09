from pathlib import Path

from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager


def test_telegram_commands_and_authorization(tmp_path: Path) -> None:
    store = StateStore(state_dir=tmp_path / "state", docs_dir=tmp_path / "docs")
    treasury = TreasuryManager(store, allowed_vendors=["gemini_api"])
    tg = TelegramController(bot_token="", chat_id="12345", state_store=store, treasury=treasury)

    # Unauthorized chat_id should be ignored, authorized /pause should pause
    handled = tg.process_updates(
        updates=[
            {"update_id": 10, "message": {"chat": {"id": "99999"}, "text": "/pause"}},
            {"update_id": 11, "message": {"chat": {"id": "12345"}, "text": "/pause"}},
            {"update_id": 12, "message": {"chat": {"id": "12345"}, "text": "/status"}},
        ]
    )
    assert handled == ["/pause", "/status"]
    company = store.load_company_state()
    assert company.paused is True
    assert company.telegram_update_offset == 13

    handled_resume = tg.process_updates(
        updates=[{"update_id": 13, "message": {"chat": {"id": "12345"}, "text": "/resume"}}]
    )
    assert handled_resume == ["/resume"]
    company = store.load_company_state()
    assert company.paused is False
    assert company.telegram_update_offset == 14
