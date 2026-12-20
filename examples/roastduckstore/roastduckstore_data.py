# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Deterministic synthetic data for the RoastDuckStore sales demo.

The dataset is deliberately small enough to load in a few seconds, but it has
realistic dimensions, dates, categories and a sales-to-returns relationship. It
does not contain real customer data and can be regenerated from the seed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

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


def add_load_metadata(
    table: pa.Table,
    *,
    load_id: str,
    load_seq: int = 1,
    loaded_at: datetime | None = None,
) -> pa.Table:
    """Add raw-staging provenance columns used by the dedup ETL."""
    loaded_at = loaded_at or datetime.now()
    count = table.num_rows
    return table.append_column(
        "_load_id", pa.array([load_id] * count, type=pa.string())
    ).append_column(
        "_load_seq",
        pa.array([load_seq] * count, type=pa.int64()),
    ).append_column(
        "_loaded_at",
        pa.array([loaded_at] * count, type=pa.timestamp("us")),
    ).append_column(
        "_row_no",
        pa.array(np.arange(1, count + 1), type=pa.int64()),
    )


def _np(table: pa.Table, name: str):
    return table[name].to_numpy(zero_copy_only=False)


def _unique_values(*arrays) -> list[str]:
    values = set()
    for array in arrays:
        values.update(str(value) for value in array if value is not None)
    return sorted(values)


def _value_map(values: list[str]) -> dict[str, int]:
    return {value: index for index, value in enumerate(values, start=1)}


def _map_strings(values, mapping: dict[str, int]) -> np.ndarray:
    return np.array(
        [mapping.get(str(value), 0) for value in values], dtype=np.int64
    )


def _dimension_table(
    sk_column: str,
    value_column: str,
    values: list[str],
) -> pa.Table:
    return pa.table(
        {
            sk_column: pa.array(
                np.arange(0, len(values) + 1), type=pa.int64()
            ),
            value_column: pa.array(
                ["unknown", *values], type=pa.string()
            ),
        }
    )


def build_kimball_tables(
    raw_tables: dict[tuple[str, str], pa.Table],
) -> dict[tuple[str, str], pa.Table]:
    """Build the Kimball dimensions and facts from the raw demo tables.

    Keys are stable for a given source: customer/product/date keys reproduce
    the natural IDs, while the other dimensions use dense surrogate keys.
    Unknown members use key 0.  This is a Type-1 dimension snapshot intended
    for the demo; a production model would version dimensions separately.
    """
    customers = raw_tables[("sales", "customers")]
    products = raw_tables[("sales", "products")]
    orders = raw_tables[("sales", "orders")]
    order_items = raw_tables[("sales", "order_items")]
    returns = raw_tables[("sales", "returns")]
    has_web = ("web", "page_events") in raw_tables
    page_events = raw_tables.get(("web", "page_events"))

    customer_ids = _np(customers, "customer_id").astype(np.int64)
    product_ids = _np(products, "product_id").astype(np.int64)
    order_ids = _np(orders, "order_id").astype(np.int64)
    order_customer_ids = _np(orders, "customer_id").astype(np.int64)

    customer_sk = np.arange(1, len(customer_ids) + 1, dtype=np.int64)
    product_sk = np.arange(1, len(product_ids) + 1, dtype=np.int64)
    customer_sk_by_id = np.zeros(int(customer_ids.max()) + 1, dtype=np.int64)
    product_sk_by_id = np.zeros(int(product_ids.max()) + 1, dtype=np.int64)
    customer_sk_by_id[customer_ids] = customer_sk
    product_sk_by_id[product_ids] = product_sk

    customer_countries = _np(customers, "country")
    event_countries = (
        _np(page_events, "country") if has_web else np.array([], dtype=object)
    )
    country_values = _unique_values(customer_countries, event_countries)
    country_map = _value_map(country_values)

    channel_values = _unique_values(_np(orders, "channel"))
    channel_map = _value_map(channel_values)
    reason_values = _unique_values(_np(returns, "reason"))
    reason_map = _value_map(reason_values)

    event_type_values = (
        _unique_values(_np(page_events, "event_type"))
        if has_web else []
    )
    device_values = (
        _unique_values(_np(page_events, "device")) if has_web else []
    )
    page_values = (
        _unique_values(_np(page_events, "page_path")) if has_web else []
    )
    referrer_values = (
        _unique_values(_np(page_events, "referrer")) if has_web else []
    )
    event_type_map = _value_map(event_type_values)
    device_map = _value_map(device_values)
    page_map = _value_map(page_values)
    referrer_map = _value_map(referrer_values)

    # --- date dimension -------------------------------------------------
    start = date(2024, 1, 1)
    end = date(2028, 1, 1)
    dates = [
        start + timedelta(days=offset)
        for offset in range((end - start).days)
    ]
    month_names = [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    dim_date = pa.table(
        {
            "date_key": pa.array(
                [int(item.strftime("%Y%m%d")) for item in dates],
                type=pa.int32(),
            ),
            "full_date": pa.array(dates, type=pa.date32()),
            "year": pa.array([item.year for item in dates], type=pa.int32()),
            "quarter": pa.array(
                [(item.month - 1) // 3 + 1 for item in dates],
                type=pa.int32(),
            ),
            "month": pa.array(
                [item.month for item in dates], type=pa.int32()
            ),
            "month_name": pa.array(
                [month_names[item.month - 1] for item in dates],
                type=pa.string(),
            ),
            "day_of_month": pa.array(
                [item.day for item in dates], type=pa.int32()
            ),
            "day_of_week": pa.array(
                [item.isoweekday() for item in dates], type=pa.int32()
            ),
            "is_weekend": pa.array(
                [item.isoweekday() >= 6 for item in dates],
                type=pa.bool_(),
            ),
        }
    )

    # --- dimensional dimensions ----------------------------------------
    dim_country = _dimension_table(
        "country_sk", "country", country_values
    )
    dim_channel = _dimension_table("channel_sk", "channel", channel_values)
    dim_return_reason = _dimension_table(
        "reason_sk", "reason", reason_values
    )
    dim_event_type = _dimension_table(
        "event_type_sk", "event_type", event_type_values
    )
    dim_device = _dimension_table("device_sk", "device", device_values)
    dim_page = _dimension_table("page_sk", "page_path", page_values)
    dim_referrer = _dimension_table(
        "referrer_sk", "referrer", referrer_values
    )

    dim_customer = pa.table(
        {
            "customer_sk": pa.array(
                np.concatenate(([0], customer_sk)), type=pa.int64()
            ),
            "customer_id": pa.array(
                np.concatenate(([0], customer_ids)), type=pa.int64()
            ),
            "email": pa.array(
                ["unknown@example.com", *_np(customers, "email")],
                type=pa.string(),
            ),
            "first_name": pa.array(
                ["Unknown", *_np(customers, "first_name")],
                type=pa.string(),
            ),
            "last_name": pa.array(
                ["Unknown", *_np(customers, "last_name")],
                type=pa.string(),
            ),
            "country_sk": pa.array(
                np.concatenate(
                    (
                        [0],
                        _map_strings(customer_countries, country_map),
                    )
                ),
                type=pa.int64(),
            ),
            "city": pa.array(
                ["Unknown", *_np(customers, "city")],
                type=pa.string(),
            ),
            "segment": pa.array(
                ["unknown", *_np(customers, "segment")],
                type=pa.string(),
            ),
            "signup_date": pa.array(
                [None, *customers["signup_date"].to_pylist()],
                type=pa.date32(),
            ),
            "is_active": pa.array(
                [False, *_np(customers, "is_active")],
                type=pa.bool_(),
            ),
        }
    )
    dim_product = pa.table(
        {
            "product_sk": pa.array(
                np.concatenate(([0], product_sk)), type=pa.int64()
            ),
            "product_id": pa.array(
                np.concatenate(([0], product_ids)), type=pa.int64()
            ),
            "sku": pa.array(
                ["UNKNOWN", *_np(products, "sku")], type=pa.string()
            ),
            "name": pa.array(
                ["Unknown", *_np(products, "name")], type=pa.string()
            ),
            "category": pa.array(
                ["unknown", *_np(products, "category")], type=pa.string()
            ),
            "subcategory": pa.array(
                ["unknown", *_np(products, "subcategory")], type=pa.string()
            ),
            "unit_price": pa.array(
                np.concatenate(([0.0], _np(products, "unit_price"))),
                type=pa.float64(),
            ),
            "unit_cost": pa.array(
                np.concatenate(([0.0], _np(products, "unit_cost"))),
                type=pa.float64(),
            ),
            "launched_at": pa.array(
                [None, *products["launched_at"].to_pylist()],
                type=pa.date32(),
            ),
            "is_active": pa.array(
                [False, *_np(products, "is_active")],
                type=pa.bool_(),
            ),
        }
    )

    # --- fact_sales -----------------------------------------------------
    item_order_ids = _np(order_items, "order_id").astype(np.int64)
    item_order_pos = np.searchsorted(order_ids, item_order_ids)
    item_status = _np(orders, "status")[item_order_pos]
    completed = item_status == "completed"
    item_order_ids = item_order_ids[completed]
    item_order_pos = item_order_pos[completed]
    item_product_ids = _np(order_items, "product_id").astype(np.int64)[completed]
    item_product_pos = np.searchsorted(product_ids, item_product_ids)
    quantities = _np(order_items, "quantity").astype(np.int32)[completed]
    unit_prices = _np(order_items, "unit_price").astype(np.float64)[completed]
    discounts = _np(order_items, "discount_pct").astype(np.float64)[completed]
    line_totals = _np(order_items, "line_total").astype(np.float64)[completed]
    product_cost = _np(products, "unit_cost").astype(np.float64)
    item_unit_cost = product_cost[item_product_pos]
    cost_amount = np.round(quantities * item_unit_cost, 2)
    margin = np.round(line_totals - cost_amount, 2)
    fact_sales = pa.table(
        {
            "order_id": pa.array(item_order_ids, type=pa.int64()),
            "line_no": pa.array(
                _np(order_items, "line_no").astype(np.int32)[completed],
                type=pa.int32(),
            ),
            "order_date": pa.array(
                _np(orders, "order_date")[item_order_pos],
                type=pa.date32(),
            ),
            "order_ts": pa.array(
                _np(orders, "order_ts")[item_order_pos],
                type=pa.timestamp("us"),
            ),
            "customer_sk": pa.array(
                customer_sk_by_id[
                    order_customer_ids[item_order_pos]
                ],
                type=pa.int64(),
            ),
            "product_sk": pa.array(
                product_sk_by_id[item_product_ids], type=pa.int64()
            ),
            "channel_sk": pa.array(
                _map_strings(
                    _np(orders, "channel")[item_order_pos], channel_map
                ),
                type=pa.int64(),
            ),
            "quantity": pa.array(quantities, type=pa.int32()),
            "unit_price": pa.array(unit_prices, type=pa.float64()),
            "discount_pct": pa.array(discounts, type=pa.float64()),
            "net_revenue": pa.array(line_totals, type=pa.float64()),
            "unit_cost": pa.array(item_unit_cost, type=pa.float64()),
            "cost_amount": pa.array(cost_amount, type=pa.float64()),
            "margin": pa.array(margin, type=pa.float64()),
        }
    )

    # --- fact_returns ---------------------------------------------------
    return_ids = _np(returns, "return_id").astype(np.int64)
    return_order_ids = _np(returns, "order_id").astype(np.int64)
    return_order_pos = np.searchsorted(order_ids, return_order_ids)
    return_product_ids = _np(returns, "product_id").astype(np.int64)
    fact_returns = pa.table(
        {
            "return_id": pa.array(return_ids, type=pa.int64()),
            "order_id": pa.array(return_order_ids, type=pa.int64()),
            "line_no": pa.array(
                _np(returns, "line_no").astype(np.int32), type=pa.int32()
            ),
            "return_date": pa.array(
                _np(returns, "return_date"), type=pa.date32()
            ),
            "customer_sk": pa.array(
                customer_sk_by_id[
                    order_customer_ids[return_order_pos]
                ],
                type=pa.int64(),
            ),
            "product_sk": pa.array(
                product_sk_by_id[return_product_ids], type=pa.int64()
            ),
            "reason_sk": pa.array(
                _map_strings(_np(returns, "reason"), reason_map),
                type=pa.int64(),
            ),
            "quantity": pa.array(
                _np(returns, "quantity").astype(np.int32), type=pa.int32()
            ),
            "refund_amount": pa.array(
                _np(returns, "refund_amount").astype(np.float64),
                type=pa.float64(),
            ),
        }
    )

    tables = {
        ("dwh", "dim_date"): dim_date,
        ("dwh", "dim_country"): dim_country,
        ("dwh", "dim_channel"): dim_channel,
        ("dwh", "dim_return_reason"): dim_return_reason,
        ("dwh", "dim_customer"): dim_customer,
        ("dwh", "dim_product"): dim_product,
        ("dwh", "fact_sales"): fact_sales,
        ("dwh", "fact_returns"): fact_returns,
    }

    if has_web:
        event_customer_ids = _np(page_events, "customer_id").astype(np.int64)
        event_product_ids = _np(page_events, "product_id").astype(np.int64)
        event_times = _np(page_events, "event_time")
        event_dates = _np(page_events, "event_date")
        tables.update(
            {
                ("dwh", "dim_event_type"): dim_event_type,
                ("dwh", "dim_device"): dim_device,
                ("dwh", "dim_page"): dim_page,
                ("dwh", "dim_referrer"): dim_referrer,
                ("dwh", "fact_page_events"): pa.table(
                    {
                        "event_id": pa.array(
                            _np(page_events, "event_id").astype(np.int64),
                            type=pa.int64(),
                        ),
                        "event_time": pa.array(
                            event_times, type=pa.timestamp("us")
                        ),
                        "event_date": pa.array(
                            event_dates, type=pa.date32()
                        ),
                        "session_id": pa.array(
                            _np(page_events, "session_id"),
                            type=pa.string(),
                        ),
                        "customer_sk": pa.array(
                            customer_sk_by_id[event_customer_ids],
                            type=pa.int64(),
                        ),
                        "product_sk": pa.array(
                            product_sk_by_id[event_product_ids],
                            type=pa.int64(),
                        ),
                        "event_type_sk": pa.array(
                            _map_strings(
                                _np(page_events, "event_type"),
                                event_type_map,
                            ),
                            type=pa.int64(),
                        ),
                        "device_sk": pa.array(
                            _map_strings(
                                _np(page_events, "device"), device_map
                            ),
                            type=pa.int64(),
                        ),
                        "page_sk": pa.array(
                            _map_strings(_np(page_events, "page_path"), page_map),
                            type=pa.int64(),
                        ),
                        "referrer_sk": pa.array(
                            _map_strings(
                                _np(page_events, "referrer"), referrer_map
                            ),
                            type=pa.int64(),
                        ),
                        "country_sk": pa.array(
                            _map_strings(
                                _np(page_events, "country"), country_map
                            ),
                            type=pa.int64(),
                        ),
                    }
                ),
            }
        )
    return tables
