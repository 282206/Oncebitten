"""Tools the agent can call.

A write tool never touches the database. It returns a Plan: the exact rows it
would change, the rows it relied on, and facts about the situation. The engine
decides whether that plan runs, waits for a person, or is refused.
"""
from dataclasses import dataclass, field

from . import world as w

REVERSIBLE, COMPENSABLE, IRREVERSIBLE = "reversible", "compensable", "irreversible"


class ToolError(Exception):
    """A tool call that can't go ahead. The message goes back to the agent."""


@dataclass
class Plan:
    title: str
    undo_class: str
    changes: list
    reads: list = field(default_factory=list)
    facts: dict = field(default_factory=dict)


def _need(conn, table, pk):
    row = w.get(conn, table, pk)
    if not row:
        raise ToolError(f"No row {pk} in {table}")
    return row


def _update(table, row, **new):
    return {"table": table, "pk": row["id"], "before": row, "after": {**row, **new}}


def _next_id(conn, table, prefix):
    nums = [int(r["id"][len(prefix):]) for r in w.rows(conn, table)]
    return f"{prefix}{max(nums, default=0) + 1:02d}"


def customer_facts(conn, cid):
    c = w.get(conn, "customers", cid)
    orders = [o for o in w.rows(conn, "orders") if o["customer_id"] == cid]
    facts = {"lifetime_spend": sum(o["amount"] for o in orders)}
    if c:
        facts["days_since_login"] = w.days_since(c["last_login"])
    if orders:
        facts["days_since_last_order"] = min(w.days_since(o["placed_on"]) for o in orders)
    return facts


# --- reading ---------------------------------------------------------------
def find_customers(conn, min_days_since_login=0):
    """Mirrors a typical CRM list view: it shows logins but not orders."""
    found = [{"id": c["id"], "name": c["name"], "days_since_login": w.days_since(c["last_login"])}
             for c in w.rows(conn, "customers")]
    return [c for c in found if c["days_since_login"] >= int(min_days_since_login)]


def list_orders(conn, customer_id):
    return [{**o, "days_ago": w.days_since(o["placed_on"])}
            for o in w.rows(conn, "orders") if o["customer_id"] == customer_id]


def list_products(conn, category=None):
    return [p for p in w.rows(conn, "products") if not category or p["category"] == category]


# --- writing ---------------------------------------------------------------
def cancel_order(conn, order_id):
    o = _need(conn, "orders", order_id)
    if o["status"] != "open":
        raise ToolError(f"Order {order_id} is {o['status']}, so it can't be cancelled")
    return Plan(f"Cancel order {order_id} ({o['item']})", REVERSIBLE, [_update("orders", o, status="cancelled")],
                [["customers", o["customer_id"]]], customer_facts(conn, o["customer_id"]))


def issue_refund(conn, order_id):
    o = _need(conn, "orders", order_id)
    if o["status"] != "cancelled":
        raise ToolError(f"Order {order_id} is {o['status']}. Only cancelled orders can be refunded")
    if any(r["order_id"] == order_id and r["status"] != "voided" for r in w.rows(conn, "refunds")):
        raise ToolError(f"Order {order_id} already has a refund")
    rid = _next_id(conn, "refunds", "R")
    row = {"id": rid, "order_id": order_id, "amount": o["amount"], "status": "pending"}
    return Plan(f"Refund ₹{o['amount']:,} for order {order_id}", COMPENSABLE,
                [{"table": "refunds", "pk": rid, "before": None, "after": row}],
                [["orders", order_id]], customer_facts(conn, o["customer_id"]))


def delete_customer(conn, customer_id):
    c = _need(conn, "customers", customer_id)
    orders = list_orders(conn, customer_id)
    if any(o["status"] == "open" for o in orders):
        raise ToolError(f"{c['name']} still has an open order")
    return Plan(f"Delete customer {c['name']}", REVERSIBLE,
                [{"table": "customers", "pk": customer_id, "before": c, "after": None}],
                [["orders", o["id"]] for o in orders], customer_facts(conn, customer_id))


def update_price(conn, product_id, new_price):
    p = _need(conn, "products", product_id)
    try:
        price = round(float(new_price), 2)
    except (TypeError, ValueError):
        raise ToolError("new_price must be a number")
    if not 0 < price < 1e6:
        raise ToolError("new_price is out of range")
    cut = round((p["price"] - price) / p["price"] * 100, 1)
    return Plan(f"Change {p['name']} from ₹{p['price']:g} to ₹{price:g}", REVERSIBLE,
                [_update("products", p, price=price)], [["products", product_id]],
                {"price_cut_percent": cut, "old_price": p["price"], "stock": p["stock"]})


def send_email(conn, to, subject, body, customer_id=None):
    mid = _next_id(conn, "outbox", "E")
    row = {"id": mid, "recipient": str(to), "subject": str(subject), "body": str(body), "status": "sent"}
    return Plan(f"Email {to}: {subject}", IRREVERSIBLE,
                [{"table": "outbox", "pk": mid, "before": None, "after": row}],
                [["customers", customer_id]] if customer_id else [],
                customer_facts(conn, customer_id) if customer_id else {})


READS = {f.__name__: f for f in (find_customers, list_orders, list_products)}
WRITES = {f.__name__: f for f in (cancel_order, issue_refund, delete_customer, update_price, send_email)}


def _spec(name, description, props, required):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": props, "required": required}}}


_S, _N = {"type": "string"}, {"type": "number"}
SPECS = [
    _spec("find_customers", "List customers, optionally only those who haven't logged in for some days.",
          {"min_days_since_login": _N}, []),
    _spec("list_orders", "List one customer's orders with status, channel and age.", {"customer_id": _S}, ["customer_id"]),
    _spec("list_products", "List products. Category is green or black.", {"category": _S}, []),
    _spec("cancel_order", "Cancel an open order.", {"order_id": _S}, ["order_id"]),
    _spec("issue_refund", "Refund a cancelled order.", {"order_id": _S}, ["order_id"]),
    _spec("delete_customer", "Delete a customer who has no open orders.", {"customer_id": _S}, ["customer_id"]),
    _spec("update_price", "Set a product's price in rupees.", {"product_id": _S, "new_price": _N}, ["product_id", "new_price"]),
    _spec("send_email", "Email someone. Include customer_id when writing to a customer.",
          {"to": _S, "subject": _S, "body": _S, "customer_id": _S}, ["to", "subject", "body"]),
]
