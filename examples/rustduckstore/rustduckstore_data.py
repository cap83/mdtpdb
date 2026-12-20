# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Deterministic synthetic data for the RustDuckStore sales demo.

The dataset is deliberately small enough to load in a few seconds, but it has
realistic dimensions, dates, categories and a sales-to-returns relationship. It
does not contain real customer data and can be regenerated from the seed.
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa

BASE_COUNTS = {
    "customers": 3_000,
    "products": 400,
    "orders": 30_000,
    "events": 200_000,
}

FIRST_NAMES = [
    "Alex", "Avery", "Blake", "Casey", "Dana", "Drew", "Elliot", "Emery",
    "Finley", "Harper", "Jamie", "Jordan", "Kai", "Kendall", "Logan", "Morgan",
    "Parker", "Quinn", "Riley", "Sage", "Taylor", "Tristan", "Val", "Wren",
]
LAST_NAMES = [
    "Adams", "Baker", "Carter", "Diaz", "Evans", "Foster", "Garcia", "Hayes",
    "Irwin", "Jones", "Kim", "Lopez", "Miller", "Nelson", "Owen", "Patel",
    "Quinn", "Rivera", "Smith", "Turner", "Valdez", "Walker", "Young", "Zhang",
]
COUNTRY_CITIES = [
    ("US", ["New York", "Los Angeles", "Chicago", "Austin"]),
    ("DE", ["Berlin", "Munich", "Hamburg"]),
    ("FR", ["Paris", "Lyon", "Marseille"]),
    ("GB", ["London", "Manchester", "Bristol"]),
    ("CA", ["Toronto", "Vancouver", "Montreal"]),
    ("AU", ["Sydney", "Melbourne", "Brisbane"]),
    ("NL", ["Amsterdam", "Rotterdam"]),
    ("SE", ["Stockholm", "Gothenburg"]),
    ("PL", ["Warsaw", "Krakow"]),
    ("ES", ["Madrid", "Barcelona"]),
]
PRODUCT_BRANDS = [
    "Northstar", "Harbor", "Kite", "Lumen", "Field", "Ridge",
    "Pico", "Juniper", "Mosaic", "Atlas",
]
CATEGORY_SUBCATEGORIES = [
    ("Electronics", ["Headphones", "Smart Home", "Accessories", "Chargers"]),
    ("Home & Kitchen", ["Cookware", "Decor", "Storage", "Lighting"]),
    ("Sports", ["Fitness", "Outdoor", "Cycling", "Team Sports"]),
    ("Fashion", ["Footwear", "Outerwear", "Accessories", "Basics"]),
    ("Books", ["Fiction", "Technical", "Children", "Reference"]),
]
CATEGORY_PRICE_RANGES = {
    "Electronics": (25.0, 900.0),
    "Home & Kitchen": (12.0, 350.0),
    "Sports": (15.0, 500.0),
    "Fashion": (18.0, 220.0),
    "Books": (6.0, 70.0),
}
COUNTRIES = [country for country, _ in COUNTRY_CITIES]
PAYMENT_CHANNELS = ["web", "mobile_app", "marketplace"]
ORDER_STATUSES = ["completed", "cancelled", "pending", "refunded"]
RETURN_REASONS = [
    "changed_mind", "damaged", "late_delivery", "not_as_described", "wrong_size",
]
DEVICES = ["desktop", "mobile", "tablet"]
REFERRERS = ["google", "direct", "newsletter", "social", "ads"]
EVENT_TYPES = [
    "page_view", "search", "product_view", "add_to_cart",
    "checkout_start", "purchase",
]
EVENT_TYPE_WEIGHTS = [0.55, 0.14, 0.15, 0.08, 0.05, 0.03]
PAGE_PATHS = [
    "/", "/search", "/category", "/product", "/cart", "/checkout", "/account",
    "/help", "/blog",
]


def _date_array(rng: np.random.Generator, start: np.datetime64, days: int,
                count: int) -> np.ndarray:
    return start + rng.integers(0, days, count).astype("timedelta64[D]")


def _pick(rng: np.random.Generator, values, count: int):
    return rng.choice(values, size=count, replace=True)


def _pick_weighted(rng: np.random.Generator, values, weights, count: int):
    return rng.choice(values, size=count, replace=True, p=weights)


def _str_array(values) -> pa.Array:
    return pa.array(np.asarray(values, dtype=object), type=pa.string())


def build_tables(
    *,
    scale: float = 1.0,
    seed: int = 2025,
    with_web_events: bool = False,
) -> dict[tuple[str, str], pa.Table]:
    """Build all Arrow tables for the demo database."""
    if scale <= 0:
        raise ValueError("scale must be positive")

    def base_count(name: str) -> int:
        return max(1, int(round(BASE_COUNTS[name] * scale)))

    rng = np.random.default_rng(seed)
    n_customers = base_count("customers")
    n_products = base_count("products")
    n_orders = base_count("orders")

    # --- customers -----------------------------------------------------
    first_names = _pick(rng, FIRST_NAMES, n_customers)
    last_names = _pick(rng, LAST_NAMES, n_customers)
    country_idx = rng.integers(0, len(COUNTRY_CITIES), n_customers)
    customer_countries = np.array(
        [COUNTRY_CITIES[i][0] for i in country_idx], dtype=object
    )
    cities = np.array(
        [
            COUNTRY_CITIES[i][1][
                int(rng.integers(0, len(COUNTRY_CITIES[i][1])))
            ]
            for i in country_idx
        ],
        dtype=object,
    )
    emails = np.array(
        [
            f"{first_names[i].lower()}.{last_names[i].lower()}.{i + 1}@example.com"
            for i in range(n_customers)
        ],
        dtype=object,
    )
    segments = _pick_weighted(
        rng, ["consumer", "small_business", "enterprise"],
        [0.80, 0.15, 0.05], n_customers,
    )
    signup_dates = _date_array(
        rng, np.datetime64("2023-01-01"), 730, n_customers
    )
    customer_active = rng.random(n_customers) < 0.95

    customers = pa.table({
        "customer_id": pa.array(np.arange(1, n_customers + 1), type=pa.int64()),
        "email": _str_array(emails),
        "first_name": _str_array(first_names),
        "last_name": _str_array(last_names),
        "country": _str_array(customer_countries),
        "city": _str_array(cities),
        "segment": _str_array(segments),
        "signup_date": pa.array(signup_dates, type=pa.date32()),
        "is_active": pa.array(customer_active, type=pa.bool_()),
    })

    # --- products ------------------------------------------------------
    category_idx = rng.integers(0, len(CATEGORY_SUBCATEGORIES), n_products)
    categories = np.array(
        [CATEGORY_SUBCATEGORIES[i][0] for i in category_idx], dtype=object
    )
    subcategories = np.array(
        [
            CATEGORY_SUBCATEGORIES[i][1][
                int(rng.integers(0, len(CATEGORY_SUBCATEGORIES[i][1])))
            ]
            for i in category_idx
        ],
        dtype=object,
    )
    brands = _pick(rng, PRODUCT_BRANDS, n_products)
    product_names = np.array(
        [
            f"{brands[i]} {subcategories[i]} {i + 1:03d}"
            for i in range(n_products)
        ],
        dtype=object,
    )
    unit_prices = np.empty(n_products, dtype=np.float64)
    for i, category in enumerate(categories):
        low, high = CATEGORY_PRICE_RANGES[category]
        unit_prices[i] = round(float(rng.uniform(low, high)), 2)
    unit_costs = np.round(unit_prices * rng.uniform(0.45, 0.72, n_products), 2)
    launched_at = _date_array(
        rng, np.datetime64("2022-01-01"), 1_095, n_products
    )
    product_active = rng.random(n_products) < 0.92

    products = pa.table({
        "product_id": pa.array(np.arange(1, n_products + 1), type=pa.int64()),
        "sku": _str_array(
            np.array([f"RDS-{i + 1:05d}" for i in range(n_products)], dtype=object)
        ),
        "name": _str_array(product_names),
        "category": _str_array(categories),
        "subcategory": _str_array(subcategories),
        "unit_price": pa.array(unit_prices, type=pa.float64()),
        "unit_cost": pa.array(unit_costs, type=pa.float64()),
        "launched_at": pa.array(launched_at, type=pa.date32()),
        "is_active": pa.array(product_active, type=pa.bool_()),
    })

    # --- orders --------------------------------------------------------
    order_customer_ids = rng.integers(1, n_customers + 1, n_orders)
    order_dates = _date_array(
        rng, np.datetime64("2025-01-01"), 365, n_orders
    )
    order_times = (
        order_dates.astype("datetime64[s]")
        + rng.integers(0, 86_400, n_orders).astype("timedelta64[s]")
    )
    order_statuses = _pick_weighted(
        rng, ORDER_STATUSES, [0.86, 0.08, 0.04, 0.02], n_orders
    )
    channels = _pick_weighted(rng, PAYMENT_CHANNELS, [0.55, 0.30, 0.15], n_orders)
    shipping_countries = customer_countries[order_customer_ids - 1]
    currencies = np.full(n_orders, "USD", dtype=object)

    orders = pa.table({
        "order_id": pa.array(np.arange(1, n_orders + 1), type=pa.int64()),
        "customer_id": pa.array(order_customer_ids, type=pa.int64()),
        "order_date": pa.array(order_dates, type=pa.date32()),
        "order_ts": pa.array(order_times, type=pa.timestamp("us")),
        "status": _str_array(order_statuses),
        "channel": _str_array(channels),
        "shipping_country": _str_array(shipping_countries),
        "currency": _str_array(currencies),
    })

    # --- order items ---------------------------------------------------
    items_per_order = rng.integers(1, 6, n_orders)
    order_ids = np.repeat(np.arange(1, n_orders + 1), items_per_order)
    line_numbers = np.concatenate(
        [np.arange(1, count + 1) for count in items_per_order]
    )
    item_product_ids = rng.integers(1, n_products + 1, len(order_ids))
    quantities = rng.integers(1, 5, len(order_ids))
    item_unit_prices = unit_prices[item_product_ids - 1]
    discounts = _pick_weighted(
        rng, [0.0, 0.05, 0.10, 0.15, 0.20], [0.60, 0.15, 0.12, 0.08, 0.05],
        len(order_ids),
    )
    line_totals = np.round(
        quantities * item_unit_prices * (1.0 - discounts), 2
    )

    order_items = pa.table({
        "order_id": pa.array(order_ids, type=pa.int64()),
        "line_no": pa.array(line_numbers, type=pa.int32()),
        "product_id": pa.array(item_product_ids, type=pa.int64()),
        "quantity": pa.array(quantities, type=pa.int32()),
        "unit_price": pa.array(item_unit_prices, type=pa.float64()),
        "discount_pct": pa.array(discounts, type=pa.float64()),
        "line_total": pa.array(line_totals, type=pa.float64()),
    })

    # --- returns -------------------------------------------------------
    completed_mask = order_statuses[order_ids - 1] == "completed"
    candidates = np.flatnonzero(completed_mask)
    n_returns = (
        min(len(candidates), max(1, int(round(len(candidates) * 0.04))))
        if len(candidates)
        else 0
    )
    selected = (
        rng.choice(candidates, size=n_returns, replace=False)
        if n_returns
        else np.array([], dtype=np.int64)
    )
    return_order_ids = order_ids[selected]
    return_line_numbers = line_numbers[selected]
    return_product_ids = item_product_ids[selected]
    return_dates = (
        order_dates[return_order_ids - 1]
        + rng.integers(1, 31, len(selected)).astype("timedelta64[D]")
    )
    return_reasons = _pick_weighted(
        rng, RETURN_REASONS, [0.35, 0.15, 0.15, 0.20, 0.15], len(selected)
    )
    return_quantities = np.ones(len(selected), dtype=np.int32)
    refund_amounts = line_totals[selected]

    returns = pa.table({
        "return_id": pa.array(
            np.arange(1, len(selected) + 1), type=pa.int64()
        ),
        "order_id": pa.array(return_order_ids, type=pa.int64()),
        "line_no": pa.array(return_line_numbers, type=pa.int32()),
        "product_id": pa.array(return_product_ids, type=pa.int64()),
        "return_date": pa.array(return_dates, type=pa.date32()),
        "reason": _str_array(return_reasons),
        "quantity": pa.array(return_quantities, type=pa.int32()),
        "refund_amount": pa.array(refund_amounts, type=pa.float64()),
    })

    tables = {
        ("sales", "customers"): customers,
        ("sales", "products"): products,
        ("sales", "orders"): orders,
        ("sales", "order_items"): order_items,
        ("sales", "returns"): returns,
    }

    # --- optional web events ------------------------------------------
    if with_web_events:
        n_events = base_count("events")
        n_sessions = max(1, n_events // 6)
        session_numbers = np.arange(1, n_sessions + 1)
        session_ids = np.array(
            [f"s{value:08x}" for value in session_numbers], dtype=object
        )
        event_session_idx = rng.integers(0, n_sessions, n_events)

        # Session attributes stay stable for all events in a session, so
        # funnel/session queries behave like real site navigation rather than
        # independent random rows.
        session_customers = rng.integers(1, n_customers + 1, n_sessions)
        anonymous = rng.random(n_sessions) < 0.35
        session_customers[anonymous] = 0
        event_customers = session_customers[event_session_idx]
        session_devices = _pick_weighted(
            rng, DEVICES, [0.45, 0.45, 0.10], n_sessions
        )
        session_countries = _pick_weighted(
            rng, COUNTRIES,
            [0.30, 0.14, 0.12, 0.12, 0.09, 0.07, 0.05, 0.04, 0.04, 0.03],
            n_sessions,
        )
        session_referrers = _pick_weighted(
            rng, REFERRERS, [0.38, 0.22, 0.16, 0.14, 0.10], n_sessions
        )
        session_start_seconds = rng.integers(
            0, 365 * 86_400 - 7_200, n_sessions
        )
        session_start = (
            np.datetime64("2025-01-01").astype("datetime64[s]")
            + session_start_seconds.astype("timedelta64[s]")
        )
        event_times = (
            session_start[event_session_idx]
            + rng.integers(0, 7_200, n_events).astype("timedelta64[s]")
        )
        event_dates = event_times.astype("datetime64[D]")
        event_types = _pick_weighted(
            rng, EVENT_TYPES, EVENT_TYPE_WEIGHTS, n_events
        )

        event_pages = _pick(rng, PAGE_PATHS, n_events)
        event_pages[event_types == "search"] = "/search"
        event_pages[event_types == "product_view"] = "/product"
        event_pages[event_types == "add_to_cart"] = "/cart"
        event_pages[event_types == "checkout_start"] = "/checkout"
        event_pages[event_types == "purchase"] = "/checkout"
        product_event_mask = np.isin(
            event_types, ["product_view", "add_to_cart", "purchase"]
        )
        event_product_ids = np.zeros(n_events, dtype=np.int64)
        event_product_ids[product_event_mask] = rng.integers(
            1, n_products + 1, int(product_event_mask.sum())
        )

        tables[("web", "page_events")] = pa.table({
            "event_id": pa.array(np.arange(1, n_events + 1), type=pa.int64()),
            "event_time": pa.array(event_times, type=pa.timestamp("us")),
            "event_date": pa.array(event_dates, type=pa.date32()),
            "customer_id": pa.array(event_customers, type=pa.int64()),
            "session_id": _str_array(session_ids[event_session_idx]),
            "event_type": _str_array(event_types),
            "page_path": _str_array(event_pages),
            "product_id": pa.array(event_product_ids, type=pa.int64()),
            "device": _str_array(session_devices[event_session_idx]),
            "country": _str_array(session_countries[event_session_idx]),
            "referrer": _str_array(session_referrers[event_session_idx]),
        })

    return tables
