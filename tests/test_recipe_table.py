"""Recipe table: the flow check, the layout, and the page."""

from datetime import datetime

import pytest

from mise.models import Household, Ingredient, IngredientSection, Recipe, RecipeFlow, Step, StepSection
from mise.services import recipe_table

# The brownie card: melt butter; mix with sugar+vanilla+espresso; mix in
# eggs; fold in the dry four; bake. Before: pan, oven.
BROWNIE = {
    "before": ["Butter and flour an 8x8-in pan", "Preheat oven to 350°F"],
    "steps": [
        {"id": "s1", "action": "melt", "inputs": ["i1"]},
        {"id": "s2", "action": "mix", "inputs": ["s1", "i2", "i3", "i4"]},
        {"id": "s3", "action": "mix", "inputs": ["s2", "i5"]},
        {"id": "s4", "action": "fold in", "inputs": ["s3", "i6", "i7", "i8", "i9"]},
        {"id": "s5", "action": "bake 350°F 30-40 min", "inputs": ["s4"]},
    ],
}
NAMES = ["butter", "sugar", "vanilla", "espresso", "eggs", "flour", "cocoa", "baking soda", "salt"]


def _ings():
    return [Ingredient(id=n, section_id=1, order=n, raw_text=name, display_name=name, canonical_name=name,
                       qty=1, unit="ea", category="Pantry") for n, name in enumerate(NAMES, 1)]


def test_layout_matches_the_brownie_card():
    rows, cols, cells = recipe_table.layout(BROWNIE, _ings())
    assert rows == 9 and cols == 5
    steps = {c.text: c for c in cells if c.kind == "step"}
    assert (steps["melt"].row, steps["melt"].col, steps["melt"].rowspan) == (0, 1, 1)
    assert steps["fold in"].rowspan == 9 and steps["fold in"].col == 4
    assert steps["mix"].rowspan in (4, 5)
    assert steps["bake 350°F 30-40 min"].rowspan == 9 and steps["bake 350°F 30-40 min"].col == 5
    # Eggs skip column 2; flour..salt skip columns 1-3.
    gaps = sorted((c.row, c.col, c.rowspan, c.colspan) for c in cells if c.kind == "gap")
    assert [(1, 1, 1, 1), (2, 1, 1, 1), (3, 1, 1, 1)] == gaps[:3]  # sugar, vanilla, espresso
    assert (4, 1, 1, 2) in gaps  # eggs
    assert (5, 1, 1, 3) in gaps and (8, 1, 1, 3) in gaps  # flour … salt
    # Every grid slot is covered exactly once.
    covered = set()
    for c in cells:
        for r in range(c.row, c.row + c.rowspan):
            for k in range(c.col, c.col + c.colspan):
                assert (r, k) not in covered
                covered.add((r, k))
    assert len(covered) == rows * (cols + 1)


def test_validate_attaches_strays_and_rejects_broken_trees():
    flow = recipe_table.validate({"before": [], "steps": [
        {"id": "s1", "action": "mix", "inputs": ["i1"]},
        {"id": "s2", "action": "toast", "inputs": ["i2"]},
        {"id": "s3", "action": "serve", "inputs": ["s1"]}]}, {1, 2, 3})
    assert flow["steps"][-1]["inputs"] == ["s1", "s2", "i3"]
    for bad in (["i9"], ["s7"]):
        with pytest.raises(ValueError):
            recipe_table.validate({"before": [], "steps": [{"id": "s1", "action": "x", "inputs": bad}]}, {1})
    with pytest.raises(ValueError):
        recipe_table.validate({"before": [], "steps": [
            {"id": "s1", "action": "x", "inputs": ["i1"]}, {"id": "s2", "action": "y", "inputs": ["i1"]}]}, {1})


def _recipe(session):
    session.add(Household(id=1, name="T"))
    r = Recipe(household_id=1, name_original="Brownies", servings=9, reviewed_at=datetime.now())
    session.add(r); session.commit()
    sec = IngredientSection(recipe_id=r.id, order=1); session.add(sec); session.commit()
    for n, name in enumerate(NAMES[:2], 1):
        session.add(Ingredient(section_id=sec.id, order=n, raw_text=name, display_name=name,
                               canonical_name=name, qty=1, unit="cup", category="Pantry"))
    ss = StepSection(recipe_id=r.id, order=1); session.add(ss); session.commit()
    session.add(Step(section_id=ss.id, order=1, text="Mix the butter and sugar."))
    session.commit()
    return r


def test_page_builds_once_then_goes_stale_on_edit(client, session, monkeypatch):
    r = _recipe(session)
    ids = [i.id for i in recipe_table.ingredients(session, r.id)]
    assert f"/app/recipe/{r.id}/table" in client.get(f"/app/recipe/{r.id}").text
    assert "Working out the order" in client.get(f"/app/recipe/{r.id}/table").text

    calls = []
    def fake_build(db, rid):
        calls.append(rid)
        flow = {"before": [], "steps": [{"id": "s1", "action": "cream", "inputs": [f"i{i}" for i in ids]}]}
        db.add(RecipeFlow(recipe_id=rid, content_hash=recipe_table._hash(recipe_table.ingredients(db, rid),
                                                                          recipe_table._steps(db, rid)), flow=flow))
        return flow
    monkeypatch.setattr(recipe_table, "build", fake_build)
    assert client.post(f"/app/recipe/{r.id}/table").json() == {"ok": True}
    page = client.get(f"/app/recipe/{r.id}/table").text
    assert "rt-step" in page and "cream" in page and "rowspan='2'" in page

    step = session.query(Step).first(); step.text = "Beat the butter and sugar."; session.add(step); session.commit()
    assert "Working out the order" in client.get(f"/app/recipe/{r.id}/table").text


def test_branch_cooked_first_sits_on_top():
    # Braise: the beef is browned (s1) before the aromatics (s2), and joins
    # them later listed second — it should still be drawn above them.
    flow = {"before": [], "steps": [
        {"id": "s1", "action": "brown", "inputs": ["i3"]},
        {"id": "s2", "action": "sauté", "inputs": ["i1", "i2"]},
        {"id": "s3", "action": "braise", "inputs": ["s2", "s1"]},
    ]}
    ings = _ings()[:3]
    _, _, cells = recipe_table.layout(flow, ings)
    order = [c.ingredient.display_name for c in sorted(cells, key=lambda c: c.row) if c.kind == "ingredient"]
    assert order == ["vanilla", "butter", "sugar"]
