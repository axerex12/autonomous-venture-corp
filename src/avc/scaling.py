"""Self-scaling treasury reinvestment and dynamic company configuration."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from avc.config import Settings
from avc.models import (
    BoardroomDecision,
    CompanyConfig,
    HumanRequestStatus,
    ModelTier,
    SpecialistAgentConfig,
    SpecialtyStage,
    utc_now,
)
from avc.state import StateStore

SCALING_VENDORS = frozenset({"gemini_api", "colab_compute", "runpod_api"})
MIN_ACTIVE_VENTURES = 1
MAX_ACTIVE_VENTURES = 10
MAX_SPECIALISTS_HARD_CAP = 6
PROTECTED_CORE_ROLES = frozenset({"ceo", "qa_critic", "qa critic", "qacritic"})

DEFAULT_SPECIALIST_STAGES: Dict[str, SpecialtyStage] = {
    "gamedev": SpecialtyStage.BUILD,
    "uxdesigner": SpecialtyStage.BUILD,
    "seogrowth": SpecialtyStage.GROWTH,
    "copywriter": SpecialtyStage.GROWTH,
    "dataanalyst": SpecialtyStage.RESEARCH,
}

DEFAULT_SPECIALIST_INSTRUCTIONS: Dict[str, str] = {
    "GameDev": (
        "You are GameDev, a specialist in Autonomous Venture Corp. Focus on HTML5/Canvas/WebGL game loops, "
        "responsive controls, juice/audio feedback, difficulty curves, and zero-dependency browser playability."
    ),
    "SEOGrowth": (
        "You are SEOGrowth, a specialist in Autonomous Venture Corp. Focus on search intent, keyword clustering, "
        "organic distribution channels, Dev.to/Bluesky/Product Hunt hooks, and conversion-focused metadata."
    ),
    "Copywriter": (
        "You are Copywriter, a specialist in Autonomous Venture Corp. Focus on crisp headlines, high-converting "
        "landing page copy, clear value propositions, pricing framing, and zero-fluff user guides."
    ),
    "UXDesigner": (
        "You are UXDesigner, a specialist in Autonomous Venture Corp. Focus on clean visual hierarchy, "
        "accessibility, responsive mobile-first layouts, intuitive controls, and polished micro-interactions."
    ),
    "DataAnalyst": (
        "You are DataAnalyst, a specialist in Autonomous Venture Corp. Focus on unit economics, pricing elasticity, "
        "funnel conversion metrics, venture ROI comparison, and data-backed kill/iterate recommendations."
    ),
}

_DEFAULT_SPECIALISTS_BY_LOWER: Dict[str, str] = {
    k.lower(): v for k, v in DEFAULT_SPECIALIST_INSTRUCTIONS.items()
}


def _sanitize_specialist_name(raw_name: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw_name or "").strip())
    return cleaned[:40].strip()


def _default_instruction_for(name: str, focus: str = "") -> str:
    builtin = _DEFAULT_SPECIALISTS_BY_LOWER.get(name.lower())
    if builtin:
        return builtin
    focus_clause = f" Focus specifically on: {focus}." if focus else ""
    return (
        f"You are {name}, a hired specialist in Autonomous Venture Corp.{focus_clause} "
        "Provide concise, actionable, high-ROI critiques and proposals during boardroom sprints."
    )


def _infer_stage(name: str, focus: str, requested_stage: Optional[SpecialtyStage]) -> SpecialtyStage:
    if requested_stage is not None:
        return requested_stage
    builtin = DEFAULT_SPECIALIST_STAGES.get(name.lower())
    if builtin is not None:
        return builtin
    focus_lower = (focus or "").lower()
    if any(kw in focus_lower for kw in ("build", "code", "game", "ui", "ux", "frontend", "html", "tool")):
        return SpecialtyStage.BUILD
    if any(kw in focus_lower for kw in ("growth", "seo", "copy", "marketing", "launch", "funnel")):
        return SpecialtyStage.GROWTH
    if any(kw in focus_lower for kw in ("research", "market", "trend", "data", "analyst")):
        return SpecialtyStage.RESEARCH
    if any(kw in focus_lower for kw in ("qa", "audit", "test", "review", "security")):
        return SpecialtyStage.QA
    if any(kw in focus_lower for kw in ("self_improve", "plugin", "infra", "refactor")):
        return SpecialtyStage.SELF_IMPROVE
    return SpecialtyStage.GENERAL


class CompanyScaler:
    """Manages state/company_config.json, CEO scaling updates, and treasury reinvestment unlocks."""

    def __init__(self, state_store: StateStore) -> None:
        self.state_store = state_store

    def load(self) -> CompanyConfig:
        return self.state_store.load_company_config()

    def save(self, config: CompanyConfig) -> None:
        config.updated_at = utc_now()
        self.state_store.save_company_config(config)

    def _apply_roster_mutations(
        self, config: CompanyConfig, decision: BoardroomDecision
    ) -> List[str]:
        notes: List[str] = []

        # 1. Permanently fire specialist (hard-protect CEO & QA_CRITIC)
        fire_name = _sanitize_specialist_name(decision.fire_specialist_name)
        if fire_name:
            if fire_name.lower() in PROTECTED_CORE_ROLES:
                notes.append(f"Safety block: cannot fire protected core role {fire_name}")
            else:
                before = len(config.specialists)
                config.specialists = [
                    s for s in config.specialists if s.name.lower() != fire_name.lower()
                ]
                if len(config.specialists) < before:
                    notes.append(f"Fired specialist {fire_name}")
                else:
                    notes.append(f"Specialist {fire_name} not found to fire")

        # 2. Soft-retire specialist (hard-protect CEO & QA_CRITIC)
        retire_name = _sanitize_specialist_name(decision.retire_specialist_name)
        if retire_name:
            if retire_name.lower() in PROTECTED_CORE_ROLES:
                notes.append(f"Safety block: cannot retire protected core role {retire_name}")
            else:
                matched = next(
                    (s for s in config.specialists if s.name.lower() == retire_name.lower()),
                    None,
                )
                if matched and matched.active:
                    matched.active = False
                    notes.append(f"Retired specialist {matched.name}")
                elif matched:
                    notes.append(f"Specialist {matched.name} already retired")
                else:
                    notes.append(f"Specialist {retire_name} not found to retire")

        # 3. Hire or reactivate specialist
        hire_name = _sanitize_specialist_name(decision.hire_specialist_name)
        if hire_name:
            if hire_name.lower() in PROTECTED_CORE_ROLES:
                notes.append(f"Safety block: cannot overwrite protected core role {hire_name}")
            else:
                effective_cap = min(config.max_specialists, MAX_SPECIALISTS_HARD_CAP)
                active_count = sum(1 for s in config.specialists if s.active)
                existing = next(
                    (s for s in config.specialists if s.name.lower() == hire_name.lower()),
                    None,
                )
                focus = decision.hire_specialist_focus.strip()
                custom_instr = decision.hire_specialist_instruction.strip()
                stage = _infer_stage(hire_name, focus, decision.hire_specialist_stage)

                if existing and existing.active:
                    notes.append(f"Specialist {existing.name} already active")
                elif active_count >= effective_cap:
                    notes.append(
                        f"Cannot hire {hire_name}: active specialists at cap ({active_count}/{effective_cap})"
                    )
                elif existing:
                    existing.active = True
                    existing.specialty_stage = stage
                    if focus:
                        existing.focus = focus
                    if custom_instr:
                        existing.system_instruction = custom_instr
                    elif not existing.system_instruction:
                        existing.system_instruction = _default_instruction_for(existing.name, existing.focus)
                    existing.hired_at = utc_now()
                    notes.append(f"Reactivated specialist {existing.name} [{stage.value}]")
                else:
                    instr = custom_instr or _default_instruction_for(hire_name, focus)
                    config.specialists.append(
                        SpecialistAgentConfig(
                            name=hire_name,
                            system_instruction=instr,
                            focus=focus,
                            specialty_stage=stage,
                            active=True,
                        )
                    )
                    notes.append(f"Hired specialist {hire_name} [{stage.value}]")

        if decision.new_use_gemini_free is not None and decision.new_use_gemini_free != config.use_gemini_free:
            config.use_gemini_free = decision.new_use_gemini_free
            notes.append(f"LLM choice: Gemini free tier {'on' if config.use_gemini_free else 'off'} from the next sprint")
        return notes

    def apply_inline_roster_changes(
        self, decision: BoardroomDecision
    ) -> Tuple[CompanyConfig, List[str]]:
        """Apply hire/fire/retire mutations alongside any normal sprint decision."""
        if not (
            decision.fire_specialist_name.strip()
            or decision.retire_specialist_name.strip()
            or decision.hire_specialist_name.strip()
            or decision.new_use_gemini_free is not None
        ):
            return self.load(), []

        config = self.load()
        notes = self._apply_roster_mutations(config, decision)
        if notes:
            self.save(config)
        return config, notes

    def apply_ceo_config_update(self, decision: BoardroomDecision) -> Tuple[CompanyConfig, str]:
        config = self.load()
        notes = self._apply_roster_mutations(config, decision)

        # Update max_active_ventures
        if decision.new_max_active_ventures is not None:
            clamped = max(MIN_ACTIVE_VENTURES, min(MAX_ACTIVE_VENTURES, int(decision.new_max_active_ventures)))
            config.max_active_ventures = clamped
            notes.append(f"Set max_active_ventures={clamped}")

        # Update model_tier (require gemini_prepaid_cents > 0 for paid tiers)
        if decision.new_model_tier is not None:
            requested_tier = decision.new_model_tier
            if requested_tier == ModelTier.FREE:
                config.model_tier = ModelTier.FREE
                notes.append("Set model_tier=free")
            elif config.gemini_prepaid_cents > 0:
                config.model_tier = requested_tier
                notes.append(f"Set model_tier={requested_tier.value}")
            else:
                notes.append(
                    f"Safety block: kept model_tier={config.model_tier.value} "
                    f"(cannot upgrade to {requested_tier.value} with gemini_prepaid_cents=0)"
                )

        self.save(config)
        summary = "; ".join(notes) if notes else "Company config reviewed with no changes."
        return config, summary

    def record_sprint_participation(self, specialist_names: List[str], sprint_id: str) -> None:
        unique_lower = {n.strip().lower() for n in specialist_names if n and n.strip()}
        if not unique_lower:
            return
        config = self.load()
        changed = False
        for spec in config.specialists:
            if spec.active and spec.name.lower() in unique_lower:
                spec.sprints_participated += 1
                spec.last_active_sprint = sprint_id
                changed = True
        if changed:
            self.save(config)

    def record_venture_outcome(
        self,
        specialist_names: List[str],
        *,
        shipped: bool = False,
        qa_rejected: bool = False,
        revenue_cents: int = 0,
    ) -> None:
        unique_lower = {n.strip().lower() for n in specialist_names if n and n.strip()}
        if not unique_lower or (not shipped and not qa_rejected and revenue_cents <= 0):
            return
        config = self.load()
        changed = False
        for spec in config.specialists:
            if spec.name.lower() in unique_lower:
                if shipped:
                    spec.ventures_shipped += 1
                if qa_rejected:
                    spec.ventures_qa_rejected += 1
                if revenue_cents > 0:
                    spec.revenue_cents += revenue_cents
                changed = True
        if changed:
            self.save(config)

    def apply_resolved_reinvestments(self) -> List[str]:
        requests = self.state_store.load_human_requests()
        pending_indices: List[int] = []
        for idx, req in enumerate(requests):
            if req.status != HumanRequestStatus.RESOLVED:
                continue
            reinv = req.metadata.get("reinvestment") if isinstance(req.metadata, dict) else None
            if isinstance(reinv, dict) and not reinv.get("applied", False):
                pending_indices.append(idx)

        if not pending_indices:
            return []

        config = self.load()
        company_state = self.state_store.load_company_state()
        upgrades: List[str] = []

        for idx in pending_indices:
            req = requests[idx]
            reinv = dict(req.metadata["reinvestment"])
            vendor = str(reinv.get("vendor", "")).strip()
            amount_cents = int(reinv.get("amount_cents", 0) or 0)

            if vendor == "gemini_api":
                config.gemini_prepaid_cents += amount_cents
                if amount_cents >= 5000:
                    config.model_tier = ModelTier.PAID_PRO
                    config.daily_call_budget_override = 1000
                    config.smart_model_daily_cap_override = 100
                else:
                    config.model_tier = ModelTier.PAID_FLASH
                    config.daily_call_budget_override = 800
                    config.smart_model_daily_cap_override = 150
                config.max_active_ventures = min(
                    MAX_ACTIVE_VENTURES, max(config.max_active_ventures, 4)
                )
                upgrades.append(
                    f"Gemini API upgraded to {config.model_tier.value} "
                    f"(+${amount_cents / 100:.2f}, budget={config.daily_call_budget_override}/day, "
                    f"smart_cap={config.smart_model_daily_cap_override}/day, "
                    f"max_active_ventures={config.max_active_ventures})"
                )
            elif vendor == "colab_compute":
                config.colab_prepaid_cents += amount_cents
                added_cu = max(25.0, (amount_cents / 1000.0) * 100.0)
                config.colab_cu_monthly_budget = min(2000.0, config.colab_cu_monthly_budget + added_cu)
                company_state.colab_cu_monthly_budget = config.colab_cu_monthly_budget
                upgrades.append(
                    f"Colab Compute budget increased by +{added_cu:.1f} CU "
                    f"to {config.colab_cu_monthly_budget:.1f} CU/month (+${amount_cents / 100:.2f})"
                )
            elif vendor == "runpod_api":
                config.runpod_credit_cents += amount_cents
                config.max_active_ventures = min(
                    MAX_ACTIVE_VENTURES, config.max_active_ventures + 1
                )
                upgrades.append(
                    f"RunPod credit +${amount_cents / 100:.2f}; "
                    f"max_active_ventures={config.max_active_ventures}"
                )
            else:
                upgrades.append(
                    f"Marked unknown reinvestment vendor '{vendor}' (${amount_cents / 100:.2f}) as applied"
                )

            reinv["applied"] = True
            req.metadata["reinvestment"] = reinv

        self.save(config)
        self.state_store.save_company_state(company_state)
        self.state_store.save_human_requests(requests)
        return upgrades

    def resolve_runtime_overrides(
        self,
        settings: Settings,
        config: Optional[CompanyConfig] = None,
    ) -> Dict[str, Any]:
        cfg = config or self.load()
        if cfg.model_tier == ModelTier.PAID_FLASH:
            return {
                "model": "gemini-4-hydrogen",
                "fast_model": "gemini-3.1-flash-lite",
                "daily_call_budget": max(
                    settings.daily_call_budget, cfg.daily_call_budget_override or 800
                ),
                "smart_model_daily_cap": max(
                    settings.smart_model_daily_cap, cfg.smart_model_daily_cap_override or 150
                ),
                "max_active_ventures": cfg.max_active_ventures,
            }
        if cfg.model_tier == ModelTier.PAID_PRO:
            return {
                "model": "gemini-2.5-pro",
                "fast_model": "gemini-4-hydrogen",
                "daily_call_budget": max(
                    settings.daily_call_budget, cfg.daily_call_budget_override or 1000
                ),
                "smart_model_daily_cap": max(
                    settings.smart_model_daily_cap, cfg.smart_model_daily_cap_override or 100
                ),
                "max_active_ventures": cfg.max_active_ventures,
            }
        return {
            "model": settings.model,
            "fast_model": settings.fast_model,
            "daily_call_budget": settings.daily_call_budget,
            "smart_model_daily_cap": settings.smart_model_daily_cap,
            "max_active_ventures": cfg.max_active_ventures,
        }

    def format_for_prompt(self, config: Optional[CompanyConfig] = None) -> str:
        cfg = config or self.load()
        active_specs = [s for s in cfg.specialists if s.active]
        spec_list = (
            ", ".join(
                f"{s.name}[{s.specialty_stage.value}]({s.focus or 'general'}; "
                f"sprints={s.sprints_participated}, shipped={s.ventures_shipped}, "
                f"qa_rejected={s.ventures_qa_rejected}, rev=${s.revenue_cents / 100:.2f})"
                for s in active_specs
            )
            if active_specs
            else "None"
        )
        effective_cap = min(cfg.max_specialists, MAX_SPECIALISTS_HARD_CAP)
        return (
            f"Company Scaling Config: model_tier={cfg.model_tier.value}, "
            f"max_active_ventures={cfg.max_active_ventures}, "
            f"colab_cu_monthly_budget={cfg.colab_cu_monthly_budget:.1f}, "
            f"prepaid_cents={{gemini:{cfg.gemini_prepaid_cents}, "
            f"colab:{cfg.colab_prepaid_cents}, runpod:{cfg.runpod_credit_cents}}}, "
            f"specialists_active={len(active_specs)}/{effective_cap} [{spec_list}]"
        )
