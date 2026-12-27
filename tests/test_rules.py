import os
os.environ["DB_PATH"] = ":memory:"
import pytest
from app import core

def user(**p): return core.user_for(core.create_user({"city": "bengaluru", **p}))
def find(uid, ok=True):
    return next(d for d in core.DISHES.values()
                if core.RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
                and core.RESTAURANTS[d["restaurant_id"]]["is_open"]
                and (core.blocked(d, core.profile(uid)) is None) == ok)

def test_unsafe_dish_blocked():
    u = user(diet="veg", allergens=["peanut"])
    with pytest.raises(core.Rule): core.add_to_cart(u, find(u, ok=False)["id"])

def test_confirmation_single_use_and_isolated():
    u, other = user(), user()
    core.add_to_cart(u, find(u)["id"])
    cid = core.preview(u)["confirmation_id"]
    with pytest.raises(core.Rule): core.place_order(other, cid)
    order = core.place_order(u, cid)
    with pytest.raises(core.Rule): core.place_order(u, cid)
    with pytest.raises(core.Rule): core.track(other, order["order_id"])

def test_changed_cart_budget_and_high_value():
    u = user()
    d = find(u)["id"]
    core.add_to_cart(u, d)
    cid = core.preview(u)["confirmation_id"]
    core.add_to_cart(u, d, 19)
    with pytest.raises(core.Rule): core.place_order(u, cid)
    with pytest.raises(core.Rule): core.preview(u, max_total=300)
    cid = core.preview(u)["confirmation_id"]
    with pytest.raises(core.Rule): core.place_order(u, cid)
    assert core.place_order(u, cid, True)["status"] == "PLACED"
