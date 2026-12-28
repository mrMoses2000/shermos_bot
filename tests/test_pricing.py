from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price


class LegacyCache(PricingCache):
    def product_row(self, params):
        return {**self._prices["base_sliding2_standard"], "amount": 180}

    def get_addon_price(self, addon_type):
        return 80.0 if addon_type == "handle" else 0.0

    def frame_percent(self, frame_color):
        return 0 if str(frame_color) in {"1", "3"} else 4

    def get_volume_discount(self):
        return 0.06, 8.0



def test_calculate_price_applies_modifiers_and_discount():
    price = calculate_price(
        shape="П-образная",
        height=2.5,
        width_a=2,
        width_b=2,
        width_c=1,
        glass_type="4",
        frame_color="5",
        rows=2,
        cols=3,
        add_handle=True,
        cache=LegacyCache(),
    )

    assert price["currency"] == "USD"
    assert price["details"]["area_sq_m"] == 12.5
    assert price["details"]["base_rate_per_sqm"] == 180.0
    assert price["details"]["frame_surcharge"] > 0
    assert price["details"]["volume_discount"] > 0
    assert price["total_price"] > 0
