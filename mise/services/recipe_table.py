"""Recipe table (the "Cooking for Engineers" layout): ingredients down the
left, each step a box to the right spanning the ingredients it combines.

Recipes store steps as prose, so which step combines what is worked out
once by Claude, checked against the recipe's own ingredient ids, and kept
in RecipeFlow (LLM at the edge, output becomes data). Layout is pure.

Flow shape (what Claude returns, what's stored):
    {"before": ["Preheat oven to 350°F"],
     "steps": [{"id": "s1", "action": "melt", "inputs": ["i12"]},
               {"id": "s2", "action": "mix", "inputs": ["s1", "i13"]}, ...]}
The last step is the finished dish.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass

import anthropic
from sqlmodel import Session, select

from mise.models import Ingredient, IngredientSection, RecipeFlow, Step, StepSection
from mise.services.measure import Measure

log = logging.getLogger("mise.recipe_table")

FLOW_VERSION = "2"  # bump to rebuild every stored flow

_SCHEMA = {
    "type": "object",
    "properties": {
        "before": {"type": "array", "items": {"type": "string"}},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "action": {"type": "string"},
                    "inputs": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "action", "inputs"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["before", "steps"],
    "additionalProperties": False,
}

_SYSTEM = """You turn a recipe into a tabular recipe (the Cooking for Engineers layout): a tree where ingredients are leaves and each step combines earlier things.

Return:
- before: things done up front that use no ingredient (e.g. "Preheat oven to 350°F (175°C)", "Butter and flour an 8x8-in pan"). Usually 0-2 items.
- steps: in cooking order. Each has an id ("s1", "s2", ...), a short action label, and inputs.
  - inputs are ingredient ids ("i…", exactly as given) and/or ids of EARLIER steps.
  - Use every ingredient exactly once, in the step where it first goes in. Garnishes and serve-with items go in the last step.
  - Use every step's result exactly once as an input of a later step, except the last step, which is the finished dish.
  - Separate preparations (a sauce, a marinade) are separate branches that join later.
  - Same pan carries over: if a step cooks in the fat, juices or browned bits an earlier step left in the pan (sauté onions in the beef drippings), that earlier step is an input — even when its food was set aside and comes back later. Say so in the action ("sauté in drippings 3-4 min"), and don't add a separate "return" step for it.
  - action: 1-5 words, lowercase, with any time or temperature that matters ("melt", "whisk", "simmer 20 min", "bake 350°F 30-40 min", "fold in"). Merge trivial consecutive actions on the same thing.
"""


@dataclass
class Leaf:
    ingredient: Ingredient


def ingredients(db: Session, recipe_id: int) -> list[Ingredient]:
    out: list[Ingredient] = []
    for s in db.exec(select(IngredientSection).where(IngredientSection.recipe_id == recipe_id)
                     .order_by(IngredientSection.order)).all():
        out += [i for i in db.exec(select(Ingredient).where(Ingredient.section_id == s.id)
                                   .order_by(Ingredient.order)).all() if i.display_name != "unknown"]
    return out


def _steps(db: Session, recipe_id: int) -> list[str]:
    out: list[str] = []
    for s in db.exec(select(StepSection).where(StepSection.recipe_id == recipe_id)
                     .order_by(StepSection.order)).all():
        out += [st.text for st in db.exec(select(Step).where(Step.section_id == s.id)
                                          .order_by(Step.order)).all()]
    return out


def ingredient_text(i: Ingredient) -> str:
    qty = "" if (i.optional and i.qty == 0) else Measure.of(i.qty, i.unit, i.display_name).text() + " "
    return f"{qty}{i.display_name}" + (f", {i.prep_note}" if i.prep_note else "")


def _hash(ings: list[Ingredient], steps: list[str]) -> str:
    raw = json.dumps([FLOW_VERSION, [(i.id, ingredient_text(i)) for i in ings], steps])
    return hashlib.sha256(raw.encode()).hexdigest()


def cached(db: Session, recipe_id: int) -> dict | None:
    """The stored flow if it still matches the recipe, else None."""
    row = db.get(RecipeFlow, recipe_id)
    if row is None:
        return None
    return row.flow if row.content_hash == _hash(ingredients(db, recipe_id), _steps(db, recipe_id)) else None


def validate(flow: dict, ingredient_ids: set[int]) -> dict:
    """Check the flow is a single tree over this recipe's ingredients.
    Unused ingredients and loose steps join the last step; anything that
    breaks the tree (unknown id, reuse, forward reference) raises."""
    steps = flow.get("steps") or []
    if not steps:
        raise ValueError("no steps")
    seen_steps: set[str] = set()
    used: set[str] = set()
    for st in steps:
        sid = st["id"]
        if sid in seen_steps or not sid.startswith("s"):
            raise ValueError(f"bad step id {sid!r}")
        for ref in st["inputs"]:
            if ref in used:
                raise ValueError(f"{ref} used twice")
            if ref.startswith("i"):
                if not ref[1:].isdigit() or int(ref[1:]) not in ingredient_ids:
                    raise ValueError(f"unknown ingredient {ref}")
            elif ref not in seen_steps:
                raise ValueError(f"{sid} uses {ref} before it exists")
            used.add(ref)
        if not st["inputs"]:
            raise ValueError(f"{sid} has no inputs")
        seen_steps.add(sid)
    last = steps[-1]
    last["inputs"] += [s["id"] for s in steps[:-1] if s["id"] not in used]
    last["inputs"] += [f"i{i}" for i in sorted(ingredient_ids) if f"i{i}" not in used]
    return {"before": [b for b in flow.get("before") or [] if b.strip()], "steps": steps}


def build(db: Session, recipe_id: int) -> dict:
    """Ask Claude for the flow, check it, store it. Raises ValueError."""
    ings, steps = ingredients(db, recipe_id), _steps(db, recipe_id)
    if not ings or not steps:
        raise ValueError("This recipe needs ingredients and steps for a table.")
    prompt = ("Ingredients:\n" + "\n".join(f"i{i.id}: {ingredient_text(i)}" for i in ings)
              + "\n\nSteps:\n" + "\n".join(f"{n}. {t}" for n, t in enumerate(steps, 1)))
    try:
        resp = anthropic.Anthropic().messages.create(
            model=os.environ.get("MISE_TABLE_MODEL", "claude-opus-5-5"),
            max_tokens=16000,
            system=_SYSTEM,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as e:
        log.warning("recipe_table: API call failed: %s", e)
        raise ValueError("Couldn't reach Claude to build the table. Try again.") from e
    if resp.stop_reason in ("refusal", "max_tokens"):
        raise ValueError("Claude couldn't build a table for this recipe.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        flow = validate(json.loads(text), {i.id for i in ings})
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
        log.warning("recipe_table: rejected flow for recipe %s: %s", recipe_id, e)
        raise ValueError("The table didn't come out right. Try again.") from e
    row = db.get(RecipeFlow, recipe_id) or RecipeFlow(recipe_id=recipe_id, content_hash="", flow={})
    row.content_hash, row.flow = _hash(ings, steps), flow
    db.add(row)
    db.flush()
    return flow


@dataclass
class Cell:
    row: int
    col: int
    rowspan: int
    colspan: int
    kind: str  # "ingredient" | "step" | "gap"
    text: str = ""
    ingredient: Ingredient | None = None


def layout(flow: dict, ingredients: list[Ingredient]) -> tuple[int, int, list[Cell]]:
    """(rows, step columns, cells). Rows are ingredients in tree order;
    column 0 holds the ingredient, a step sits in the column of its depth
    and spans its ingredients' rows; gaps fill skipped columns."""
    by_id = {f"i{i.id}": i for i in ingredients}
    steps = {s["id"]: s for s in flow["steps"]}
    height: dict[str, int] = {}

    def h(ref: str) -> int:
        if ref.startswith("i"):
            return 0
        if ref not in height:
            height[ref] = 1 + max(h(c) for c in steps[ref]["inputs"])
        return height[ref]

    # Draw the branch that's cooked first on top: a step's inputs go in
    # order of the earliest step inside them; plain ingredients after.
    index = {s["id"]: n for n, s in enumerate(flow["steps"])}
    first: dict[str, float] = {}

    def earliest(ref: str) -> float:
        if ref.startswith("i"):
            return float("inf")
        if ref not in first:
            first[ref] = min([index[ref]] + [earliest(c) for c in steps[ref]["inputs"]])
        return first[ref]

    cells: list[Cell] = []
    row = 0

    def place(ref: str) -> tuple[int, int]:  # (first row, row count)
        nonlocal row
        if ref.startswith("i"):
            cells.append(Cell(row, 0, 1, 1, "ingredient", ingredient=by_id[ref]))
            row += 1
            return row - 1, 1
        start, n = row, 0
        for c in sorted(steps[ref]["inputs"], key=earliest):
            c_start, c_n = place(c)
            gap = h(ref) - 1 - h(c)
            if gap > 0:
                cells.append(Cell(c_start, h(c) + 1, c_n, gap, "gap"))
            n += c_n
        cells.append(Cell(start, h(ref), n, 1, "step", text=steps[ref]["action"]))
        return start, n

    root = flow["steps"][-1]["id"]
    place(root)
    cells.sort(key=lambda c: (c.row, c.col))
    return row, h(root), cells
