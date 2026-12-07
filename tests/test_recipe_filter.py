"""Every recipe list (Library, plan-week sheet, add/swap picker) uses the one
shared search + category chips from _recipe_filter()."""

from datetime import datetime

from mise.models import Household, Recipe


def _seed(session):
    session.add(Household(id=1, name="Test"))
    session.add(Recipe(name_english="Pie", name_original="Pie", servings=4, household_id=1,
                       tags=["Favourites", "Dessert"], reviewed_at=datetime.now()))
    session.add(Recipe(name_english="Stew", name_original="Stew", servings=4, household_id=1,
                       tags=["Instant Pot"], reviewed_at=datetime.now()))
    session.commit()


def test_every_recipe_list_gets_the_same_chips(client, session):
    _seed(session)
    for url, list_id in [("/app/", "lib-list"), ("/app/plan", "swap-list"), ("/app/plan/session", "sh-list")]:
        page = client.get(url).text
        assert f"data-rf='{list_id}'" in page, url
        for tag in ("Favourites", "Dessert", "Instant Pot"):
            assert f"data-tag='{tag}'" in page, (url, tag)
        assert "data-tags='Favourites|Dessert'" in page, url


def test_library_tag_link_starts_on_that_chip(client, session):
    _seed(session)
    page = client.get("/app/?tag=Dessert").text
    assert "data-tag='Dessert' aria-pressed='true'" in page
    # Rows are all sent; the browser hides the ones outside the chip.
    assert "Stew" in page


def test_time_chips_and_row_minutes(client, session):
    _seed(session)
    pie = session.query(Recipe).filter_by(name_english="Pie").one()
    pie.total_minutes = 25
    session.add(pie); session.commit()
    page = client.get("/app/plan").text
    for m in (30, 45, 60):
        assert f"data-max='{m}'" in page
    assert "data-min='25'" in page


def test_shop_has_show_filter(client, session):
    _seed(session)
    client.post("/app/extras", json={"name": "Lentils", "qty": "1", "category": "Pantry"})
    page = client.get("/app/shop").text
    for v in ("all", "todo", "got"):
        assert f'data-show="{v}"' in page


def test_gap_banner_goes_to_vote_and_add_picker_shows_votes(client, session):
    from datetime import date, timedelta

    from mise.models import RecipeVote
    _seed(session)
    stew = session.query(Recipe).filter_by(name_english="Stew").one()
    monday = date.today() - timedelta(days=date.today().weekday())
    session.add(RecipeVote(week=monday, device="a", recipe_id=stew.id))
    session.add(RecipeVote(week=monday, device="b", recipe_id=stew.id))
    session.commit()
    page = client.get(f"/app/plan?start={monday.isoformat()}").text
    assert "gap-link').href = '" in page and "/app/plan/session';" in page
    # Most-voted recipe leads the add picker, with its tally.
    swap = page[page.index("id='swap-list'") if "id='swap-list'" in page else page.index('id="swap-list"'):]
    assert swap.index("Stew") < swap.index("Pie")
    assert "●● 2" in swap
