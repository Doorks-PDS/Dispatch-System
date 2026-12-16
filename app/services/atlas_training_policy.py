"""Atlas Learning commerce/assessment policy; no HTTP or payment API calls.

This is an integration component, not a deployed checkout. The host supplies a
verified Actor, a membership directory, private answer keys and a durable store.
See DOORKS_HANDOFF.md before exposing routes. Standard library only, Python 3.10+.
"""
from __future__ import annotations

import calendar
import copy
import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


class LearningError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def need(condition, code, message):
    if not condition:
        raise LearningError(code, message)


def integer(value, low=0, high=99_999_999):
    return type(value) is int and low <= value <= high


def ident(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.:@-]{1,128}", value))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def iso(value):
    need(value.tzinfo is not None, "configuration", "Clock must be timezone aware")
    return value.astimezone(timezone.utc).isoformat()


def add_months(value, months):
    month = value.year * 12 + value.month - 1 + months
    year, month0 = divmod(month, 12)
    day = min(value.day, calendar.monthrange(year, month0 + 1)[1])
    return value.replace(year=year, month=month0 + 1, day=day)


@dataclass(frozen=True)
class Actor:
    """Construct from the host's authenticated session, never a request body."""
    user_id: str
    organization_id: str
    role: str = "learner"  # learner, manager, administrator (within this org)


class SQLiteStore:
    """Small, durable reference store for one deployment on a local disk.

    Each operation uses BEGIN IMMEDIATE, so validation and mutation are atomic
    across threads/processes sharing this file. No external network filesystem.
    Replace run(callback) with a transactional database adapter for higher volume.
    The JSON-state design is intentionally not an enterprise scalability claim.
    """
    def __init__(self, path):
        self.path = str(Path(path).resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS learning_state (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO learning_state VALUES (1, ?)",
                       (json.dumps({"orders": {}, "events": {}, "blockedPayments": {}, "progress": {}}),))

    def run(self, callback):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            state = json.loads(db.execute("SELECT body FROM learning_state WHERE id=1").fetchone()[0])
            result = callback(state)
            db.execute("UPDATE learning_state SET body=? WHERE id=1",
                       (json.dumps(state, separators=(",", ":"), allow_nan=False),))
            db.execute("COMMIT")
            return copy.deepcopy(result)
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()


def validate_catalog(raw):
    catalog = copy.deepcopy(raw)
    need(isinstance(catalog, dict) and catalog.get("schemaVersion") == 1,
         "catalog", "Unsupported catalog schema")
    need(ident(catalog.get("version")) and catalog.get("currency") == "USD",
         "catalog", "Catalog version and USD currency are required")
    need(catalog.get("licenseMonths") == 12 and type(catalog.get("licenseMonths")) is int,
         "catalog", "This release uses a 12-month license")
    need(type(catalog.get("checkoutEnabled", False)) is bool, "catalog", "Invalid checkout switch")
    courses, products = {}, {}
    for row in catalog.get("courses", []):
        cid = row.get("id")
        need(isinstance(cid, str) and re.fullmatch(r"[A-Z][A-Z0-9]{1,15}", cid)
             and cid not in courses, "catalog", "Invalid or duplicate course ID")
        need(isinstance(row.get("version"), str) and re.fullmatch(r"[A-Za-z0-9._-]{1,50}", row["version"]),
             "catalog", "Course version required")
        need(integer(row.get("priceCents"), 1) and row.get("passingPercent") == 80,
             "catalog", "Course price and 80% mastery threshold required")
        need(row.get("salesChannel", "self_service") in ("self_service", "inquiry"),
             "catalog", "Unknown course sales channel")
        for field in ("moduleIds", "assessmentQuestionIds"):
            values = row.get(field)
            need(isinstance(values, list) and 0 < len(values) <= 100
                 and all(ident(x) for x in values) and len(set(values)) == len(values),
                 "catalog", "Unique module and question IDs required")
        courses[cid] = row
    need(bool(courses), "catalog", "Catalog has no courses")
    for row in catalog.get("products", []):
        pid, ids = row.get("id"), row.get("courseIds")
        need(ident(pid) and pid not in products, "catalog", "Invalid or duplicate product ID")
        need(isinstance(ids, list) and ids and all(x in courses for x in ids)
             and len(set(ids)) == len(ids), "catalog", "Product references invalid courses")
        need(integer(row.get("priceCents"), 1)
             and row["priceCents"] == sum(courses[x]["priceCents"] for x in ids),
             "catalog", "This release's bundle price must equal its course prices")
        need(row.get("salesChannel", "self_service") in ("self_service", "inquiry"),
             "catalog", "Unknown product sales channel")
        products[pid] = row
    need(bool(products), "catalog", "Catalog has no products")
    return catalog, courses, products


def private_keys(course):
    """Build ONE private answer-key record from a source JSON course.

    Store the returned record under course ID + '@' + course version. This helper
    is for a build step; never make its result a static/public download.
    """
    return {
        "modules": {m["id"]: {"correct": m["check"]["correct"],
                              "optionCount": len(m["check"]["options"])} for m in course["modules"]},
        "final": {q["id"]: {"correct": q["correct"], "optionCount": len(q["options"]),
                            "moduleId": q["moduleId"]} for q in course["final"]},
    }


def learner_payload(course):
    """Strip final keys/explanations for the hosted, server-graded player.

    Formative feedback remains available for learning. Full standalone HTML and
    SCORM files have embedded final keys and must not be used as server authority.
    """
    data = copy.deepcopy(course)
    for question in data["final"]:
        question.pop("correct", None)
        question.pop("explanation", None)
    return data


def verify_stripe_event(body, signature, secret, now):
    """Verify Stripe snapshot-event signature over exact request bytes."""
    need(isinstance(secret, str) and len(secret) >= 16, "configuration", "Webhook secret is missing")
    need(isinstance(body, bytes) and 0 < len(body) <= 512_000
         and isinstance(signature, str) and len(signature) <= 4096,
         "signature", "Invalid webhook envelope")
    pairs = [x.strip().split("=", 1) for x in signature.split(",") if "=" in x]
    timestamps = [v for k, v in pairs if k == "t"]
    hashes = [v for k, v in pairs if k == "v1"]
    need(len(timestamps) == 1 and timestamps[0].isdigit() and hashes,
         "signature", "Missing webhook signature")
    timestamp = int(timestamps[0])
    need(abs(now.timestamp() - timestamp) <= 300, "signature", "Expired webhook signature")
    expected = hmac.new(secret.encode(), timestamps[0].encode() + b"." + body, hashlib.sha256).hexdigest()
    need(any(re.fullmatch(r"[a-f0-9]{64}", value) and hmac.compare_digest(expected, value)
             for value in hashes), "signature", "Webhook signature mismatch")

    def unique_pairs(items):
        result = {}
        for key, value in items:
            need(key not in result, "event", "Duplicate JSON keys")
            result[key] = value
        return result
    try:
        event = json.loads(body, object_pairs_hook=unique_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON")))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LearningError("event", "Malformed webhook JSON") from exc
    need(isinstance(event, dict) and ident(event.get("id")), "event", "Event ID required")
    return event


class LearningService:
    def __init__(self, catalog, answers, store, *, is_member, webhook_secret="",
                 clock=None, mode="test", enable_checkout=False):
        self.catalog, self.courses, self.products = validate_catalog(catalog)
        self.answers, self.store, self.is_member = copy.deepcopy(answers), store, is_member
        self.secret, self.clock = webhook_secret, clock or (lambda: datetime.now(timezone.utc))
        need(mode in ("test", "live") and type(enable_checkout) is bool,
             "configuration", "Invalid integration mode")
        self.mode, self.enabled = mode, enable_checkout
        for course in self.courses.values():
            key = self.answers.get(self._version_key(course))
            need(isinstance(key, dict), "configuration", "Private answer keys required for every course")
            for group, field in (("modules", "moduleIds"), ("final", "assessmentQuestionIds")):
                rows = key.get(group, {})
                need(set(rows) == set(course[field]), "configuration", "Answer-key IDs differ from catalog")
                for answer in rows.values():
                    need(integer(answer.get("optionCount"), 2, 12)
                         and integer(answer.get("correct"), 0, answer["optionCount"] - 1),
                         "configuration", "Invalid private answer key")
                    if group == "final":
                        need(answer.get("moduleId") in course["moduleIds"],
                             "configuration", "Question references an unknown module")

    @staticmethod
    def _version_key(course):
        return course["id"] + "@" + course["version"]

    def _actor(self, actor):
        need(isinstance(actor, Actor) and ident(actor.user_id) and ident(actor.organization_id)
             and actor.role in ("learner", "manager", "administrator")
             and self.is_member(actor.organization_id, actor.user_id),
             "authorization", "Verified organization membership required")

    def _course(self, course_id, version=None):
        need(course_id in self.courses, "not_found", "Unknown course")
        course = self.courses[course_id]
        need(version is None or version == course["version"], "version", "Use the current course version")
        return course

    def quote(self, product_id, seats):
        need(product_id in self.products and integer(seats, 1, 10_000), "input", "Valid product and seat count required")
        product = self.products[product_id]
        total = product["priceCents"] * seats
        need(integer(total, 1), "input", "Order exceeds supported amount")
        return {"productId": product_id, "courseIds": list(product["courseIds"]), "seats": seats,
                "unitPriceCents": product["priceCents"], "subtotalCents": total,
                "currency": "USD", "licenseMonths": 12, "automaticRenewal": False}

    def prepare_order(self, actor, product_id, seats, request_id):
        self._actor(actor)
        need(self.enabled and self.catalog.get("checkoutEnabled") is True,
             "checkout_disabled", "Checkout is not enabled")
        quote = self.quote(product_id, seats)
        need(self.products[product_id].get("salesChannel", "self_service") == "self_service"
             and all(self.courses[c].get("salesChannel", "self_service") == "self_service"
                     for c in quote["courseIds"]),
             "inquiry_required", "This training product requires separately agreed licensing terms")
        need(self.products[product_id].get("status") == "published"
             and all(self.courses[c].get("status") == "published" for c in quote["courseIds"]),
             "checkout_disabled", "Product or course publication review is incomplete")
        need(ident(request_id), "input", "Request ID required")
        need(seats == 1 or actor.role in ("manager", "administrator"),
             "authorization", "Team purchasing requires an organization manager")
        def apply(state):
            prior = next((o for o in state["orders"].values() if o["organizationId"] == actor.organization_id
                          and o["purchaserId"] == actor.user_id and o["requestId"] == request_id
                          and o["mode"] == self.mode), None)
            if prior:
                need(prior["productId"] == product_id and prior["seats"] == seats,
                     "conflict", "Request ID already belongs to another order")
                return prior
            order = {**quote, "id": uuid.uuid4().hex, "requestId": request_id,
                     "organizationId": actor.organization_id, "purchaserId": actor.user_id,
                     "courseVersions": {c: self.courses[c]["version"] for c in quote["courseIds"]},
                     "catalogVersion": self.catalog["version"], "mode": self.mode,
                     "state": "prepared", "createdAt": iso(self.clock()), "assignments": {}}
            state["orders"][order["id"]] = order
            return order
        return self.store.run(apply)

    def bind_checkout(self, actor, order_id, provider_session):
        """INTERNAL: bind the server's provider-create response, never HTTP body data."""
        self._actor(actor)
        session = provider_session
        def apply(state):
            order = self._owned_order(state, actor, order_id)
            sid = session.get("id", "")
            need(isinstance(sid, str) and sid.startswith("cs_" + self.mode + "_") and ident(sid),
                 "payment", "Unexpected Checkout session")
            need(session.get("client_reference_id") == order_id
                 and session.get("metadata", {}).get("atlas_learning_order_id") == order_id
                 and session.get("mode") == "payment" and session.get("currency") == "usd"
                 and session.get("amount_subtotal") == order["subtotalCents"]
                 and session.get("livemode") is (self.mode == "live"),
                 "payment", "Checkout response does not match the saved order")
            url = urlsplit(session.get("url", ""))
            need(url.scheme == "https" and url.hostname in ("checkout.stripe.com", "checkout.stripe.dev")
                 and not url.username and not url.password, "payment", "Invalid checkout destination")
            need(order["state"] in ("prepared", "checkout_ready")
                 and order.get("sessionId", sid) == sid, "conflict", "Order already has a Checkout session")
            need(not any(o.get("sessionId") == sid and o["id"] != order_id for o in state["orders"].values()),
                 "conflict", "Checkout session already bound")
            order.update(state="checkout_ready", sessionId=sid, checkoutUrl=session["url"])
            return {"orderId": order_id, "checkoutUrl": session["url"], "state": order["state"]}
        return self.store.run(apply)

    def _owned_order(self, state, actor, order_id):
        order = state["orders"].get(order_id)
        need(order and order["organizationId"] == actor.organization_id and order["mode"] == self.mode
             and (order["purchaserId"] == actor.user_id or actor.role == "administrator"),
             "authorization", "Order is unavailable to this account")
        return order

    def handle_webhook(self, body, signature):
        now = self.clock()
        event = verify_stripe_event(body, signature, self.secret, now)
        need(event.get("livemode") is (self.mode == "live"), "payment", "Wrong Stripe environment")
        # This starter supports one merchant account, not Stripe Connect events.
        need(not event.get("account"), "payment", "Connected-account events need a separate adapter")
        kind, event_hash = event.get("type"), digest(event)
        event_key = self.mode + "|" + event["id"]
        need(isinstance(event.get("data"), dict), "event", "Invalid event data")
        obj = event["data"].get("object", {})
        need(isinstance(obj, dict), "event", "Invalid event object")
        def apply(state):
            if event_key in state["events"]:
                need(state["events"][event_key] == event_hash, "conflict", "Event ID content changed")
                return {"received": True, "duplicate": True}
            result = {"received": True, "processed": False}
            if kind == "charge.refunded":
                payment = obj.get("payment_intent")
                need(ident(payment) and integer(obj.get("amount_refunded"), 1),
                     "payment", "Refund has no usable PaymentIntent")
                state["blockedPayments"][self.mode + "|" + payment] = {"reason": "refund_review", "at": iso(now)}
                for order in state["orders"].values():
                    if order["mode"] == self.mode and order.get("paymentIntent") == payment:
                        order.update(state="suspended", suspensionReason="refund_review", suspendedAt=iso(now))
                result["processed"] = True
            elif kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
                if obj.get("payment_status") == "paid":
                    order_id = obj.get("client_reference_id")
                    order = state["orders"].get(order_id)
                    metadata = obj.get("metadata") or {}
                    if not order and obj.get("payment_link") and not metadata.get("atlas_learning_product"):
                        return result
                    if order and order.get("paymentLinkId"):
                        # Bind only Stripe's signed evidence to the previously saved buyer order.
                        sid = obj.get("id")
                        need(order["mode"] == self.mode and obj.get("livemode") is (self.mode == "live")
                             and ident(sid) and sid.startswith("cs_" + self.mode + "_")
                             and order["paymentLinkId"] == obj.get("payment_link")
                             and metadata.get("atlas_learning_product") == order["productId"]
                             and order.get("sessionId", sid) == sid,
                             "payment", "Payment link does not match this order")
                        subtotal = obj.get("amount_subtotal")
                        unit = order["unitPriceCents"]
                        need(integer(subtotal, unit, 100 * unit) and subtotal % unit == 0,
                             "payment", "Unexpected seat quantity")
                        if order["state"] == "checkout_ready":
                            order.update(sessionId=sid, seats=subtotal // unit, subtotalCents=subtotal)
                    else:
                        if not order and not metadata.get("atlas_learning_order_id"):
                            return result
                        need(order and order["mode"] == self.mode and order.get("sessionId") == obj.get("id")
                             and metadata.get("atlas_learning_order_id") == order_id,
                             "payment", "Checkout session is not bound to an Atlas order")
                    details = obj.get("total_details") or {}
                    tax = details.get("amount_tax", 0)
                    payment = obj.get("payment_intent")
                    need(obj.get("mode") == "payment" and obj.get("currency") == "usd"
                         and integer(obj.get("amount_subtotal"), 1)
                         and obj.get("amount_subtotal") == order["subtotalCents"]
                         and integer(tax) and integer(obj.get("amount_total"), 1)
                         and obj.get("amount_total") == order["subtotalCents"] + tax
                         and details.get("amount_discount", 0) == 0 and details.get("amount_shipping", 0) == 0
                         and ident(payment) and payment.startswith("pi_"),
                         "payment", "Paid amount or payment details do not match the saved order")
                    need(not any(o.get("paymentIntent") == payment and o["id"] != order_id and o["mode"] == self.mode
                                 for o in state["orders"].values()), "conflict", "Payment is already bound")
                    if order["state"] == "checkout_ready":
                        order.update(paymentIntent=payment, paidAt=iso(now), taxCents=tax,
                                     paidTotalCents=obj["amount_total"],
                                     expiresAt=iso(add_months(now, order["licenseMonths"])))
                        if self.mode + "|" + payment in state["blockedPayments"]:
                            order.update(state="suspended", suspensionReason="refund_review", suspendedAt=iso(now))
                        else:
                            order["state"] = "paid"
                            if order.get("paymentLinkId"):
                                order["assignments"][order["purchaserId"]] = {
                                    "assignedAt": iso(now), "assignedBy": order["purchaserId"]}

                        result.update(processed=True, orderId=order_id, state=order["state"])
                    else:
                        need(order["state"] in ("paid", "suspended", "revoked"),
                             "payment", "Order cannot receive payment in its current state")
                        result.update(duplicate=True, state=order["state"])
            state["events"][event_key] = event_hash
            return result
        return self.store.run(apply)

    def allocate_seat(self, actor, order_id, learner_id):
        self._actor(actor)
        need(ident(learner_id) and self.is_member(actor.organization_id, learner_id),
             "authorization", "Learner must belong to this organization")
        need(learner_id == actor.user_id or actor.role in ("manager", "administrator"),
             "authorization", "Only managers may allocate another learner's seat")
        def apply(state):
            order = self._owned_order(state, actor, order_id)
            self._active(order)
            if learner_id not in order["assignments"]:
                need(len(order["assignments"]) < order["seats"], "seat_limit", "All purchased seats are assigned")
                order["assignments"][learner_id] = {"assignedAt": iso(self.clock()), "assignedBy": actor.user_id}
            return {"orderId": order_id, "learnerId": learner_id, "courseIds": order["courseIds"],
                    "expiresAt": order["expiresAt"]}
        return self.store.run(apply)

    def _active(self, order):
        need(order["mode"] == self.mode and order["state"] == "paid"
             and datetime.fromisoformat(order["expiresAt"]) > self.clock(),
             "access", "Learning license is inactive or expired")

    def _access(self, state, actor, course_id):
        for order in state["orders"].values():
            if (order["organizationId"] == actor.organization_id and actor.user_id in order["assignments"]
                    and course_id in order["courseIds"] and order["state"] == "paid" and order["mode"] == self.mode
                    and datetime.fromisoformat(order["expiresAt"]) > self.clock()):
                return order
        raise LearningError("access", "No active assigned course license")

    def access(self, actor, course_id):
        self._actor(actor)
        self._course(course_id)
        def apply(state):
            order = self._access(state, actor, course_id)
            return {"courseId": course_id, "expiresAt": order["expiresAt"], "mode": self.mode}
        return self.store.run(apply)

    def _progress_key(self, actor, course):
        return "|".join((self.mode, actor.organization_id, actor.user_id, course["id"], course["version"]))

    def _progress(self, state, actor, course):
        self._access(state, actor, course["id"])
        key = self._progress_key(actor, course)
        return state["progress"].setdefault(key, {"organizationId": actor.organization_id,
            "learnerId": actor.user_id, "courseId": course["id"], "version": course["version"],
            "modules": {}, "attempts": [], "bestCorrectCount": 0, "completedAt": None,
            "certificateId": None, "revision": 0})

    def record_module(self, actor, course_id, version, module_id, answer, practice_reviewed):
        self._actor(actor)
        course = self._course(course_id, version)
        key = self.answers[self._version_key(course)]["modules"].get(module_id)
        need(key and integer(answer, 0, key["optionCount"] - 1) and type(practice_reviewed) is bool,
             "input", "Valid module answer and self-review choice required")
        def apply(state):
            progress = self._progress(state, actor, course)
            correct = answer == key["correct"]
            previous = progress["modules"].get(module_id, {})
            completed = previous.get("completed", False) or (correct and practice_reviewed)
            progress["modules"][module_id] = {"completed": completed,
                "lastAttemptAt": iso(self.clock()), "selfReviewed": practice_reviewed,
                "lastCheckCorrect": correct}
            progress["revision"] += 1
            return {"moduleId": module_id, "correct": correct, "completed": completed,
                    "revision": progress["revision"]}
        return self.store.run(apply)

    def submit_final(self, actor, course_id, version, responses, request_id):
        self._actor(actor)
        course = self._course(course_id, version)
        keys = self.answers[self._version_key(course)]["final"]
        need(isinstance(responses, dict) and set(responses) == set(keys) and ident(request_id),
             "input", "Answer every final question exactly once")
        need(all(integer(value, 0, keys[qid]["optionCount"] - 1) for qid, value in responses.items()),
             "input", "Answer indices must be valid integers")
        fingerprint = digest(responses)
        def apply(state):
            progress = self._progress(state, actor, course)
            need(all(progress["modules"].get(mid, {}).get("completed") is True for mid in course["moduleIds"]),
                 "incomplete", "Finish the module checks and self-review activities first")
            prior = next((a for a in progress["attempts"] if a["requestId"] == request_id), None)
            if prior:
                need(prior["responseHash"] == fingerprint, "conflict", "Attempt ID was already used")
                return self._result(progress, prior)
            correct = sum(responses[qid] == key["correct"] for qid, key in keys.items())
            passed = correct * 100 >= course["passingPercent"] * len(keys)
            attempt = {"requestId": request_id, "responseHash": fingerprint, "correctCount": correct,
                "questionCount": len(keys), "scorePercent": round(correct * 100 / len(keys), 2),
                "passed": passed, "submittedAt": iso(self.clock()),
                "reviewModuleIds": sorted({key["moduleId"] for qid, key in keys.items()
                                           if responses[qid] != key["correct"]})}
            progress["attempts"].append(attempt)
            progress["bestCorrectCount"] = max(progress["bestCorrectCount"], correct)
            if passed and progress["completedAt"] is None:
                progress.update(completedAt=iso(self.clock()), certificateId="AL-" + uuid.uuid4().hex,
                                completionMode=self.mode)
            progress["revision"] += 1
            return self._result(progress, attempt)
        return self.store.run(apply)

    @staticmethod
    def _result(progress, attempt):
        return {k: v for k, v in attempt.items() if k not in ("requestId", "responseHash")} | {
            "completedAt": progress["completedAt"], "certificateId": progress["certificateId"],
            "revision": progress["revision"], "completionMode": progress.get("completionMode")}

    def progress(self, actor, course_id, version):
        self._actor(actor)
        course = self._course(course_id, version)
        def apply(state):
            progress = copy.deepcopy(self._progress(state, actor, course))
            progress["attempts"] = [self._result(progress, a) for a in progress["attempts"]]
            return progress
        return self.store.run(apply)

    def completion_record(self, actor, course_id, version):
        """Authenticated historical record survives expiry; no public name lookup."""
        self._actor(actor)
        need(ident(course_id) and ident(version), "input", "Course identity required")
        def apply(state):
            key = "|".join((self.mode, actor.organization_id, actor.user_id, course_id, version))
            record = state["progress"].get(key)
            need(record and record.get("completedAt"), "not_found", "No completion record")
            return {k: record.get(k) for k in ("learnerId", "courseId", "version", "completedAt",
                                               "certificateId", "completionMode")}
        return self.store.run(apply)

    def revoke_order(self, actor, order_id, reason):
        """Local access revocation only: this does not issue a monetary refund."""
        self._actor(actor)
        need(actor.role == "administrator" and isinstance(reason, str) and 1 <= len(reason) <= 300,
             "authorization", "Administrator and a reason required")
        def apply(state):
            order = self._owned_order(state, actor, order_id)
            order.update(state="revoked", revokedAt=iso(self.clock()), revokedBy=actor.user_id, reason=reason)
            return {"orderId": order_id, "state": "revoked"}
        return self.store.run(apply)
