"""policy.py: authority levels and the apply/hold/reject decision.

Proposal 2026-11-16-ledger-and-briefs §4.5 and §4.11.

level(source) is computed only from source.type and source.from_kind.
decide(op, item, orders, ctx) applies the policy table in §4.5. It never
writes anything; it returns (decision, info) where info carries the
(possibly adjusted) operation, a reason, and for a hold the standing-order
template a "yes, always" answer would write.
"""
from __future__ import annotations

import copy
import re

APPLY = "apply"
HOLD = "hold"
REJECT = "reject"

_EMAIL_LEVELS = {
    "module_staff": 2,
    "university_office": 4,
}

_TYPE_LEVELS = {
    "manual": 1,
    "canvas": 3,
    "calendar": 4,
    "timetable": 5,
    "migration": 5,
    "notes": 6,
    "scout": 7,
}

ORDER_KINDS = ("cancel_classes_on_holidays", "accept_pattern", "skip_matching", "trust_sender")
TIME_KEYS = ("date", "start", "end", "venue")


def level(source: dict | None) -> int:
    """Authority level of a source (lower number wins). Any 'level' in the
    input is ignored."""
    source = source or {}
    stype = source.get("type")
    if stype == "email":
        return _EMAIL_LEVELS.get(source.get("from_kind"), 7)
    return _TYPE_LEVELS.get(stype, 7)


def effective_level(source: dict | None, orders: list | None) -> tuple[int, dict | None]:
    """level(), lowered by a trust_sender standing order (as_level 2-4 only)."""
    lvl = level(source)
    source = source or {}
    for o in orders or []:
        if o.get("kind") != "trust_sender" or source.get("type") != "email":
            continue
        p = o.get("params") or {}
        al = p.get("as_level")
        if (p.get("from_name") and p.get("from_name") == source.get("from_name")
                and isinstance(al, int) and 2 <= al <= 4 and al < lvl):
            return al, o
    return lvl, None


def _names_match(names, item: dict) -> bool:
    if not isinstance(names, dict):
        return False
    return (names.get("module") == item.get("module")
            and str(names.get("date")) == item.get("date")
            and str(names.get("session_type") or "").strip().lower() != ""
            and str(names.get("session_type")).strip().lower() in (item.get("title") or "").lower())


def _later(item: dict, fields: dict) -> bool:
    """True when the update moves the item's date/time strictly later."""
    old = (item.get("date") or "", item.get("start") or "", item.get("end") or "")
    new = (fields.get("date", item.get("date")) or "", fields.get("start", item.get("start")) or "",
           fields.get("end", item.get("end")) or "")
    return bool(old[0]) and bool(new[0]) and new > old


def _same_source(a: dict | None, b: dict | None) -> bool:
    a, b = a or {}, b or {}
    return (a.get("type"), a.get("from_name")) == (b.get("type"), b.get("from_name"))


def _sender_template(src: dict, as_level: int) -> dict | None:
    if src.get("type") == "email" and src.get("from_name") and 2 <= as_level <= 4:
        return {"kind": "trust_sender", "params": {"from_name": src["from_name"], "as_level": as_level}}
    return None


def _table(op: dict, item: dict | None, lvl: int, ctx: dict):
    """The §4.5 table. Returns (decision, reason, template)."""
    t = op.get("type")
    f = op.get("fields") or {}
    src = op.get("source") or {}
    holidays = ctx.get("holidays") or {}

    if t == "create":
        kind = f.get("kind")
        if kind in ("event", "deadline"):
            if lvl == 7:
                f["obligation"] = "optional"
            return APPLY, f"create {kind}", None
        if kind == "expected":
            p = f.get("pattern") or {}
            return HOLD, "first proposal of a new pattern", {
                "kind": "accept_pattern", "params": {"module": p.get("module"), "prefix": p.get("prefix")}}
        if lvl <= 4:
            return APPLY, f"create {kind} at level {lvl}", None
        return HOLD, f"create {kind} at level {lvl} needs the user", _sender_template(src, 4)

    item = item or {}
    il = ctx.get("item_level") or (item.get("source") or {}).get("level") or 5
    if t == "update" and f and all(item.get(k) == v for k, v in f.items()):
        # amended 5 Dec 2026 (Phase 3 replay): restating current values is a no-op
        return REJECT, "no change", None
    if lvl == 7 and item.get("obligation") == "required" and t in ("update", "set_status"):
        # amended 5 Dec 2026: covers changes to the item, not add_fact
        return REJECT, "a level-7 source cannot change a required item", None

    if t == "update":
        keys = set(f) - {"unknowns"}
        tkeys = keys & set(TIME_KEYS)
        if tkeys and tkeys <= {"start", "end", "venue"} and all(item.get(k) in (None, "") for k in tkeys):
            if lvl <= il:
                return APPLY, "adds a missing time or venue", None
            return HOLD, f"adds a missing time or venue from a weaker source (level {lvl} vs {il})", \
                _sender_template(src, il)
        if (tkeys and item.get("kind") == "deadline" and tkeys <= {"date", "start", "end"}
                and _later(item, f) and lvl <= 4):
            return APPLY, "deadline extension", None
        if tkeys:
            if item.get("kind") == "exam":
                return HOLD, "changes an exam's date, time or venue", None
            if {lvl, il} == {2, 3} and item.get("kind") in ("deadline", "assessment"):
                changed = ctx.get("item_changed") or ""
                received = src.get("received") or ""
                if received and changed and received < changed:
                    return REJECT, "Canvas and module staff disagree on the due date; the newer one stands", None
                return APPLY, "Canvas and module staff disagree on the due date; the newer one wins", None
            if lvl < il:
                return APPLY, f"changes date, time or venue (level {lvl} over {il})", None
            if lvl == il:
                if _same_source(src, ctx.get("item_source")):
                    return APPLY, "same source updates its own entry", None
                return HOLD, f"two sources at level {lvl} disagree", None
            return HOLD, f"changes date, time or venue from a weaker source (level {lvl} vs {il})", \
                _sender_template(src, il)
        if lvl <= il:
            return APPLY, "updates details", None
        return HOLD, f"updates details from a weaker source (level {lvl} vs {il})", _sender_template(src, il)

    if t == "set_status":
        st = f.get("status")
        kind = item.get("kind")
        if st == "cancelled" and kind == "class":
            if lvl == 1:
                return APPLY, "cancelled by the user", None
            if lvl == 2 and _names_match(f.get("names"), item):
                return APPLY, "module staff named the module, session type and date", None
            on_holiday = item.get("date") in holidays
            if lvl <= 4 and on_holiday:
                return APPLY, f"{item.get('date')} is in the holiday table ({holidays[item['date']]})", None
            if on_holiday:
                return HOLD, "class cancellation on a holiday from a weak source", \
                    {"kind": "cancel_classes_on_holidays", "params": {}}
            return HOLD, "class cancellation needs the user", None
        if st == "cancelled" and kind in ("exam", "assessment"):
            if lvl == 1:
                return APPLY, "cancelled by the user", None
            return HOLD, f"cancelling an {kind} needs the user", None
        if (st in ("done", "skipped", "superseded", "moved") and kind in ("exam", "assessment")
                and src.get("type") == "email"):
            return HOLD, f"marking an {kind} {st} from an email needs the user", None
        if lvl <= il:
            return APPLY, f"status {st}", None
        return HOLD, f"status {st} from a weaker source (level {lvl} vs {il})", _sender_template(src, il)

    if t == "add_fact":
        if lvl <= 4:
            return APPLY, "adds a detail", None
        fact = f.get("fact")
        if isinstance(fact, dict):
            fact["unconfirmed"] = True
        return APPLY, f"adds an unconfirmed detail (level {lvl})", None

    if t == "retract_fact":
        fact = next((x for x in item.get("facts") or [] if x.get("fact_id") == f.get("fact_id")), {})
        fl = (fact.get("source") or {}).get("level") or 5
        if lvl <= fl:
            return APPLY, "retracts a detail", None
        return HOLD, f"retracts a detail from a stronger source (level {lvl} vs {fl})", None

    return REJECT, f"no policy for {t}", None


def _order_settles(op: dict, item: dict | None, orders: list, ctx: dict):
    """A standing order that answers a would-be question. (order, decision) or (None, None)."""
    f = op.get("fields") or {}
    holidays = ctx.get("holidays") or {}
    for o in orders:
        k, p = o.get("kind"), o.get("params") or {}
        if (k == "accept_pattern" and op.get("type") == "create" and f.get("kind") == "expected"
                and (f.get("pattern") or {}).get("module") == p.get("module")
                and (f.get("pattern") or {}).get("prefix") == p.get("prefix")):
            return o, APPLY
        if (k == "cancel_classes_on_holidays" and op.get("type") == "set_status"
                and f.get("status") == "cancelled" and item and item.get("kind") == "class"
                and item.get("date") in holidays):
            return o, APPLY
    return None, None


def decide(op: dict, item: dict | None, orders: list | None = None, ctx: dict | None = None):
    """Returns (decision, info). info: {'op', 'reason', 'template', 'order'}.
    ctx: holidays {date: name}, item_level, item_source, item_changed."""
    orders = orders or []
    ctx = ctx or {}
    op = copy.deepcopy(op)
    lvl, trust = effective_level(op.get("source"), orders)
    op["source"] = dict(op.get("source") or {}, level=lvl)
    decision, reason, template = _table(op, item, lvl, ctx)
    order = trust
    if decision == HOLD:
        settled_by, settled = _order_settles(op, item, orders, ctx)
        if settled_by:
            decision, order = settled, settled_by
            reason = f"{reason}; settled by standing order from {settled_by.get('from')}"
            template = None
    if decision == APPLY and op.get("type") == "create":
        f = op["fields"]
        for o in orders:
            if o.get("kind") != "skip_matching" or f.get("obligation") != "optional":
                continue
            try:
                if re.search((o.get("params") or {}).get("title_regex") or "(?!)", f.get("title") or "", re.I):
                    f["status"] = "skipped"
                    reason += f"; skipped by standing order from {o.get('from')}"
                    order = o
                    break
            except re.error:
                continue
    return decision, {"op": op, "reason": reason, "template": template, "order": order}
