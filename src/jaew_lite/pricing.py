"""DEMO credit amounts and styles.

These numbers are illustrative only. They are NOT production pricing and do not
represent any real product's price list, packs, or unit economics. See SPEC.md §3.
"""

from __future__ import annotations

from dataclasses import dataclass

DEMO_TRIAL_GRANT = 10  # demo: credits granted on a shop's first photo
DEMO_COST_AI_EDIT = 2  # demo: enhance the real photo (light, colour, clean-up)
DEMO_COST_NEW_IMAGE = 3  # demo: re-stage the real dish on a new background


@dataclass(frozen=True)
class Style:
    key: str
    label: str
    kind: str  # "edit" or "new"
    description: str

    @property
    def cost(self) -> int:
        return DEMO_COST_AI_EDIT if self.kind == "edit" else DEMO_COST_NEW_IMAGE


STYLES: dict[str, Style] = {
    s.key: s
    for s in (
        Style("bright", "Bright & clean", "edit", "Brighter light and cleaner colours on the real photo."),
        Style("wood", "Wooden table", "new", "The same dish on a warm wooden-table background."),
        Style("street", "Street-food stall", "new", "The same dish in a lively street-food stall setting."),
    )
}
